"""Background asyncio reminder loop with SQLite deduplication."""

from __future__ import annotations

import asyncio
import html
import logging
from datetime import datetime, timedelta
from typing import Awaitable, Callable
from zoneinfo import ZoneInfo

from bot.db import Booking, Database

logger = logging.getLogger(__name__)

SendFn = Callable[[int, str], Awaitable[None]]


def format_reminder_text(booking: Booking, business_name: str, tz_name: str) -> str:
    """Build an HTML-safe appointment reminder message."""
    tz = ZoneInfo(tz_name)
    start_dt = datetime.fromisoformat(booking.start_iso).astimezone(tz)
    when = start_dt.strftime("%Y-%m-%d %H:%M")
    return (
        f"⏰ <b>Appointment Reminder — {html.escape(business_name)}</b>\n\n"
        f"<b>Service:</b> {html.escape(booking.service_name)} ({booking.duration_min} min)\n"
        f"<b>Time:</b> {html.escape(when)} ({html.escape(tz_name)})\n"
        f"<b>Price:</b> {html.escape(booking.price_label)}\n"
        f"<b>Booking ID:</b> #{booking.id}\n\n"
        "Need to cancel? Use /my_bookings."
    )


class ReminderService:
    """Polls SQLite for upcoming appointments and sends one-time reminders."""

    def __init__(
        self,
        db: Database,
        *,
        business_name: str,
        tz_name: str,
        hours_before: float = 2.0,
        poll_seconds: int = 60,
    ) -> None:
        self.db = db
        self.business_name = business_name
        self.tz_name = tz_name
        self.hours_before = hours_before
        self.poll_seconds = poll_seconds

    async def process_due_reminders(
        self,
        send_fn: SendFn,
        now_dt: datetime | None = None,
    ) -> int:
        """Send all due reminders and mark them reminded only after successful delivery."""
        tz = ZoneInfo(self.tz_name)
        current = now_dt.astimezone(tz) if now_dt is not None else datetime.now(tz)
        horizon = current + timedelta(hours=self.hours_before)

        due = self.db.get_due_reminders(
            current.isoformat(timespec="seconds"),
            horizon.isoformat(timespec="seconds"),
        )
        sent_count = 0
        for booking in due:
            text = format_reminder_text(booking, self.business_name, self.tz_name)
            try:
                await send_fn(booking.user_id, text)
            except Exception:
                logger.exception("Failed to send reminder for booking #%s", booking.id)
                continue
            self.db.mark_reminded(booking.id)
            sent_count += 1
        return sent_count

    async def run_forever(self, send_fn: SendFn, stop_event: asyncio.Event) -> None:
        """Run periodic reminder checks until stop_event is set."""
        logger.info(
            "Reminder loop started (hours_before=%.2f, poll_seconds=%d)",
            self.hours_before,
            self.poll_seconds,
        )
        while not stop_event.is_set():
            try:
                count = await self.process_due_reminders(send_fn)
                if count:
                    logger.info("Sent %d appointment reminder(s).", count)
            except Exception:
                logger.exception("Unhandled error in reminder loop")
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=self.poll_seconds)
            except asyncio.TimeoutError:
                continue
        logger.info("Reminder loop stopped.")
