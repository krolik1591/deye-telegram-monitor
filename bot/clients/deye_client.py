import hashlib
import json
import logging
from typing import Dict, Any

import aiohttp

from db import mongodb
from metrics import OBSERVER_METRICS
from utils._time import tz_now

log = logging.getLogger("deye")


class DeyeAuthError(Exception):
    pass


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
                f"{self.deye_personal.email}: auth token rejected "
                f"(code={data.get('code')!r})"
            )
            await self._refresh_and_store_tokens()
            raise DeyeAuthError("access token refreshed")

        return data

    async def _post(self, url: str, **kwargs) -> Dict[str, Any]:
        async with self._session.post(url, **kwargs) as response:
            response.raise_for_status()
            return await response.json()

    async def _get_access_tokens(self) -> Dict[str, str]:
        url = f"{self.TOKEN_URL}?appId={self.deye_personal.app_id}"

        if not _looks_like_sha256_hex(self.deye_personal.password):
            log.warning(
                f"{self.deye_personal.email}: password not SHA-256 hex "
                f"(len={len(self.deye_personal.password or '')})"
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
            log.error(
                f"{self.deye_personal.email}: /account/token rejected "
                f"(code={data.get('code')!r}, error={_extract_error(data.get('msg'))!r})"
            )
        else:
            log.info(
                f"{self.deye_personal.email}: token refreshed "
                f"(fp={_token_fingerprint(access)})"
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
        if new_fp == "none":
            log.warning(f"{self.deye_personal.email}: stored access_token is None after refresh")
        elif old_fp == new_fp:
            log.warning(
                f"{self.deye_personal.email}: refresh returned same token (fp={new_fp}) — "
                f"credentials likely wrong"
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


def _extract_error(msg: Any) -> str:
    """Pull the human-readable reason out of Deye's `msg` field.

    Deye returns `msg` as a JSON-encoded string like
    `{"error": "Incorrect password", "error_description": "", ...}`.
    If it isn't JSON (or doesn't have an `error` key), fall back to the raw
    text, truncated. We don't categorise — the caller just logs it verbatim.
    """
    raw = str(msg or "")
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return raw[:120]
    if isinstance(parsed, dict):
        return str(parsed.get("error") or parsed.get("error_description") or raw)[:120]
    return raw[:120]
