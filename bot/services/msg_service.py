import logging
from asyncio import sleep

from aiogram import exceptions

from bot_ import bot_
from db import mongodb
from settings.dotenv_config import dotenv_config

log = logging.getLogger("msg")


class MessageService:
    def __init__(self):
        self.bot = bot_

        self.dev_ids = dotenv_config.deye_basic.user_ids
        self.debug_chat_id = dotenv_config.debug_chat_id

    async def to_debug_chat(self, message: str):
        if not self.debug_chat_id:
            log.error(f"Debug chat not set. Error text: \n{message}")
            return

        await self.send_msgs([self.debug_chat_id], message)

    async def to_devs(self, message: str):
        await self.send_msgs(self.dev_ids, message)

    async def to_channel(self, channel_id: int, message: str):
        try:
            await self.bot.send_message(chat_id=channel_id, text=message)
        except Exception as e:
            log.error(f"Channel {channel_id}: send failed ({type(e).__name__}: {e})")

    async def send_msgs(self, user_ids: list[int], message: str):
        for user_id in user_ids:
            try:
                await self.bot.send_message(chat_id=user_id, text=message)
                await sleep(1)
            except Exception as e:
                log.error(f"User {user_id}: send failed ({type(e).__name__}: {e})")

    async def send_new_schedule(self, channel_id: int, message: str):
        try:
            msg = await self.bot.send_message(
                chat_id=channel_id,
                text=message,
                disable_notification=True,
            )
            await self.bot.pin_chat_message(
                chat_id=channel_id,
                message_id=msg.message_id,
                disable_notification=True,
            )
            await mongodb.update_schedule_msg_id(channel_id, msg.message_id)

        except Exception as e:
            err = f"Can't send schedule to channel {channel_id}: {e}"
            log.error(f"Channel {channel_id}: send schedule failed ({type(e).__name__}: {e})")
            await self.to_debug_chat(err)

    async def update_schedule(self, channel_id: int, message: str):
        try:
            msg_id = await mongodb.get_schedule_msg_id(channel_id)
            if msg_id is None:
                # no pinned message yet for this channel — fall back to a fresh post+pin
                await self.send_new_schedule(channel_id, message)
                return
            await self.bot.edit_message_text(
                text=message,
                chat_id=channel_id,
                message_id=msg_id,
            )

        except exceptions.TelegramBadRequest:
            # Telegram raises this when the edit would produce identical text —
            # routine no-op, not worth INFO on every yasno poll.
            log.debug(f"Channel {channel_id}: schedule unchanged")
        except Exception as e:
            err = f"Can't update schedule in channel {channel_id}: {e}"
            log.error(f"Channel {channel_id}: update schedule failed ({type(e).__name__}: {e})")
            await self.to_debug_chat(err)


def create_message_service() -> MessageService:
    return MessageService()
