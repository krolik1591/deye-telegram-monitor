import logging

from aiogram import Router, F
from aiogram.types import Message, CallbackQuery

from db import mongodb
from menus.plug_menus import plugs_menu, plug_settings_menu
from menus.reply_menu import BTN_PLUGS
from middlewares.filters import FilterHasPlugService
from services.master_service import MasterService
from services.plugs_service import DeviceStateWarning

router = Router()

# Gate every plug entry point on the user having a plug_service configured.
router.message.filter(FilterHasPlugService())
router.callback_query.filter(FilterHasPlugService())


# ---------- list ----------
log = logging.getLogger("bot")

@router.message(F.text == BTN_PLUGS)
async def plugs(message: Message):
    # Read-only: no Tapo probing on menu open. The watcher loop keeps the DB
    # fresh; this handler just renders what's already there.
    all_plugs = await mongodb.get_plugs()
    text, kb = plugs_menu(all_plugs)
    await message.answer(text, reply_markup=kb)


@router.callback_query(F.data == "plug_back")
async def plug_back(call: CallbackQuery):
    all_plugs = await mongodb.get_plugs()
    text, kb = plugs_menu(all_plugs)
    await call.message.edit_text(text, reply_markup=kb)


# ---------- per-plug settings ----------

@router.callback_query(F.data.startswith('plug_ip|'))
async def plug_ip(call: CallbackQuery, master_service: MasterService, ip: str = None) -> None:
    if not ip:
        ip = call.data.split('|')[1]

    plug = await mongodb.get_plug_by_ip(ip)
    text, kb = plug_settings_menu(plug)
    if call.message.html_text == text:
        log.debug("Plug state the same")
        return
    await call.message.edit_text(text, reply_markup=kb)


@router.callback_query(F.data.startswith('plug_turn_on|'))
async def plug_turn_on(call: CallbackQuery, master_service: MasterService) -> None:
    ip = call.data.split('|')[1]
    try:
        await master_service.plugs.enable_plug(ip, reason="manual")
    except DeviceStateWarning as e:
        await call.answer(str(e), show_alert=True)
    except Exception as e:
        await call.answer(f"❌ {type(e).__name__}: {e}", show_alert=True)
    else:
        await call.answer("✅ Увімкнено")
    await plug_ip(call, master_service, ip=ip)


@router.callback_query(F.data.startswith('plug_turn_off|'))
async def plug_turn_off(call: CallbackQuery, master_service: MasterService) -> None:
    ip = call.data.split('|')[1]
    try:
        await master_service.plugs.disable_plug(ip, reason="manual")
    except DeviceStateWarning as e:
        await call.answer(str(e), show_alert=True)
    except Exception as e:
        await call.answer(f"❌ {type(e).__name__}: {e}", show_alert=True)
    else:
        await call.answer("✅ Вимкнено")
    await plug_ip(call, master_service, ip=ip)


@router.callback_query(F.data.startswith('plug_watcher_state|'))
async def plug_watcher_state(call: CallbackQuery, master_service: MasterService) -> None:
    ip = call.data.split('|')[1]
    plug = await mongodb.get_plug_by_ip(ip)
    await mongodb.update_watcher_enable_state(ip, not plug.watcher_enabled)
    await call.answer("✅")
    await plug_ip(call, master_service, ip=ip)


@router.callback_query(F.data.startswith('plug_force_update|'))
async def plug_force_update(call: CallbackQuery, master_service: MasterService) -> None:
    ip = call.data.split('|')[1]
    try:
        await master_service.plugs.force_refresh_plug(ip)
        await call.answer("✅ Оновлено")
    except Exception as e:
        await call.answer(f"❌ {type(e).__name__}: {e}", show_alert=True)

    await plug_ip(call, master_service, ip=ip)
