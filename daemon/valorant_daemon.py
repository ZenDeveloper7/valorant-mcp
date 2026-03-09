#!/usr/bin/env python3
"""
valorant_daemon.py — Valorant match reminder and monitoring daemon.

Responsibilities:
  1. Daily scrape at midnight IST  → refresh match schedule in SQLite
  2. Pre-match reminder            → notify N minutes before match
  3. Live match monitor            → detect when a match ends
  4. Post-match notification       → send score + analysis trigger

Match-end detection strategy
─────────────────────────────
We ONLY trust the vlr.gg /matches/results page as the completion signal.
We never infer match end from round scores because:
  • Tech pauses keep a match "live" without score changes
  • Overtimes extend maps beyond the standard 13 rounds
  • BO2 always plays both maps regardless of map 1 result
  • vlr.gg scrape lag can show partial scores mid-series

Series completion rules (validated after results page confirms completion):
  BO1 → 1 map played
  BO2 → 2 maps played (1-1 draw is a valid final result)
  BO3 → either team reaches 2 map wins
  BO5 → either team reaches 3 map wins

Environment variables:
  TELEGRAM_BOT_TOKEN    Telegram bot token
  TELEGRAM_CHAT_ID      Telegram chat ID
  DISCORD_WEBHOOK_URL   Discord webhook URL (optional)

Usage:
  python3 valorant_daemon.py
"""

import sqlite3
import time
import os
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

# ── Config ────────────────────────────────────────────────────────────────────

DB_PATH             = Path.home() / ".valorant-mcp" / "data.db"
VLR_BASE            = "https://www.vlr.gg"
IST                 = ZoneInfo("Asia/Kolkata")

POLL_REMINDERS_SECS = 60      # check due reminders every 1 min
POLL_LIVE_SECS      = 5 * 60  # check live match status every 5 min
POLL_UPCOMING_SECS  = 2 * 60  # check upcoming→live transitions every 2 min
MATCH_END_WAIT_SECS = 3 * 60  # wait after detecting end (stats lag on vlr.gg)
DAILY_SCRAPE_HOUR   = 0       # midnight IST

TELEGRAM_BOT_TOKEN  = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID    = os.getenv("TELEGRAM_CHAT_ID", "")
DISCORD_WEBHOOK     = os.getenv("DISCORD_WEBHOOK_URL", "")

SERIES_WINS_NEEDED  = {"bo1": 1, "bo3": 2, "bo5": 3}  # bo2 handled separately

HTTP_HEADERS        = {"User-Agent": "Mozilla/5.0 (compatible; valorant-mcp/1.0)"}

# ── Logging ───────────────────────────────────────────────────────────────────

DB_PATH.parent.mkdir(parents=True, exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(DB_PATH.parent / "daemon.log"),
    ],
)
log = logging.getLogger(__name__)

# ── Notifications ─────────────────────────────────────────────────────────────

def send_telegram(text: str) -> None:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        log.warning("Telegram not configured — set TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID")
        return
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
            json={"chat_id": TELEGRAM_CHAT_ID, "text": text, "parse_mode": "Markdown"},
            timeout=10,
        )
        r.raise_for_status()
    except Exception as e:
        log.error("Telegram error: %s", e)


def send_discord(text: str) -> None:
    if not DISCORD_WEBHOOK:
        return
    try:
        requests.post(DISCORD_WEBHOOK, json={"content": text}, timeout=10).raise_for_status()
    except Exception as e:
        log.error("Discord error: %s", e)


def notify(text: str) -> None:
    send_telegram(text)
    send_discord(text)


# ── Series Logic ──────────────────────────────────────────────────────────────

def parse_format(series: str) -> str:
    """Normalise series string to 'bo1'/'bo2'/'bo3'/'bo5'/'unknown'."""
    s = series.lower().replace(" ", "")
    for fmt in ("bo5", "bo3", "bo2", "bo1"):
        if fmt in s:
            return fmt
    return "unknown"


def is_series_complete(fmt: str, s1: int, s2: int) -> bool:
    """
    Return True only when the series is definitively over.

    BO2: always plays 2 maps (even 1-1 is final).
    BO1/BO3/BO5: one team reaches the required win count.
    """
    maps_played = s1 + s2
    if fmt == "bo2":
        return maps_played == 2
    needed = SERIES_WINS_NEEDED.get(fmt)
    if needed is None:
        return False  # unknown format — don't guess
    return s1 >= needed or s2 >= needed


def series_winner(fmt: str, s1: int, s2: int, team1: str, team2: str) -> str:
    if fmt == "bo2" and s1 == s2:
        return "Draw"
    return team1 if s1 > s2 else team2


# ── vlr.gg Scraping ───────────────────────────────────────────────────────────

def fetch(path: str) -> BeautifulSoup:
    r = requests.get(VLR_BASE + path, headers=HTTP_HEADERS, timeout=15)
    r.raise_for_status()
    return BeautifulSoup(r.text, "html.parser")


def scrape_schedule() -> list[dict]:
    """
    Scrape upcoming, live, and recent completed matches.
    Returns a list of dicts ready for INSERT OR IGNORE into the matches table.
    """
    log.info("Scraping full schedule from vlr.gg ...")
    matches = []
    seen    = set()

    # Upcoming + live
    soup = fetch("/matches")
    for el in soup.select(".match-item"):
        try:
            href  = el.get("href", "")
            mid   = href.split("/")[1] if "/" in href else ""
            if not mid or mid in seen:
                continue
            seen.add(mid)

            epoch = el.select_one("[data-utc-ts]")
            if not epoch:
                continue

            teams  = el.select(".match-item-vs-team-name")
            team1  = teams[0].text.strip() if len(teams) > 0 else "TBD"
            team2  = teams[1].text.strip() if len(teams) > 1 else "TBD"
            event  = (el.select_one(".match-item-event") or el).text.strip().split("\n")[0].strip()
            series = (el.select_one(".match-item-event-series") or el).text.strip()
            status = "live" if "mod-live" in el.get("class", []) else "upcoming"

            matches.append({
                "id": mid, "url": VLR_BASE + href,
                "team1": team1, "team2": team2,
                "event": event, "series": series,
                "starts_at": int(epoch["data-utc-ts"]) * 1000,
                "status": status, "winner": None, "score": None,
            })
        except Exception:
            pass

    # Recent results
    soup = fetch("/matches/results")
    for el in soup.select(".match-item"):
        try:
            href  = el.get("href", "")
            mid   = href.split("/")[1] if "/" in href else ""
            if not mid or mid in seen:
                continue
            seen.add(mid)

            teams  = el.select(".match-item-vs-team-name")
            scores = el.select(".match-item-vs-team-score")
            team1  = teams[0].text.strip()  if len(teams)  > 0 else "TBD"
            team2  = teams[1].text.strip()  if len(teams)  > 1 else "TBD"
            s1     = int(scores[0].text.strip() or 0) if len(scores) > 0 else 0
            s2     = int(scores[1].text.strip() or 0) if len(scores) > 1 else 0
            event  = (el.select_one(".match-item-event") or el).text.strip().split("\n")[0].strip()
            series = (el.select_one(".match-item-event-series") or el).text.strip()
            epoch  = el.select_one("[data-utc-ts]")
            fmt    = parse_format(series)
            winner = series_winner(fmt, s1, s2, team1, team2) if is_series_complete(fmt, s1, s2) else None

            matches.append({
                "id": mid, "url": VLR_BASE + href,
                "team1": team1, "team2": team2,
                "event": event, "series": series,
                "starts_at": int(epoch["data-utc-ts"]) * 1000 if epoch else int(time.time() * 1000),
                "status": "completed", "winner": winner, "score": f"{s1}-{s2}",
            })
        except Exception:
            pass

    log.info("Scraped %d matches (%d upcoming/live, %d completed)",
             len(matches),
             sum(1 for m in matches if m["status"] != "completed"),
             sum(1 for m in matches if m["status"] == "completed"))
    return matches


def check_if_completed(match_id: str, series: str) -> tuple[bool, str, str]:
    """
    Check whether a match has finished by looking for it on the results page.

    Returns (is_completed, score, winner).
    score and winner are empty strings if not completed.
    """
    try:
        soup = fetch("/matches/results")
        for el in soup.select(".match-item"):
            href = el.get("href", "")
            if not href.startswith(f"/{match_id}/"):
                continue

            teams  = el.select(".match-item-vs-team-name")
            scores = el.select(".match-item-vs-team-score")
            team1  = teams[0].text.strip()  if len(teams)  > 0 else ""
            team2  = teams[1].text.strip()  if len(teams)  > 1 else ""
            s1     = int(scores[0].text.strip() or 0) if len(scores) > 0 else 0
            s2     = int(scores[1].text.strip() or 0) if len(scores) > 1 else 0
            fmt    = parse_format(series)

            if not is_series_complete(fmt, s1, s2):
                # On results page but score looks incomplete — wait longer
                log.debug("Match %s on results page but score %d-%d not complete for %s",
                          match_id, s1, s2, fmt)
                return False, "", ""

            winner = series_winner(fmt, s1, s2, team1, team2)
            return True, f"{s1}-{s2}", winner

    except Exception as e:
        log.error("Error checking completion for %s: %s", match_id, e)

    return False, "", ""


# ── DB ────────────────────────────────────────────────────────────────────────

def open_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def upsert_matches(conn: sqlite3.Connection, matches: list[dict]) -> int:
    stmt = """
        INSERT OR IGNORE INTO matches (id, url, team1, team2, event, series, starts_at, status, winner, score)
        VALUES (:id, :url, :team1, :team2, :event, :series, :starts_at, :status, :winner, :score)
    """
    cur  = conn.executemany(stmt, matches)
    conn.commit()
    return cur.rowcount


def get_due_reminders(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM reminders WHERE notified = 0 AND notify_at <= ?",
        (int(time.time() * 1000),)
    ).fetchall()


def get_live_unnotified(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Matches that are live (or started recently) and haven't been post-match notified."""
    now_ms  = int(time.time() * 1000)
    ago_ms  = now_ms - 6 * 3_600_000  # only look back 6 hours
    return conn.execute("""
        SELECT * FROM matches
        WHERE status IN ('live', 'upcoming')
          AND starts_at <= ?
          AND starts_at >= ?
          AND notified_end = 0
    """, (now_ms, ago_ms)).fetchall()


def mark_reminder_notified(conn: sqlite3.Connection, rid: int) -> None:
    conn.execute("UPDATE reminders SET notified = 1 WHERE id = ?", (rid,))
    conn.commit()


def mark_match_live(conn: sqlite3.Connection, mid: str) -> None:
    conn.execute("UPDATE matches SET status = 'live' WHERE id = ? AND status = 'upcoming'", (mid,))
    conn.commit()


def mark_match_completed(conn: sqlite3.Connection, mid: str, score: str, winner: str) -> None:
    conn.execute(
        "UPDATE matches SET status = 'completed', score = ?, winner = ?, notified_end = 1 WHERE id = ?",
        (score, winner, mid)
    )
    conn.commit()


# ── Message Builders ──────────────────────────────────────────────────────────

def reminder_message(r: sqlite3.Row) -> str:
    starts_ms    = r["starts_at"]
    starts_dt    = datetime.fromtimestamp(starts_ms / 1000, tz=timezone.utc).astimezone(IST)
    minutes_left = max(0, int((starts_ms - int(time.time() * 1000)) / 60_000))
    ist_str      = starts_dt.strftime("%d %b %Y, %I:%M %p IST")

    return (
        f"🎮 *MATCH STARTING SOON*\n\n"
        f"*{r['team1']}* vs *{r['team2']}*\n"
        f"🏆 {r['event']}\n"
        f"📅 {ist_str}\n"
        f"⏰ ~{minutes_left} minute(s) to go\n\n"
        f"🔗 {r['url'] if 'url' in r.keys() else f'https://vlr.gg/{r[\"match_id\"]}'}"
    )


def match_end_message(m: sqlite3.Row, score: str, winner: str) -> str:
    fmt = parse_format(m["series"])
    if fmt == "bo2" and winner == "Draw":
        result_line = f"🤝 *Draw* — {m['team1']} {score} {m['team2']}"
    else:
        loser = m["team2"] if winner == m["team1"] else m["team1"]
        result_line = f"🏆 *{winner}* defeats *{loser}* {score}"

    return (
        f"✅ *MATCH OVER*\n\n"
        f"{result_line}\n"
        f"🏟 {m['event']} — {m['series']}\n\n"
        f"🔗 {m['url']}\n\n"
        f"_(Full analysis available via `get_match_analysis` with ID `{m['id']}`)_"
    )


# ── Scheduler Helpers ─────────────────────────────────────────────────────────

def next_midnight_ist() -> float:
    """Returns seconds until next midnight IST."""
    now_ist    = datetime.now(tz=IST)
    midnight   = now_ist.replace(hour=DAILY_SCRAPE_HOUR, minute=0, second=0, microsecond=0)
    from datetime import timedelta
    if now_ist >= midnight:
        midnight += timedelta(days=1)
    return (midnight - now_ist).total_seconds()


# ── Main Loop ─────────────────────────────────────────────────────────────────

def main() -> None:
    log.info("Valorant daemon starting")
    log.info("Telegram : %s", "configured" if TELEGRAM_BOT_TOKEN else "NOT configured")
    log.info("Discord  : %s", "configured" if DISCORD_WEBHOOK    else "NOT configured")

    last_reminder_check  = 0.0
    last_live_check      = 0.0
    last_upcoming_check  = 0.0
    last_daily_scrape    = 0.0

    # Run initial scrape on startup
    try:
        with open_db() as conn:
            matches = scrape_schedule()
            added   = upsert_matches(conn, matches)
            log.info("Startup scrape: %d new matches added", added)
    except Exception as e:
        log.error("Startup scrape failed: %s", e)

    while True:
        now = time.time()

        # ── 1. Daily scrape at midnight IST ──────────────────────────────────
        secs_until_midnight = next_midnight_ist()
        if last_daily_scrape == 0 or (now - last_daily_scrape) >= 86_400:
            # Already ran on startup; schedule next for midnight
            if last_daily_scrape > 0:
                log.info("Running daily scrape")
                try:
                    with open_db() as conn:
                        matches = scrape_schedule()
                        added   = upsert_matches(conn, matches)
                        log.info("Daily scrape: %d new matches added", added)
                except Exception as e:
                    log.error("Daily scrape error: %s", e)
            last_daily_scrape = now

        # ── 2. Pre-match reminders ────────────────────────────────────────────
        if now - last_reminder_check >= POLL_REMINDERS_SECS:
            last_reminder_check = now
            try:
                with open_db() as conn:
                    due = get_due_reminders(conn)
                    for r in due:
                        notify(reminder_message(r))
                        mark_reminder_notified(conn, r["id"])
                        log.info("Reminder fired: %s vs %s", r["team1"], r["team2"])
            except Exception as e:
                log.error("Reminder check error: %s", e)

        # ── 3. Live match monitor — detect match end ──────────────────────────
        if now - last_live_check >= POLL_LIVE_SECS:
            last_live_check = now
            try:
                with open_db() as conn:
                    active = get_live_unnotified(conn)
                    for m in active:
                        if m["status"] != "live":
                            continue  # only poll live matches for end
                        completed, score, winner = check_if_completed(m["id"], m["series"])
                        if not completed:
                            continue

                        log.info("Match ended: %s vs %s — %s (%s)",
                                 m["team1"], m["team2"], score, winner)

                        # Brief wait for vlr.gg stats to settle
                        time.sleep(MATCH_END_WAIT_SECS)

                        mark_match_completed(conn, m["id"], score, winner)
                        notify(match_end_message(m, score, winner))

            except Exception as e:
                log.error("Live monitor error: %s", e)

        # ── 4. Upcoming → live transition check ───────────────────────────────
        if now - last_upcoming_check >= POLL_UPCOMING_SECS:
            last_upcoming_check = now
            try:
                soup = fetch("/matches")
                live_ids = {
                    el.get("href", "").split("/")[1]
                    for el in soup.select(".match-item.mod-live")
                    if "/" in el.get("href", "")
                }
                if live_ids:
                    with open_db() as conn:
                        for mid in live_ids:
                            mark_match_live(conn, mid)
            except Exception as e:
                log.error("Upcoming→live check error: %s", e)

        time.sleep(10)  # tight loop, logic above is time-gated


if __name__ == "__main__":
    main()
