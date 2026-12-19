# 📅 Booking & Appointment Bot

**Self-hosted Telegram bot for online bookings and automatic reminders: zero paid APIs.**

![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![Telegram Bot](https://img.shields.io/badge/Telegram-aiogram%20v3-26A5E4?logo=telegram&logoColor=white)
![SQLite](https://img.shields.io/badge/SQLite-WAL-003B57?logo=sqlite&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-ready-2496ED?logo=docker&logoColor=white)
![Paid APIs](https://img.shields.io/badge/Paid%20APIs-%240-22c55e)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

<p align="center">
  <a href="https://t.me/ernest_bots_demo_bot">
    <img src="https://ernest-kostevich.vercel.app/demos/booking-demo.gif" alt="Booking & Appointment Bot Live Demo" width="680" />
  </a>
</p>

<p align="center">
  <a href="https://t.me/ernest_bots_demo_bot"><strong>🚀 Try Live Interactive Demo Bot (@ernest_bots_demo_bot)</strong></a>
  &nbsp;·&nbsp;
  <a href="https://ernest-kostevich.vercel.app/demos/booking-appointment-bot-demo.mp4"><strong>🎬 Watch HD MP4 (0:22)</strong></a>
  &nbsp;·&nbsp;
  <a href="https://t.me/ErnKostevich"><strong>💬 Order Turnkey ($79–$149)</strong></a>
</p>

> 🚀 **[Try the Live Demo →](https://t.me/ernest_bots_demo_bot)** [@ernest_bots_demo_bot](https://t.me/ernest_bots_demo_bot): a live 24/7 interactive Telegram showcase (EN/RU: booking, shop, alerts).
>
> 💬 **Need a custom bot?** Message [@ErnKostevich](https://t.me/ErnKostevich).

Clients pick a service, a date and a free time slot right inside Telegram. You get an instant notification with Approve / Cancel buttons, and the bot reminds the client before the visit. Built for barbershops, beauty studios, tutors, coaches, clinics and local businesses. Only two dependencies: `aiogram` and `tzdata`.

---

## ✨ Features

- 🗂️ **Service catalog in SQLite**: name, duration (minutes), price label, active flag. Seeds 4 demo services on first run.
- 🕒 **Smart slot calendar**: built from `WORK_START_HOUR`, `WORK_END_HOUR`, `SLOT_STEP_MIN`, `BOOKING_DAYS_AHEAD` and `TIMEZONE`; past and overlapping slots are hidden.
- 🔐 **Atomic double-booking protection**: SQLite `BEGIN IMMEDIATE` transactions, so two clients can never take overlapping slots.
- 🧭 **Step-by-step client flow (FSM)**: service → date → slot → name → phone/@handle → confirm → instant alert to `ADMIN_CHAT_ID`.
- 👤 **Self-service**: `/my_bookings` to view and cancel upcoming appointments.
- ⏰ **Automatic reminders**: background `asyncio` loop sends a reminder `REMINDER_HOURS_BEFORE` hours ahead and marks `reminded = 1`, so it never double-sends.
- 🛠️ **Admin panel** restricted to `ADMIN_IDS`, with CSV export.

**Production safety built in:**
- 🔒 Token-redacting log filter: `BOT_TOKEN` never lands in logs.
- 🧼 HTML escaping on all user input.
- 🗄️ SQLite WAL mode.
- 🐳 Docker image runs as a non-root user.
- ✅ Unit tests included (`tests/test_core.py`, stdlib `unittest`, no API keys needed).

---

## 🤖 Commands

| Command | Who | Description |
|---|---|---|
| `/start`, `/book` | Client | Start a booking |
| `/cancel` | Client | Cancel the current booking flow |
| `/my_bookings` | Client | View and cancel your upcoming bookings |
| `/admin` | Admin | Active services and upcoming bookings with Approve / Cancel buttons (the client is notified) |
| `/add_service <name> \| <duration_min> \| <price>` | Admin | Add a service, e.g. `/add_service Haircut \| 45 \| $25` |
| `/del_service <id>` | Admin | Deactivate a service |
| `/export_bookings` | Admin | Download `bookings.csv` (UTF-8) |

---

## ⚙️ Configuration (`.env.example`)

| Variable | Default | Description |
|---|---|---|
| `BOT_TOKEN` | *(required)* | Token from @BotFather |
| `ADMIN_IDS` | *(required)* | Comma-separated numeric Telegram user IDs with admin access |
| `ADMIN_CHAT_ID` | first `ADMIN_IDS` entry | Chat/group that receives new-booking alerts |
| `BUSINESS_NAME` | `Studio Booking` | Display name in bot messages |
| `TIMEZONE` | `UTC` | IANA timezone, e.g. `Europe/Rome` |
| `WORK_START_HOUR` | `9` | Working day start (24h) |
| `WORK_END_HOUR` | `19` | Working day end (24h) |
| `SLOT_STEP_MIN` | `30` | Slot step in minutes |
| `BOOKING_DAYS_AHEAD` | `14` | How many days ahead clients can book |
| `REMINDER_HOURS_BEFORE` | `2` | Reminder lead time in hours |
| `REMINDER_POLL_SECONDS` | `60` | Reminder loop interval |
| `DB_PATH` | `./data/bookings.db` | SQLite database path |
| `LOG_LEVEL` | `INFO` | Logging level |

---

## 🚀 Quick Start

### Local
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # set BOT_TOKEN and ADMIN_IDS
python main.py
```

### Docker
```bash
cp .env.example .env   # set BOT_TOKEN and ADMIN_IDS
mkdir -p data
docker build -t booking-appointment-bot:latest .
docker run -d --name booking-bot --restart unless-stopped \
  --env-file .env -v "$(pwd)/data:/app/data" booking-appointment-bot:latest
```

### Tests
```bash
python3 -m unittest discover -s tests -v
```

---

## 🏗️ Architecture

```text
booking-appointment-bot/
├── main.py               # entrypoint: config, DB init, seeding, polling + reminder loop
├── bot/
│   ├── config.py         # .env loading and validation
│   ├── db.py             # SQLite WAL, services, atomic bookings, CSV export
│   ├── slots.py          # working-hours slot generation and overlap filtering
│   ├── handlers.py       # aiogram v3 routers: client FSM and admin commands
│   ├── reminders.py      # asyncio reminder loop without duplicates
│   └── logging_setup.py  # token-redacting logger
├── tests/test_core.py    # unit tests (stdlib unittest)
├── Dockerfile            # python:3.12-slim, non-root user
├── requirements.txt      # aiogram, tzdata
└── .env.example
```

---

## 💼 Need it tailored?

> **Need custom booking rules, multi-staff slots, or 24h VPS deploy? DM [@ErnKostevich](https://t.me/ErnKostevich), from $39 / 3 000 ₽.**
>
> Or pick from **9 turnkey Telegram bots** (AI support, autoposter, Stars/USDT paywall, wallet tracker, Mini App admin, web monitor, booking, channel analytics, Telegram shop & orders): **$79–$149 / 5 000–9 000 ₽**, delivered in 24–72h. Payment via **USDT / Telegram Stars**, no Stripe.
>
> 🌐 Portfolio: [ernest-kostevich.vercel.app](https://ernest-kostevich.vercel.app) (EN) · [kostevich-ernest.vercel.app](https://kostevich-ernest.vercel.app) (RU)

### 🇷🇺 Коротко по-русски

Бесплатный бот онлайн-записи для Telegram: услуги, свободные слоты, защита от двойной записи, напоминания и админ-панель с выгрузкой CSV, без платных API.
**Нужны свои правила записи, несколько мастеров или деплой на VPS за 24ч?** Пишите [@ErnKostevich](https://t.me/ErnKostevich), от 3 000 ₽. Готовые боты под ключ: 5 000–9 000 ₽, оплата USDT / Telegram Stars.
Портфолио: [kostevich-ernest.vercel.app](https://kostevich-ernest.vercel.app)

---

## 📄 License

[MIT](LICENSE) © 2026 Ernest Kostevich
