"""SQLite (WAL mode) persistence layer for services and atomic slot bookings."""

from __future__ import annotations

import csv
import io
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

ACTIVE_STATUSES = ("pending", "confirmed")
ALL_STATUSES = ("pending", "confirmed", "cancelled", "completed")

DEFAULT_DEMO_SERVICES: tuple[tuple[str, int, str], ...] = (
    ("Classic Haircut / Стрижка", 45, "$25"),
    ("Beard Trim & Styling / Оформление бороды", 30, "$15"),
    ("1-on-1 Consultation / Консультация", 60, "$40"),
    ("Full Combo Package / Комплекс", 90, "$55"),
)


class SlotUnavailableError(Exception):
    """Raised when a requested time slot overlaps an existing active booking."""


@dataclass(frozen=True)
class Service:
    id: int
    name: str
    duration_min: int
    price_label: str
    active: bool
    created_at: str


@dataclass(frozen=True)
class Booking:
    id: int
    user_id: int
    username: str
    client_name: str
    contact: str
    service_id: int
    service_name: str
    duration_min: int
    price_label: str
    start_iso: str
    end_iso: str
    status: str
    reminded: bool
    notes: str
    created_at: str


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    """Thread-safe SQLite WAL database with atomic double-booking protection."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=10.0,
            isolation_level=None,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS services (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    duration_min INTEGER NOT NULL CHECK (duration_min > 0),
                    price_label TEXT NOT NULL,
                    active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS bookings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    username TEXT NOT NULL DEFAULT '',
                    client_name TEXT NOT NULL,
                    contact TEXT NOT NULL,
                    service_id INTEGER NOT NULL REFERENCES services(id),
                    service_name TEXT NOT NULL,
                    duration_min INTEGER NOT NULL,
                    price_label TEXT NOT NULL,
                    start_iso TEXT NOT NULL,
                    end_iso TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    reminded INTEGER NOT NULL DEFAULT 0,
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_bookings_time_status
                    ON bookings(start_iso, end_iso, status);

                CREATE INDEX IF NOT EXISTS idx_bookings_user_status
                    ON bookings(user_id, status);
                """
            )

    # ── Services ──────────────────────────────────────────────────────────

    def seed_default_services(self) -> int:
        """Seed realistic demo services if the services table is empty. Returns count inserted."""
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM services").fetchone()
            if row and row["cnt"] > 0:
                return 0
            now = _utc_now_iso()
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.executemany(
                    "INSERT INTO services (name, duration_min, price_label, active, created_at) "
                    "VALUES (?, ?, ?, 1, ?)",
                    [(name, dur, price, now) for name, dur, price in DEFAULT_DEMO_SERVICES],
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            return len(DEFAULT_DEMO_SERVICES)

    def add_service(self, name: str, duration_min: int, price_label: str) -> Service:
        cleaned_name = name.strip()
        cleaned_price = price_label.strip()
        if not cleaned_name:
            raise ValueError("Service name cannot be empty.")
        if duration_min < 5 or duration_min > 720:
            raise ValueError("Duration must be between 5 and 720 minutes.")
        if not cleaned_price:
            raise ValueError("Price label cannot be empty.")

        now = _utc_now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO services (name, duration_min, price_label, active, created_at) "
                "VALUES (?, ?, ?, 1, ?)",
                (cleaned_name, duration_min, cleaned_price, now),
            )
            service_id = int(cur.lastrowid)
        return Service(
            id=service_id,
            name=cleaned_name,
            duration_min=duration_min,
            price_label=cleaned_price,
            active=True,
            created_at=now,
        )

    def list_services(self, active_only: bool = True) -> list[Service]:
        query = "SELECT * FROM services"
        if active_only:
            query += " WHERE active = 1"
        query += " ORDER BY id ASC"
        with self._connect() as conn:
            rows = conn.execute(query).fetchall()
        return [self._row_to_service(r) for r in rows]

    def get_service(self, service_id: int) -> Service | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM services WHERE id = ?", (service_id,)).fetchone()
        return self._row_to_service(row) if row else None

    def deactivate_service(self, service_id: int) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE services SET active = 0 WHERE id = ? AND active = 1",
                (service_id,),
            )
            return cur.rowcount > 0

    # ── Bookings ──────────────────────────────────────────────────────────

    def create_booking(
        self,
        *,
        user_id: int,
        username: str,
        client_name: str,
        contact: str,
        service_id: int,
        start_iso: str,
        end_iso: str,
        notes: str = "",
        status: str = "pending",
    ) -> Booking:
        """Atomically verify slot availability and insert a booking (prevents double-booking)."""
        if status not in ALL_STATUSES:
            raise ValueError(f"Invalid status: {status}")
        if end_iso <= start_iso:
            raise ValueError("Booking end time must be after start time.")

        now = _utc_now_iso()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                svc_row = conn.execute(
                    "SELECT * FROM services WHERE id = ? AND active = 1",
                    (service_id,),
                ).fetchone()
                if not svc_row:
                    raise ValueError(f"Active service #{service_id} not found.")

                conflict = conn.execute(
                    """
                    SELECT id FROM bookings
                    WHERE status IN ('pending', 'confirmed')
                      AND start_iso < ?
                      AND end_iso > ?
                    LIMIT 1
                    """,
                    (end_iso, start_iso),
                ).fetchone()
                if conflict:
                    raise SlotUnavailableError("Selected time slot is already booked.")

                cur = conn.execute(
                    """
                    INSERT INTO bookings (
                        user_id, username, client_name, contact,
                        service_id, service_name, duration_min, price_label,
                        start_iso, end_iso, status, reminded, notes, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                    """,
                    (
                        user_id,
                        username.strip(),
                        client_name.strip(),
                        contact.strip(),
                        int(svc_row["id"]),
                        str(svc_row["name"]),
                        int(svc_row["duration_min"]),
                        str(svc_row["price_label"]),
                        start_iso,
                        end_iso,
                        status,
                        notes.strip(),
                        now,
                    ),
                )
                booking_id = int(cur.lastrowid)
                row = conn.execute("SELECT * FROM bookings WHERE id = ?", (booking_id,)).fetchone()
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

        return self._row_to_booking(row)

    def get_booking(self, booking_id: int) -> Booking | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM bookings WHERE id = ?", (booking_id,)).fetchone()
        return self._row_to_booking(row) if row else None

    def get_booked_intervals(
        self,
        day_start_iso: str,
        day_end_iso: str,
        statuses: Iterable[str] = ACTIVE_STATUSES,
    ) -> list[tuple[str, str]]:
        status_list = tuple(statuses)
        placeholders = ",".join("?" for _ in status_list)
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT start_iso, end_iso FROM bookings
                WHERE status IN ({placeholders})
                  AND start_iso < ?
                  AND end_iso > ?
                ORDER BY start_iso ASC
                """,
                (*status_list, day_end_iso, day_start_iso),
            ).fetchall()
        return [(str(r["start_iso"]), str(r["end_iso"])) for r in rows]

    def list_user_bookings(self, user_id: int, from_iso: str | None = None) -> list[Booking]:
        params: list[object] = [user_id]
        query = (
            "SELECT * FROM bookings "
            "WHERE user_id = ? AND status IN ('pending', 'confirmed')"
        )
        if from_iso:
            query += " AND end_iso >= ?"
            params.append(from_iso)
        query += " ORDER BY start_iso ASC"
        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
        return [self._row_to_booking(r) for r in rows]

    def list_upcoming_bookings(self, from_iso: str, limit: int = 30) -> list[Booking]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM bookings
                WHERE status IN ('pending', 'confirmed')
                  AND end_iso >= ?
                ORDER BY start_iso ASC
                LIMIT ?
                """,
                (from_iso, limit),
            ).fetchall()
        return [self._row_to_booking(r) for r in rows]

    def update_booking_status(self, booking_id: int, status: str) -> Booking | None:
        if status not in ALL_STATUSES:
            raise ValueError(f"Invalid status: {status}")
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE bookings SET status = ? WHERE id = ?",
                (status, booking_id),
            )
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM bookings WHERE id = ?", (booking_id,)).fetchone()
        return self._row_to_booking(row) if row else None

    def cancel_user_booking(self, booking_id: int, user_id: int) -> Booking | None:
        """Cancel a booking only if it belongs to user_id and is currently active."""
        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE bookings
                SET status = 'cancelled'
                WHERE id = ? AND user_id = ? AND status IN ('pending', 'confirmed')
                """,
                (booking_id, user_id),
            )
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM bookings WHERE id = ?", (booking_id,)).fetchone()
        return self._row_to_booking(row) if row else None

    # ── Reminders ─────────────────────────────────────────────────────────

    def get_due_reminders(self, now_iso: str, horizon_iso: str) -> list[Booking]:
        """Return active, un-reminded bookings starting in (now_iso, horizon_iso]."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM bookings
                WHERE status IN ('pending', 'confirmed')
                  AND reminded = 0
                  AND start_iso > ?
                  AND start_iso <= ?
                ORDER BY start_iso ASC
                """,
                (now_iso, horizon_iso),
            ).fetchall()
        return [self._row_to_booking(r) for r in rows]

    def mark_reminded(self, booking_id: int) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE bookings SET reminded = 1 WHERE id = ? AND reminded = 0",
                (booking_id,),
            )
            return cur.rowcount > 0

    # ── Export ────────────────────────────────────────────────────────────

    def export_bookings_csv(self) -> str:
        """Return all bookings serialized as UTF-8 CSV."""
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            [
                "id",
                "status",
                "start_iso",
                "end_iso",
                "service_name",
                "duration_min",
                "price_label",
                "client_name",
                "contact",
                "user_id",
                "username",
                "reminded",
                "notes",
                "created_at",
            ]
        )
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM bookings ORDER BY start_iso DESC, id DESC").fetchall()
        for r in rows:
            writer.writerow(
                [
                    r["id"],
                    r["status"],
                    r["start_iso"],
                    r["end_iso"],
                    r["service_name"],
                    r["duration_min"],
                    r["price_label"],
                    r["client_name"],
                    r["contact"],
                    r["user_id"],
                    r["username"],
                    r["reminded"],
                    r["notes"],
                    r["created_at"],
                ]
            )
        return buf.getvalue()

    @staticmethod
    def _row_to_service(row: sqlite3.Row) -> Service:
        return Service(
            id=int(row["id"]),
            name=str(row["name"]),
            duration_min=int(row["duration_min"]),
            price_label=str(row["price_label"]),
            active=bool(row["active"]),
            created_at=str(row["created_at"]),
        )

    @staticmethod
    def _row_to_booking(row: sqlite3.Row) -> Booking:
        return Booking(
            id=int(row["id"]),
            user_id=int(row["user_id"]),
            username=str(row["username"]),
            client_name=str(row["client_name"]),
            contact=str(row["contact"]),
            service_id=int(row["service_id"]),
            service_name=str(row["service_name"]),
            duration_min=int(row["duration_min"]),
            price_label=str(row["price_label"]),
            start_iso=str(row["start_iso"]),
            end_iso=str(row["end_iso"]),
            status=str(row["status"]),
            reminded=bool(row["reminded"]),
            notes=str(row["notes"]),
            created_at=str(row["created_at"]),
        )
