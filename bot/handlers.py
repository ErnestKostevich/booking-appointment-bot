"""Telegram FSM booking handlers & admin controls (aiogram v3)."""

from __future__ import annotations

import html
import logging
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from bot.config import Settings
from bot.db import Booking, Database, SlotUnavailableError
from bot.slots import (
    day_bounds_iso,
    generate_available_slots,
    get_available_dates,
    parse_service_spec,
)

logger = logging.getLogger(__name__)

STATUS_BADGE = {
    "pending": "🟡 Pending",
    "confirmed": "🟢 Confirmed",
    "cancelled": "🔴 Cancelled",
    "completed": "✅ Completed",
}


def format_booking_card(booking: Booking, tz_name: str) -> str:
    """Format an HTML-escaped booking summary card."""
    tz = ZoneInfo(tz_name)
    start_dt = datetime.fromisoformat(booking.start_iso).astimezone(tz)
    end_dt = datetime.fromisoformat(booking.end_iso).astimezone(tz)
    badge = STATUS_BADGE.get(booking.status, html.escape(booking.status))
    user_ref = f" (@{html.escape(booking.username)})" if booking.username else ""
    return (
        f"<b>Booking #{booking.id}</b> — {badge}\n"
        f"<b>Service:</b> {html.escape(booking.service_name)} ({booking.duration_min} min)\n"
        f"<b>Price:</b> {html.escape(booking.price_label)}\n"
        f"<b>Date &amp; Time:</b> {start_dt.strftime('%Y-%m-%d %H:%M')}–{end_dt.strftime('%H:%M')} "
        f"({html.escape(tz_name)})\n"
        f"<b>Client:</b> {html.escape(booking.client_name)}{user_ref}\n"
        f"<b>Contact:</b> {html.escape(booking.contact)}"
    )


def format_admin_notification(booking: Booking, business_name: str, tz_name: str) -> str:
    """Build HTML-safe notification sent to ADMIN_CHAT_ID when a booking is created."""
    return (
        f"📥 <b>New Booking — {html.escape(business_name)}</b>\n\n"
        + format_booking_card(booking, tz_name)
    )


def build_router(settings: Settings, db: Database):
    """Build and return the aiogram v3 Router for client and admin flows."""
    from aiogram import Bot, F, Router
    from aiogram.filters import Command, CommandStart
    from aiogram.fsm.context import FSMContext
    from aiogram.fsm.state import State, StatesGroup
    from aiogram.types import BufferedInputFile, CallbackQuery, Message
    from aiogram.utils.keyboard import InlineKeyboardBuilder

    router = Router(name="booking")

    class BookingFlow(StatesGroup):
        choosing_service = State()
        choosing_date = State()
        choosing_slot = State()
        entering_name = State()
        entering_contact = State()
        confirming = State()

    def _services_keyboard():
        kb = InlineKeyboardBuilder()
        for svc in db.list_services(active_only=True):
            kb.button(
                text=f"{svc.name} · {svc.duration_min}m · {svc.price_label}",
                callback_data=f"svc:{svc.id}",
            )
        kb.adjust(1)
        return kb.as_markup()

    def _dates_keyboard(service_id: int):
        now_dt = datetime.now(settings.tz)
        kb = InlineKeyboardBuilder()
        for d in get_available_dates(now_dt, settings.booking_days_ahead):
            kb.button(
                text=d.strftime("%a, %d %b"),
                callback_data=f"date:{service_id}:{d.isoformat()}",
            )
        kb.button(text="⬅️ Back to services", callback_data="bk:services")
        kb.adjust(2)
        return kb.as_markup()

    def _slots_keyboard(service_id: int, target_date: date, duration_min: int):
        day_start, day_end = day_bounds_iso(target_date, settings.timezone)
        booked = db.get_booked_intervals(day_start, day_end)
        slots = generate_available_slots(
            target_date=target_date,
            duration_min=duration_min,
            booked_intervals=booked,
            work_start_hour=settings.work_start_hour,
            work_end_hour=settings.work_end_hour,
            slot_step_min=settings.slot_step_min,
            tz_name=settings.timezone,
            now_dt=datetime.now(settings.tz),
        )
        kb = InlineKeyboardBuilder()
        for slot in slots:
            kb.button(
                text=slot.label,
                callback_data=f"slot:{service_id}:{target_date.isoformat()}:{slot.label}",
            )
        kb.adjust(4)
        kb.row()
        kb.button(text="⬅️ Pick another date", callback_data=f"svc:{service_id}")
        return kb.as_markup(), len(slots)

    def _admin_booking_keyboard(booking_id: int):
        kb = InlineKeyboardBuilder()
        kb.button(text="✅ Approve", callback_data=f"adm:approve:{booking_id}")
        kb.button(text="❌ Cancel", callback_data=f"adm:cancel:{booking_id}")
        kb.adjust(2)
        return kb.as_markup()

    # ── Client commands ───────────────────────────────────────────────────

    @router.message(CommandStart())
    @router.message(Command("book"))
    async def cmd_start_booking(message: Message, state: FSMContext) -> None:
        await state.clear()
        services = db.list_services(active_only=True)
        if not services:
            await message.answer(
                f"👋 <b>{html.escape(settings.business_name)}</b>\n\n"
                "No services are currently available. Please check back later."
            )
            return
        await state.set_state(BookingFlow.choosing_service)
        await message.answer(
            f"👋 <b>Welcome to {html.escape(settings.business_name)}!</b>\n"
            "Select a service below to book an appointment.\n\n"
            "Commands: /book · /my_bookings · /cancel",
            reply_markup=_services_keyboard(),
        )

    @router.message(Command("cancel"))
    async def cmd_cancel_flow(message: Message, state: FSMContext) -> None:
        await state.clear()
        await message.answer("Booking flow cancelled. Send /book anytime to start again.")

    @router.callback_query(F.data == "bk:services")
    async def cb_back_to_services(callback: CallbackQuery, state: FSMContext) -> None:
        await state.set_state(BookingFlow.choosing_service)
        await callback.message.edit_text(
            f"<b>{html.escape(settings.business_name)}</b> — select a service:",
            reply_markup=_services_keyboard(),
        )
        await callback.answer()

    @router.callback_query(F.data.startswith("svc:"))
    async def cb_pick_service(callback: CallbackQuery, state: FSMContext) -> None:
        service_id = int(callback.data.split(":", 1)[1])
        svc = db.get_service(service_id)
        if not svc or not svc.active:
            await callback.answer("Service is no longer available.", show_alert=True)
            return
        await state.update_data(service_id=svc.id)
        await state.set_state(BookingFlow.choosing_date)
        await callback.message.edit_text(
            f"<b>Service:</b> {html.escape(svc.name)} ({svc.duration_min} min · {html.escape(svc.price_label)})\n"
            "Pick a date:",
            reply_markup=_dates_keyboard(svc.id),
        )
        await callback.answer()

    @router.callback_query(F.data.startswith("date:"))
    async def cb_pick_date(callback: CallbackQuery, state: FSMContext) -> None:
        _, raw_svc_id, raw_date = callback.data.split(":", 2)
        service_id = int(raw_svc_id)
        svc = db.get_service(service_id)
        if not svc or not svc.active:
            await callback.answer("Service is no longer available.", show_alert=True)
            return
        target_date = date.fromisoformat(raw_date)
        markup, slot_count = _slots_keyboard(svc.id, target_date, svc.duration_min)
        if slot_count == 0:
            await callback.answer("No open slots left on this date. Pick another day.", show_alert=True)
            return
        await state.update_data(service_id=svc.id, target_date=raw_date)
        await state.set_state(BookingFlow.choosing_slot)
        await callback.message.edit_text(
            f"<b>Service:</b> {html.escape(svc.name)}\n"
            f"<b>Date:</b> {target_date.strftime('%A, %d %b %Y')} ({html.escape(settings.timezone)})\n"
            "Pick an open time slot:",
            reply_markup=markup,
        )
        await callback.answer()

    @router.callback_query(F.data.startswith("slot:"))
    async def cb_pick_slot(callback: CallbackQuery, state: FSMContext) -> None:
        _, raw_svc_id, raw_date, hhmm = callback.data.split(":", 3)
        service_id = int(raw_svc_id)
        svc = db.get_service(service_id)
        if not svc or not svc.active:
            await callback.answer("Service is no longer available.", show_alert=True)
            return
        await state.update_data(service_id=svc.id, target_date=raw_date, slot_hhmm=hhmm)
        await state.set_state(BookingFlow.entering_name)
        await callback.message.edit_text(
            f"<b>Selected:</b> {html.escape(svc.name)} on <b>{html.escape(raw_date)} at {html.escape(hhmm)}</b>\n\n"
            "Please enter your <b>name</b>:"
        )
        await callback.answer()

    @router.message(BookingFlow.entering_name)
    async def msg_enter_name(message: Message, state: FSMContext) -> None:
        name = (message.text or "").strip()
        if len(name) < 2 or len(name) > 80:
            await message.answer("Please enter a valid name (2–80 characters).")
            return
        await state.update_data(client_name=name)
        await state.set_state(BookingFlow.entering_contact)
        await message.answer(
            "Great! Now enter your <b>phone number or Telegram @handle</b> for confirmation:"
        )

    @router.message(BookingFlow.entering_contact)
    async def msg_enter_contact(message: Message, state: FSMContext) -> None:
        contact = (message.text or "").strip()
        if len(contact) < 3 or len(contact) > 80:
            await message.answer("Please enter a valid phone number or @handle (3–80 characters).")
            return
        data = await state.get_data()
        svc = db.get_service(int(data["service_id"]))
        if not svc:
            await state.clear()
            await message.answer("Service was removed. Please start again with /book.")
            return

        await state.update_data(contact=contact)
        await state.set_state(BookingFlow.confirming)

        kb = InlineKeyboardBuilder()
        kb.button(text="✅ Confirm Booking", callback_data="bk:confirm")
        kb.button(text="❌ Cancel", callback_data="bk:abort")
        kb.adjust(2)

        await message.answer(
            "<b>Please review your booking:</b>\n\n"
            f"<b>Service:</b> {html.escape(svc.name)} ({svc.duration_min} min · {html.escape(svc.price_label)})\n"
            f"<b>Date &amp; Time:</b> {html.escape(data['target_date'])} {html.escape(data['slot_hhmm'])} "
            f"({html.escape(settings.timezone)})\n"
            f"<b>Name:</b> {html.escape(data['client_name'])}\n"
            f"<b>Contact:</b> {html.escape(contact)}",
            reply_markup=kb.as_markup(),
        )

    @router.callback_query(F.data == "bk:abort")
    async def cb_abort_booking(callback: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        await callback.message.edit_text("Booking cancelled. Send /book anytime to start over.")
        await callback.answer()

    @router.callback_query(F.data == "bk:confirm", BookingFlow.confirming)
    async def cb_confirm_booking(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
        data = await state.get_data()
        svc = db.get_service(int(data["service_id"]))
        if not svc:
            await state.clear()
            await callback.message.edit_text("Service no longer exists. Use /book to choose another.")
            await callback.answer()
            return

        hour, minute = (int(x) for x in str(data["slot_hhmm"]).split(":", 1))
        d = date.fromisoformat(str(data["target_date"]))
        start_dt = datetime(d.year, d.month, d.day, hour, minute, tzinfo=settings.tz)
        end_dt = start_dt + timedelta(minutes=svc.duration_min)

        try:
            booking = db.create_booking(
                user_id=callback.from_user.id,
                username=callback.from_user.username or "",
                client_name=str(data["client_name"]),
                contact=str(data["contact"]),
                service_id=svc.id,
                start_iso=start_dt.isoformat(timespec="seconds"),
                end_iso=end_dt.isoformat(timespec="seconds"),
            )
        except SlotUnavailableError:
            await state.clear()
            await callback.message.edit_text(
                "⚠️ Sorry — that time slot was just booked by someone else.\n"
                "Please run /book to choose another open slot."
            )
            await callback.answer("Slot already taken.", show_alert=True)
            return

        await state.clear()
        await callback.message.edit_text(
            "✅ <b>Booking received!</b>\n\n"
            + format_booking_card(booking, settings.timezone)
            + "\n\nWe will send you a reminder before your appointment. View or cancel anytime via /my_bookings."
        )
        await callback.answer("Booked!")

        if settings.admin_chat_id is not None:
            try:
                await bot.send_message(
                    chat_id=settings.admin_chat_id,
                    text=format_admin_notification(booking, settings.business_name, settings.timezone),
                    reply_markup=_admin_booking_keyboard(booking.id),
                )
            except Exception:
                logger.exception("Failed to notify ADMIN_CHAT_ID for booking #%s", booking.id)

    @router.message(Command("my_bookings"))
    async def cmd_my_bookings(message: Message) -> None:
        now_iso = datetime.now(settings.tz).isoformat(timespec="seconds")
        items = db.list_user_bookings(message.from_user.id, from_iso=now_iso)
        if not items:
            await message.answer("You have no upcoming bookings. Use /book to schedule one.")
            return
        for booking in items:
            kb = InlineKeyboardBuilder()
            kb.button(text="❌ Cancel booking", callback_data=f"ucancel:{booking.id}")
            await message.answer(
                format_booking_card(booking, settings.timezone),
                reply_markup=kb.as_markup(),
            )

    @router.callback_query(F.data.startswith("ucancel:"))
    async def cb_user_cancel(callback: CallbackQuery, bot: Bot) -> None:
        booking_id = int(callback.data.split(":", 1)[1])
        cancelled = db.cancel_user_booking(booking_id, callback.from_user.id)
        if not cancelled:
            await callback.answer("Booking not found or already cancelled.", show_alert=True)
            return
        await callback.message.edit_text(
            "🔴 <b>Booking cancelled.</b>\n\n"
            + format_booking_card(cancelled, settings.timezone)
        )
        await callback.answer("Cancelled.")
        if settings.admin_chat_id is not None:
            try:
                await bot.send_message(
                    chat_id=settings.admin_chat_id,
                    text=f"ℹ️ Client cancelled <b>Booking #{cancelled.id}</b> ({html.escape(cancelled.client_name)}).",
                )
            except Exception:
                logger.exception("Failed to notify admin of user cancellation #%s", cancelled.id)

    # ── Admin commands ────────────────────────────────────────────────────

    def _check_admin(user_id: int) -> bool:
        return settings.is_admin(user_id)

    @router.message(Command("admin"))
    async def cmd_admin(message: Message) -> None:
        if not _check_admin(message.from_user.id):
            await message.answer("⛔ Admin access required.")
            return
        now_iso = datetime.now(settings.tz).isoformat(timespec="seconds")
        upcoming = db.list_upcoming_bookings(from_iso=now_iso, limit=20)
        services = db.list_services(active_only=True)

        svc_lines = "\n".join(
            f"• <code>#{s.id}</code> {html.escape(s.name)} — {s.duration_min}m · {html.escape(s.price_label)}"
            for s in services
        ) or "<i>None</i>"

        await message.answer(
            f"🛠 <b>Admin Panel — {html.escape(settings.business_name)}</b>\n\n"
            f"<b>Active Services ({len(services)}):</b>\n{svc_lines}\n\n"
            "<b>Commands:</b>\n"
            "• <code>/add_service Name | 45 | $30</code>\n"
            "• <code>/del_service &lt;id&gt;</code>\n"
            "• <code>/export_bookings</code> (CSV download)\n\n"
            f"<b>Upcoming Bookings ({len(upcoming)}):</b>"
        )
        for booking in upcoming:
            await message.answer(
                format_booking_card(booking, settings.timezone),
                reply_markup=_admin_booking_keyboard(booking.id),
            )

    @router.callback_query(F.data.startswith("adm:"))
    async def cb_admin_action(callback: CallbackQuery, bot: Bot) -> None:
        if not _check_admin(callback.from_user.id):
            await callback.answer("⛔ Admin access required.", show_alert=True)
            return
        _, action, raw_id = callback.data.split(":", 2)
        booking_id = int(raw_id)
        new_status = "confirmed" if action == "approve" else "cancelled"
        updated = db.update_booking_status(booking_id, new_status)
        if not updated:
            await callback.answer("Booking not found.", show_alert=True)
            return
        await callback.message.edit_text(format_booking_card(updated, settings.timezone))
        await callback.answer(f"Marked as {new_status}.")

        client_msg = (
            f"🟢 Your <b>Booking #{updated.id}</b> has been <b>confirmed</b>!\n\n"
            if new_status == "confirmed"
            else f"🔴 Your <b>Booking #{updated.id}</b> was <b>cancelled</b> by the studio.\n\n"
        )
        try:
            await bot.send_message(
                chat_id=updated.user_id,
                text=client_msg + format_booking_card(updated, settings.timezone),
            )
        except Exception:
            logger.exception("Failed to notify client %s for booking #%s", updated.user_id, updated.id)

    @router.message(Command("add_service"))
    async def cmd_add_service(message: Message) -> None:
        if not _check_admin(message.from_user.id):
            await message.answer("⛔ Admin access required.")
            return
        raw_args = (message.text or "").partition(" ")[2].strip()
        try:
            name, duration_min, price_label = parse_service_spec(raw_args)
            svc = db.add_service(name, duration_min, price_label)
        except ValueError as exc:
            await message.answer(f"⚠️ {html.escape(str(exc))}")
            return
        await message.answer(
            f"✅ Service added: <code>#{svc.id}</code> <b>{html.escape(svc.name)}</b> "
            f"({svc.duration_min} min · {html.escape(svc.price_label)})"
        )

    @router.message(Command("del_service"))
    async def cmd_del_service(message: Message) -> None:
        if not _check_admin(message.from_user.id):
            await message.answer("⛔ Admin access required.")
            return
        raw_id = (message.text or "").partition(" ")[2].strip()
        if not raw_id.isdigit():
            await message.answer("Usage: <code>/del_service &lt;id&gt;</code>")
            return
        removed = db.deactivate_service(int(raw_id))
        if removed:
            await message.answer(f"🗑 Service <code>#{raw_id}</code> deactivated.")
        else:
            await message.answer(f"Service <code>#{raw_id}</code> not found or already inactive.")

    @router.message(Command("export_bookings"))
    async def cmd_export_bookings(message: Message) -> None:
        if not _check_admin(message.from_user.id):
            await message.answer("⛔ Admin access required.")
            return
        csv_data = db.export_bookings_csv().encode("utf-8")
        doc = BufferedInputFile(csv_data, filename="bookings.csv")
        await message.answer_document(doc, caption="📊 Full bookings export (UTF-8 CSV)")

    return router
