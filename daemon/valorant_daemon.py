#!/usr/bin/env python3
"""
valorant_daemon.py — Pi background daemon for Valorant match reminders.

Runs 24/7. Polls the SQLite DB every minute and dispatches notifications
when a match reminder is due.

Environment variables:
    TELEGRAM_BOT_TOKEN   — Telegram bot token
    TELEGRAM_CHAT_ID     — Telegram chat ID to send to
    DISCORD_WEBHOOK_URL  — Discord webhook URL (optional)

Usage:
    python3 valorant_daemon.py

Auto-start on Pi boot:
    sudo cp valorant-daemon.service /etc/systemd/system/
    sudo systemctl enable --now valorant-daemon
"""

import sqlite3
import time
import os
import logging
from datetime import datetime, timezone
from pathlib import Path

import requests

# ── Config ────────────────────────────────────────────────────────────────────

DB_PATH            = Path.home() / ".valorant-mcp" / "data.db"
POLL_INTERVAL_SECS = 60

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID   = os.getenv("TELEGRAM_CHAT_ID", "")
DISCORD_WEBHOOK    = os.getenv("DISCORD_WEBHOOK_URL", "")

# ── Logging ───────────────────────────────────────────────────────────────────

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [DAEMON] %(levelname)s %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(Path.home() / ".valorant-mcp" / "daemon.log"),
    ],
)
log = logging.getLogger(__name__)

# ── Notifications ─────────────────────────────────────────────────────────────

def send_telegram(text: str) -> None:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        log.warning("Telegram not configured — set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID")
        return
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
            json={"chat_id": TELEGRAM_CHAT_ID, "text": text, "parse_mode": "Markdown"},
            timeout=10,
        )
        r.raise_for_status()
        log.info("Telegram notification sent")
    except Exception as e:
        log.error("Telegram error: %s", e)


def send_discord(text: str) -> None:
    if not DISCORD_WEBHOOK:
        return
    try:
        r = requests.post(DISCORD_WEBHOOK, json={"content": text}, timeout=10)
        r.raise_for_status()
        log.info("Discord notification sent")
    except Exception as e:
        log.error("Discord error: %s", e)


def notify(text: str) -> None:
    send_telegram(text)
    send_discord(text)


# ── DB ────────────────────────────────────────────────────────────────────────

def open_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row  # access columns by name
    return conn


def get_due_reminders(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    now_ms = int(time.time() * 1000)
    return conn.execute(
        "SELECT * FROM reminders WHERE notified = 0 AND notify_at <= ?",
        (now_ms,),
    ).fetchall()


def mark_notified(conn: sqlite3.Connection, reminder_id: int) -> None:
    conn.execute("UPDATE reminders SET notified = 1 WHERE id = ?", (reminder_id,))
    conn.commit()


# ── Message Builder ───────────────────────────────────────────────────────────

def build_message(r: sqlite3.Row) -> str:
    starts_at = datetime.fromtimestamp(r["starts_at"] / 1000, tz=timezone.utc)
    ist_time  = starts_at.astimezone(
        __import__("zoneinfo", fromlist=["ZoneInfo"]).ZoneInfo("Asia/Kolkata")
    ).strftime("%d %b %Y, %I:%M %p IST")
    minutes_left = max(0, int((r["starts_at"] - int(time.time() * 1000)) / 60_000))

    return (
        f"🎮 *VALORANT MATCH STARTING SOON*\n\n"
        f"*{r['team1']}* vs *{r['team2']}*\n"
        f"🏆 {r['event']}\n"
        f"📅 {ist_time}\n"
        f"⏰ Starts in ~{minutes_left} minute(s)\n\n"
        f"🔗 https://vlr.gg/{r['match_id']}"
    )


# ── Main Loop ─────────────────────────────────────────────────────────────────

def main() -> None:
    log.info("Valorant daemon starting — DB: %s", DB_PATH)
    log.info("Telegram: %s", "configured" if TELEGRAM_BOT_TOKEN else "not configured")
    log.info("Discord:  %s", "configured" if DISCORD_WEBHOOK    else "not configured")

    DB_PATH.parent.mkdir(parents=True, exist_ok=True)

    while True:
        try:
            with open_db() as conn:
                due = get_due_reminders(conn)
                for r in due:
                    log.info("Firing reminder: %s vs %s", r["team1"], r["team2"])
                    notify(build_message(r))
                    mark_notified(conn, r["id"])
                if due:
                    log.info("Processed %d reminder(s)", len(due))
        except Exception as e:
            log.error("Daemon error: %s", e)

        time.sleep(POLL_INTERVAL_SECS)


if __name__ == "__main__":
    main()
