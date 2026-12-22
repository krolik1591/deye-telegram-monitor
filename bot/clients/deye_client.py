import hashlib
import logging
from typing import Dict, Any

import aiohttp

from db import mongodb
from metrics import OBSERVER_METRICS
from utils._time import tz_now

log = logging.getLogger("deye")


class DeyeAuthError(Exception):
    pass


def _token_fingerprint(token: str | None) -> str:
    """Short, non-reversible fingerprint of a bearer token for log correlation.

    Lets us tell at a glance whether a refresh produced a *different* token or
    the server handed us back the same one, without leaking the token itself.
    """
    if not token:
        return "none"
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:8]


def _looks_like_sha256_hex(s: str) -> bool:
    if not s or len(s) != 64:
        return False
    return all(c in "0123456789abcdef" for c in s.lower())


class DeyeClient:
    BASE_URL = "https://eu1-developer.deyecloud.com/v1.0"
    DEVICE_HISTORY_URL = f"{BASE_URL}/device/history"
    TOKEN_URL = f"{BASE_URL}/account/token"

    def __init__(self, deye_personal, session: aiohttp.ClientSession):
        self.deye_personal = deye_personal
        self._session = session

    async def get_device_info(self) -> Dict[str, Any]:
        payload = self._build_history_payload()

        data = await self._post(
            self.DEVICE_HISTORY_URL,
            json=payload,
            headers=self._auth_header()
        )

        if self._is_token_invalid(data):
            log.warning(
                f"Device {self.deye_personal.device_sn}: /device/history rejected access token "
                f"(fp={_token_fingerprint(self.deye_personal.access_token)}, "
                f"msg={data.get('msg')!r}, code={data.get('code')!r}, "
                f"success={data.get('success')!r}) — refreshing tokens"
            )
            await self._refresh_and_store_tokens()
            raise DeyeAuthError("Access token refreshed. Retry request.")

        return data

    async def _post(self, url: str, **kwargs) -> Dict[str, Any]:
        async with self._session.post(url, **kwargs) as response:
            response.raise_for_status()
            return await response.json()

    async def _get_access_tokens(self) -> Dict[str, str]:
        url = f"{self.TOKEN_URL}?appId={self.deye_personal.app_id}"

        # Deye expects the password as a lowercase SHA-256 hex digest.
        # dotenv_config.py auto-hashes on first boot, so this should always be
        # true — but if someone seeded the DB directly with a plaintext
        # password, the token endpoint will happily return tokens that are
        # then rejected by /device/history. Warn so we spot that case.
        if not _looks_like_sha256_hex(self.deye_personal.password):
            log.warning(
                f"Device {self.deye_personal.device_sn}: password for "
                f"{self.deye_personal.email} does not look like lowercase SHA-256 hex "
                f"(len={len(self.deye_personal.password or '')}). "
                f"Deye auth may accept it but device endpoints will reject the tokens."
            )

        payload = {
            "appSecret": self.deye_personal.app_secret,
            "email": self.deye_personal.email,
            "password": self.deye_personal.password,
        }

        async with self._session.post(url, json=payload) as response:
            response.raise_for_status()
            data = await response.json()

        access = data.get("accessToken")
        refresh = data.get("refreshToken")

        if not access or not refresh:
            # Log everything except the tokens themselves so we can see what
            # Deye actually complained about (e.g. "invalid appId", "password
            # not match"). The raw KeyError that follows still fires — we're
            # only adding context, not swallowing anything.
            diag = {k: v for k, v in data.items() if k not in ("accessToken", "refreshToken")}
            log.error(
                f"Device {self.deye_personal.device_sn}: /account/token did not return tokens "
                f"for {self.deye_personal.email} "
                f"(app_id={self.deye_personal.app_id}, response={diag})"
            )
        else:
            log.info(
                f"Device {self.deye_personal.device_sn}: /account/token issued new tokens "
                f"for {self.deye_personal.email} "
                f"(access_fp={_token_fingerprint(access)}, "
                f"refresh_fp={_token_fingerprint(refresh)}, "
                f"code={data.get('code')!r}, msg={data.get('msg')!r})"
            )

        return {
            "access_token": data["accessToken"],
            "refresh_token": data["refreshToken"],
        }

    async def _refresh_and_store_tokens(self) -> None:
        old_fp = _token_fingerprint(self.deye_personal.access_token)
        tokens = await self._get_access_tokens()

        self.deye_personal.access_token = tokens["access_token"]
        self.deye_personal.refresh_token = tokens["refresh_token"]

        await mongodb.set_access_tokens(
            self.deye_personal.device_sn,
            tokens["access_token"],
            tokens["refresh_token"]
        )

        new_fp = _token_fingerprint(tokens["access_token"])
        if old_fp == new_fp and old_fp != "none":
            # Same token handed back by the auth endpoint — strong signal that
            # the refresh is a no-op and the credentials themselves are the
            # problem, not an expired token.
            log.warning(
                f"Device {self.deye_personal.device_sn}: refresh returned the SAME access token "
                f"(fp={new_fp}) — credentials / appId / appSecret likely wrong"
            )
        else:
            log.info(
                f"Device {self.deye_personal.device_sn}: access token rotated "
                f"(old_fp={old_fp} → new_fp={new_fp})"
            )

    def _auth_header(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self.deye_personal.access_token}"
        }

    def _build_history_payload(self) -> Dict[str, Any]:
        today = tz_now().strftime('%Y-%m-%d')

        return {
            "deviceSn": self.deye_personal.device_sn,
            "startAt": today,
            "endAt": today,
            "granularity": 1,
            "measurePoints": OBSERVER_METRICS,
        }

    def _is_token_invalid(self, data: Dict[str, Any]) -> bool:
        return data.get("msg") == "auth invalid token"

    def _convert_password(self):
        return hashlib.sha256(
            self.deye_personal.password.encode('utf-8')
        ).hexdigest().lower()


class DeyeClientManager:
    def __init__(self):
        self._clients: dict[int, DeyeClient] = {}

        timeout = aiohttp.ClientTimeout(total=10)
        self._session = aiohttp.ClientSession(timeout=timeout)

    def get_client(self, personal) -> DeyeClient:
        if personal.device_sn not in self._clients:
            self._clients[personal.device_sn] = DeyeClient(
                personal,
                self._session
            )
        else:
            self._clients[personal.device_sn].deye_personal = personal

        return self._clients[personal.device_sn]

    async def close(self):
        await self._session.close()
