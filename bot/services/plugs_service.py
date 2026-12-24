import asyncio
import logging
import time
from typing import Optional

from clients.plug_client import PlugClient
from db import mongodb
from services.msg_service import create_message_service
from types_.mixin_types import Plug

# Only backend supported today. When more land, split plugs_service.py by backend.
TAPO_LOCAL = "tapo_local"

# Logging-only: how often to re-surface a persistently unreachable plug.
_OFFLINE_REMINDER_SEC = 5 * 60

log = logging.getLogger("plugs")


class DeviceStateWarning(Exception):
    """Warning for non-critical device state issues"""
    pass


def _fmt_offline_duration(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    minutes, s = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m {s}s" if s else f"{minutes}m"
    hours, m = divmod(minutes, 60)
    return f"{hours}h {m}m"


class PlugsService:
    STATE_TTL = 180

    def __init__(self):
        self.plug_client = PlugClient()
        self.msg = create_message_service()

        self._last_state_refresh: float = 0

        # Logging-only state. Keyed by plug IP. Never read by control-flow code.
        self._fail_state: dict[str, dict] = {}

    # ---------- offline/online bookkeeping (logging only) ----------

    def _record_fetch_fail(self, ip: str, nickname: str, exc: BaseException) -> None:
        now = time.time()
        state = self._fail_state.get(ip)

        if state is None:
            log.error(f"Plug {nickname} ({ip}): unreachable ({type(exc).__name__}: {exc})")
            self._fail_state[ip] = {
                "since": now,
                "last_log_ts": now,
                "fails": 1,
                "nickname": nickname,
            }
            return

        state["fails"] += 1
        state["nickname"] = nickname

        if now - state["last_log_ts"] >= _OFFLINE_REMINDER_SEC:
            offline_for = _fmt_offline_duration(now - state["since"])
            log.warning(
                f"Plug {nickname} ({ip}): still unreachable "
                f"for {offline_for}, attempts: {state['fails']} ({type(exc).__name__}: {exc})"
            )
            state["last_log_ts"] = now
        else:
            log.debug(
                f"Plug {nickname} ({ip}): unreachable, attempt #{state['fails']} "
                f"({type(exc).__name__}: {exc})"
            )

    def _record_fetch_success(self, ip: str, nickname: str) -> None:
        state = self._fail_state.pop(ip, None)
        if state is None:
            return
        offline_for = _fmt_offline_duration(time.time() - state["since"])
        log.info(
            f"Plug {nickname} ({ip}): connection restored "
            f"(was unreachable for {offline_for}, attempts: {state['fails']})"
        )

    # ---------- public API ----------

    async def register_device(self, device_ip):
        plug = await self.plug_client.update_device_info(device_ip)
        await mongodb.force_update_plug(plug)

    async def force_refresh_plug(self, device_ip: str) -> Plug:
        """Re-probe one Tapo device and sync just the device-reported fields.

        `watcher_enabled` is user-controlled and never touched here. Raises
        the underlying client exception so the handler can surface it; on
        failure the DB is still updated to is_online=False so the list view
        reflects reality on the next render.
        """
        try:
            plug = await self.plug_client.update_device_info(device_ip)
        except Exception as e:
            cached = await mongodb.get_plug_by_ip(device_ip)
            self._record_fetch_fail(device_ip, cached.nickname if cached else device_ip, e)
            await mongodb.update_is_online_state(device_ip, False)
            raise

        self._record_fetch_success(plug.ip, plug.nickname)
        await mongodb.sync_plug_device_info(plug)
        return plug

    async def enable_plug(self, device_ip: str, reason: Optional[str] = None):
        plug = await mongodb.get_plug_by_ip(device_ip)
        if plug.device_on:
            log.debug(f"Plug {plug.nickname} ({plug.ip}): already on")
            raise DeviceStateWarning("Device already on")

        try:
            await self.plug_client.device_on(device_ip)
        except Exception as e:
            text = f"Cant enable device {plug.nickname}: {e}"
            log.error(
                f"Plug {plug.nickname} ({plug.ip}): failed to turn on "
                f"({type(e).__name__}: {e})"
            )
            await self.msg.to_devs(text)
            raise Exception(text)

        await mongodb.update_device_on_state(plug.ip, True)
        reason_suffix = f" — reason: {reason}" if reason else ""
        log.info(f"Plug {plug.nickname}: off → on{reason_suffix}")
        await self.msg.to_devs(f"Device {plug.nickname} enabled")

    async def disable_plug(self, device_ip: str, reason: Optional[str] = None):
        plug = await mongodb.get_plug_by_ip(device_ip)
        if not plug.device_on:
            log.debug(f"Plug {plug.nickname} ({plug.ip}): already off")
            raise DeviceStateWarning("Device already off")

        try:
            await self.plug_client.device_off(device_ip)
        except Exception as e:
            text = f"Cant disable device {plug.nickname}: {e}"
            log.error(
                f"Plug {plug.nickname} ({plug.ip}): failed to turn off "
                f"({type(e).__name__}: {e})"
            )
            await self.msg.to_devs(text)
            raise Exception(text)

        await mongodb.update_device_on_state(plug.ip, False)
        reason_suffix = f" — reason: {reason}" if reason else ""
        log.info(f"Plug {plug.nickname}: on → off{reason_suffix}")
        await self.msg.to_devs(f"Device {plug.nickname} disabled")


    async def start(self):
        log.info("Plugs watcher started")
        while True:
            try:
                await self._start()
            except Exception as e:
                log.error(f"Plugs watcher: {type(e).__name__}: {e}", exc_info=True)

            await asyncio.sleep(30)

    async def _start(self):
        owner = await mongodb.get_deye_personal_by_plug_service(TAPO_LOCAL)
        if owner is None:
            log.debug("Plugs watcher: no personal with plug_service=tapo_local, skipping tick")
            return

        svitlo_stat = await mongodb.get_last_event(owner.device_sn)

        plugs = await mongodb.get_watcher_enabled_plugs()
        plugs = await self._refresh_all_plugs_state_if_needed(plugs)

        reason = "power restored" if svitlo_stat.svitlo else "power lost"

        for plug in plugs:
            if not plug.is_online:
                try:
                    plug = await self.plug_client.update_device_info(plug.ip)
                    self._record_fetch_success(plug.ip, plug.nickname)
                except Exception as e:
                    self._record_fetch_fail(plug.ip, plug.nickname, e)
                    continue

            try:
                if svitlo_stat.svitlo:
                    await self.enable_plug(plug.ip, reason=reason)
                else:
                    await self.disable_plug(plug.ip, reason=reason)

            except DeviceStateWarning:
                # Already-in-state case. Logged at DEBUG in enable_plug/disable_plug.
                pass
            except Exception as e:
                log.error(
                    f"Plug watcher {plug.nickname} ({plug.ip}): "
                    f"{type(e).__name__}: {e}"
                )

    async def _refresh_all_plugs_state_if_needed(self, plugs: list[Plug]) -> list[Plug]:
        now = time.time()

        if now - self._last_state_refresh < self.STATE_TTL:
            return plugs

        log.debug("Force refreshing plugs state")
        updated_plugs: list[Plug] = []
        for plug in plugs:
            try:
                real_plug = await self.plug_client.update_device_info(plug.ip)
                self._record_fetch_success(real_plug.ip, real_plug.nickname)

                if real_plug.device_on != plug.device_on:
                    log.info(
                        f"Plug {plug.nickname}: state mismatch "
                        f"(db: {'on' if plug.device_on else 'off'}, "
                        f"real: {'on' if real_plug.device_on else 'off'}) — syncing"
                    )
                    await mongodb.sync_plug_device_info(real_plug)
                    plug.device_on = real_plug.device_on

                updated_plugs.append(plug)

            except Exception as e:
                self._record_fetch_fail(plug.ip, plug.nickname, e)
                plug.is_online = False
                updated_plugs.append(plug)
                await mongodb.update_is_online_state(plug.ip, False)

        self._last_state_refresh = now
        return updated_plugs
