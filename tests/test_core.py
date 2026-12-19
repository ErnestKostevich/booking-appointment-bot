"""Unit tests for Booking & Appointment Bot core logic (pure Python stdlib)."""

from __future__ import annotations

import asyncio
import csv
import io
import logging
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from bot.db import Database, SlotUnavailableError
from bot.handlers import format_admin_notification, format_booking_card
from bot.logging_setup import TokenRedactingFilter
from bot.reminders import ReminderService, format_reminder_text
from bot.slots import generate_available_slots, parse_service_spec


class BookingBotCoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "test_bookings.db"
        self.db = Database(self.db_path)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_seed_and_service_crud(self) -> None:
        first_seed = self.db.seed_default_services()
        self.assertEqual(first_seed, 4)
        # Second call is a no-op
        self.assertEqual(self.db.seed_default_services(), 0)
        self.assertEqual(len(self.db.list_services()), 4)

        added = self.db.add_service("Deep Massage", 60, "$70")
        self.assertEqual(added.name, "Deep Massage")
        self.assertEqual(len(self.db.list_services()), 5)

        self.assertTrue(self.db.deactivate_service(added.id))
        self.assertFalse(self.db.deactivate_service(added.id))
        self.assertEqual(len(self.db.list_services(active_only=True)), 4)

    def test_parse_service_spec(self) -> None:
        name, dur, price = parse_service_spec("Haircut | 45 | $30")
        self.assertEqual((name, dur, price), ("Haircut", 45, "$30"))
        with self.assertRaises(ValueError):
            parse_service_spec("Missing parts | 45")
        with self.assertRaises(ValueError):
            parse_service_spec("Bad duration | abc | $30")

    def test_slot_generation_excludes_past_and_overlaps(self) -> None:
        tz = ZoneInfo("UTC")
        target = date(2026, 12, 20)
        now = datetime(2026, 12, 20, 9, 15, tzinfo=tz)
        # Existing booking 10:00 - 11:00
        booked = [
            ("2026-12-20T10:00:00+00:00", "2026-12-20T11:00:00+00:00"),
        ]
        slots = generate_available_slots(
            target_date=target,
            duration_min=60,
            booked_intervals=booked,
            work_start_hour=9,
            work_end_hour=13,
            slot_step_min=30,
            tz_name="UTC",
            now_dt=now,
        )
        labels = [s.label for s in slots]
        # 09:00 is past; 09:30 overlaps 10:00-11:00; 10:00 & 10:30 overlap; 12:30+60m > 13:00
        self.assertEqual(labels, ["11:00", "11:30", "12:00"])

    def test_atomic_double_booking_prevention(self) -> None:
        svc = self.db.add_service("Consultation", 60, "$50")
        b1 = self.db.create_booking(
            user_id=101,
            username="alice",
            client_name="Alice",
            contact="+10000001",
            service_id=svc.id,
            start_iso="2026-12-21T10:00:00+00:00",
            end_iso="2026-12-21T11:00:00+00:00",
        )
        self.assertEqual(b1.status, "pending")

        # Exact overlap raises SlotUnavailableError
        with self.assertRaises(SlotUnavailableError):
            self.db.create_booking(
                user_id=102,
                username="bob",
                client_name="Bob",
                contact="+10000002",
                service_id=svc.id,
                start_iso="2026-12-21T10:00:00+00:00",
                end_iso="2026-12-21T11:00:00+00:00",
            )

        # Partial overlap (10:30-11:30) also raises SlotUnavailableError
        with self.assertRaises(SlotUnavailableError):
            self.db.create_booking(
                user_id=102,
                username="bob",
                client_name="Bob",
                contact="+10000002",
                service_id=svc.id,
                start_iso="2026-12-21T10:30:00+00:00",
                end_iso="2026-12-21T11:30:00+00:00",
            )

        # Back-to-back adjacent slot (11:00-12:00) succeeds
        b2 = self.db.create_booking(
            user_id=102,
            username="bob",
            client_name="Bob",
            contact="+10000002",
            service_id=svc.id,
            start_iso="2026-12-21T11:00:00+00:00",
            end_iso="2026-12-21T12:00:00+00:00",
        )
        self.assertEqual(b2.id, 2)

        # Cancelling b1 frees the 10:00-11:00 slot
        self.db.update_booking_status(b1.id, "cancelled")
        b3 = self.db.create_booking(
            user_id=103,
            username="carol",
            client_name="Carol",
            contact="@carol",
            service_id=svc.id,
            start_iso="2026-12-21T10:00:00+00:00",
            end_iso="2026-12-21T11:00:00+00:00",
        )
        self.assertEqual(b3.id, 3)

    def test_booking_crud_and_user_cancellation_ownership(self) -> None:
        svc = self.db.add_service("Haircut", 45, "$25")
        b = self.db.create_booking(
            user_id=500,
            username="client1",
            client_name="Client One",
            contact="@client1",
            service_id=svc.id,
            start_iso="2026-12-22T14:00:00+00:00",
            end_iso="2026-12-22T14:45:00+00:00",
        )
        # Another user cannot cancel user 500's booking
        self.assertIsNone(self.db.cancel_user_booking(b.id, user_id=999))
        self.assertEqual(self.db.get_booking(b.id).status, "pending")

        # Owner can cancel
        cancelled = self.db.cancel_user_booking(b.id, user_id=500)
        self.assertIsNotNone(cancelled)
        self.assertEqual(cancelled.status, "cancelled")

    def test_reminder_selection_delivery_and_dedupe(self) -> None:
        svc = self.db.add_service("Coaching", 60, "$80")
        tz = ZoneInfo("UTC")
        now = datetime(2026, 12, 23, 10, 0, tzinfo=tz)

        # Due in 1 hour (inside 2h window)
        due_booking = self.db.create_booking(
            user_id=701,
            username="dueuser",
            client_name="Due User",
            contact="@dueuser",
            service_id=svc.id,
            start_iso=(now + timedelta(hours=1)).isoformat(timespec="seconds"),
            end_iso=(now + timedelta(hours=2)).isoformat(timespec="seconds"),
            status="confirmed",
        )
        # Far away (5 hours later, outside 2h window)
        self.db.create_booking(
            user_id=702,
            username="lateruser",
            client_name="Later User",
            contact="@lateruser",
            service_id=svc.id,
            start_iso=(now + timedelta(hours=5)).isoformat(timespec="seconds"),
            end_iso=(now + timedelta(hours=6)).isoformat(timespec="seconds"),
            status="confirmed",
        )

        service = ReminderService(
            self.db,
            business_name="Studio",
            tz_name="UTC",
            hours_before=2.0,
        )
        sent: list[tuple[int, str]] = []

        async def fake_send(chat_id: int, text: str) -> None:
            sent.append((chat_id, text))

        count1 = asyncio.run(service.process_due_reminders(fake_send, now_dt=now))
        self.assertEqual(count1, 1)
        self.assertEqual(sent[0][0], 701)
        self.assertTrue(self.db.get_booking(due_booking.id).reminded)

        # Second pass must not double-send
        count2 = asyncio.run(service.process_due_reminders(fake_send, now_dt=now))
        self.assertEqual(count2, 0)
        self.assertEqual(len(sent), 1)

    def test_csv_export(self) -> None:
        svc = self.db.add_service("Express Trim", 30, "$20")
        self.db.create_booking(
            user_id=801,
            username="sam",
            client_name="Sam, Jr.",
            contact="@sam",
            service_id=svc.id,
            start_iso="2026-12-24T12:00:00+00:00",
            end_iso="2026-12-24T12:30:00+00:00",
        )
        raw_csv = self.db.export_bookings_csv()
        rows = list(csv.reader(io.StringIO(raw_csv)))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][0], "id")
        self.assertIn("Express Trim", rows[1])
        self.assertIn("Sam, Jr.", rows[1])

    def test_html_escaping_in_cards_and_reminders(self) -> None:
        svc = self.db.add_service("Cut & <Style>", 30, "$30")
        b = self.db.create_booking(
            user_id=901,
            username="xss_user",
            client_name="<script>alert(1)</script>",
            contact="a&b@example.com",
            service_id=svc.id,
            start_iso="2026-12-25T15:00:00+00:00",
            end_iso="2026-12-25T15:30:00+00:00",
        )
        card = format_booking_card(b, "UTC")
        admin_note = format_admin_notification(b, "Studio <Pro>", "UTC")
        rem = format_reminder_text(b, "Studio <Pro>", "UTC")

        for output in (card, admin_note, rem):
            self.assertNotIn("<script>", output)
            self.assertNotIn("<Style>", output)
            self.assertIn("&lt;Style&gt;", output)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", card)
        self.assertIn("Studio &lt;Pro&gt;", admin_note)

    def test_log_token_redaction(self) -> None:
        fake_token = "987654321:ABCDEFGHIJKLMNOPQRSTUVWXYZ123456"
        flt = TokenRedactingFilter(secrets=["super_secret_value"])
        record = logging.LogRecord(
            name="test",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="Calling https://api.telegram.org/bot%s/getMe with %s",
            args=(fake_token, "super_secret_value"),
            exc_info=None,
        )
        flt.filter(record)
        rendered = record.getMessage()
        self.assertNotIn(fake_token, rendered)
        self.assertNotIn("super_secret_value", rendered)
        self.assertIn("[REDACTED_TOKEN]", rendered)
        self.assertIn("[REDACTED]", rendered)


if __name__ == "__main__":
    unittest.main()
