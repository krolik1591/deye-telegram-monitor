from typing import List

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from types_.mixin_types import Plug


def plugs_menu(plugs: List[Plug]):
    if not plugs:
        return "У вас ще немає розеток 🤷", InlineKeyboardMarkup(inline_keyboard=[])

    online = sum(1 for p in plugs if p.is_online)
    text = f"🔌 <b>Розетки</b>  ({online}/{len(plugs)} онлайн)"

    rows = [
        [_btn(_list_item_label(p), f"plug_ip|{p.ip}")]
        for p in plugs
    ]
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


def plug_settings_menu(plug: Plug):
    conn = "🟢 Онлайн" if plug.is_online else "⚫ Офлайн"
    state = "🟢 Увімкнено" if plug.device_on else "🔴 Вимкнено"
    watcher = "✅ активне" if plug.watcher_enabled else "⛔ вимкнено"

    text = (
        f"🔌 <b>{plug.nickname}</b>\n"
        f"<code>{plug.ip}</code>\n\n"
        f"Зв'язок: {conn}\n"
        f"Стан: {state}\n"
        f"Автокерування: {watcher}"
    )

    # Context-aware primary action: only show the toggle that makes sense.
    if plug.device_on:
        toggle = _btn("🔴 Вимкнути", f"plug_turn_off|{plug.ip}")
    else:
        toggle = _btn("🟢 Увімкнути", f"plug_turn_on|{plug.ip}")

    watcher_toggle = _btn(
        f"🤖 Автокерування: {'ON' if plug.watcher_enabled else 'OFF'}",
        f"plug_watcher_state|{plug.ip}",
    )
    refresh = _btn("🔄 Оновити стан", f"plug_force_update|{plug.ip}")
    back = _btn("◀️ До списку", "plug_back")

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [toggle],
        [watcher_toggle],
        [refresh],
        [back],
    ])
    return text, kb


def _list_item_label(plug: Plug) -> str:
    if not plug.is_online:
        return f"⚫ {plug.nickname} — офлайн"
    state = "🟢 увімкнено" if plug.device_on else "🔴 вимкнено"
    return f"{plug.nickname} — {state}"


def _btn(text: str, callback: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=callback)
