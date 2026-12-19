"""Entrypoint for the Telegram Booking & Appointment Bot."""

from __future__ import annotations

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage

from bot.config import Settings
from bot.db import Database
from bot.handlers import build_router
from bot.logging_setup import setup_logging
from bot.reminders import ReminderService

logger = logging.getLogger(__name__)


async def main() -> None:
    settings = Settings.from_env()
    setup_logging(level=settings.log_level, secrets=[settings.bot_token])

    db = Database(settings.db_path)
    seeded = db.seed_default_services()
    if seeded:
        logger.info("Seeded %d default demo services into %s", seeded, settings.db_path)

    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(build_router(settings, db))

    reminder_service = ReminderService(
        db,
        business_name=settings.business_name,
        tz_name=settings.timezone,
        hours_before=settings.reminder_hours_before,
        poll_seconds=settings.reminder_poll_seconds,
    )
    stop_event = asyncio.Event()

    async def _send_reminder(chat_id: int, text: str) -> None:
        await bot.send_message(chat_id=chat_id, text=text)

    reminder_task = asyncio.create_task(
        reminder_service.run_forever(_send_reminder, stop_event)
    )

    try:
        logger.info(
            "Starting %s booking bot (tz=%s, hours=%02d:00-%02d:00, step=%dm)",
            settings.business_name,
            settings.timezone,
            settings.work_start_hour,
            settings.work_end_hour,
            settings.slot_step_min,
        )
        await dp.start_polling(bot)
    finally:
        stop_event.set()
        await reminder_task
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
