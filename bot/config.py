"""Configuration loader for Booking & Appointment Bot (stdlib only)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo


def _load_dotenv(env_path: Path) -> None:
    """Load simple KEY=VALUE lines from .env without overriding existing env vars."""
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


def _parse_int_set(raw: str) -> frozenset[int]:
    result: set[int] = set()
    for part in raw.split(","):
        cleaned = part.strip()
        if cleaned:
            result.add(int(cleaned))
    return frozenset(result)


@dataclass(frozen=True)
class Settings:
    bot_token: str
    admin_ids: frozenset[int]
    admin_chat_id: int | None
    db_path: Path
    business_name: str
    timezone: str
    work_start_hour: int
    work_end_hour: int
    slot_step_min: int
    booking_days_ahead: int
    reminder_hours_before: float
    reminder_poll_seconds: int
    log_level: str

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    def is_admin(self, user_id: int) -> bool:
        return user_id in self.admin_ids

    @classmethod
    def from_env(cls, env_file: str | Path = ".env") -> "Settings":
        _load_dotenv(Path(env_file))

        bot_token = os.environ.get("BOT_TOKEN", "").strip()
        if not bot_token:
            raise ValueError("BOT_TOKEN is required.")

        admin_ids = _parse_int_set(os.environ.get("ADMIN_IDS", ""))
        raw_admin_chat = os.environ.get("ADMIN_CHAT_ID", "").strip()
        if raw_admin_chat:
            admin_chat_id: int | None = int(raw_admin_chat)
        elif admin_ids:
            admin_chat_id = min(admin_ids)
        else:
            admin_chat_id = None

        db_path = Path(os.environ.get("DB_PATH", "./data/bookings.db").strip())
        business_name = os.environ.get("BUSINESS_NAME", "Studio Booking").strip() or "Studio Booking"
        timezone = os.environ.get("TIMEZONE", "UTC").strip() or "UTC"
        # Validate timezone eagerly
        ZoneInfo(timezone)

        work_start_hour = int(os.environ.get("WORK_START_HOUR", "9"))
        work_end_hour = int(os.environ.get("WORK_END_HOUR", "19"))
        if not (0 <= work_start_hour < work_end_hour <= 24):
            raise ValueError("Working hours must satisfy 0 <= WORK_START_HOUR < WORK_END_HOUR <= 24.")

        slot_step_min = int(os.environ.get("SLOT_STEP_MIN", "30"))
        if slot_step_min < 5 or slot_step_min > 240:
            raise ValueError("SLOT_STEP_MIN must be between 5 and 240.")

        booking_days_ahead = int(os.environ.get("BOOKING_DAYS_AHEAD", "14"))
        if booking_days_ahead < 1 or booking_days_ahead > 90:
            raise ValueError("BOOKING_DAYS_AHEAD must be between 1 and 90.")

        reminder_hours_before = float(os.environ.get("REMINDER_HOURS_BEFORE", "2"))
        if reminder_hours_before <= 0:
            raise ValueError("REMINDER_HOURS_BEFORE must be positive.")

        reminder_poll_seconds = int(os.environ.get("REMINDER_POLL_SECONDS", "60"))
        if reminder_poll_seconds < 5:
            raise ValueError("REMINDER_POLL_SECONDS must be >= 5.")

        log_level = os.environ.get("LOG_LEVEL", "INFO").strip().upper() or "INFO"

        return cls(
            bot_token=bot_token,
            admin_ids=admin_ids,
            admin_chat_id=admin_chat_id,
            db_path=db_path,
            business_name=business_name,
            timezone=timezone,
            work_start_hour=work_start_hour,
            work_end_hour=work_end_hour,
            slot_step_min=slot_step_min,
            booking_days_ahead=booking_days_ahead,
            reminder_hours_before=reminder_hours_before,
            reminder_poll_seconds=reminder_poll_seconds,
            log_level=log_level,
        )
