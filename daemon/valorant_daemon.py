#!/usr/bin/env python3
"""
valorant_daemon.py — Valorant match reminder and monitoring daemon.

Responsibilities:
  1. Daily scrape at midnight IST  → refresh match schedule in SQLite
  2. Pre-match reminder            → notify N minutes before match (with stream links)
  3. Live match monitor            → detect when a match ends
  4. Post-match notification       → send score + VOD links

Architecture: event priority queue
────────────────────────────────────
Instead of a tight polling loop the daemon maintains a min-heap of scheduled
events. The main loop sleeps until the next event is due, fires it, then
schedules any follow-up events. No busy-waiting, no repeated HTTP calls for
things we already know the schedule for.

Event types and when they fire:
  daily_scrape  — midnight IST each day
  reminder      — notify_at from the reminders table
  mark_live     — starts_at of each upcoming match (transition upcoming→live)
  check_end     — starts_at + min_match_duration; retried every CHECK_END_INTERVAL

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

import heapq
import itertools
import sqlite3
import time
import os
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

# ── Config ────────────────────────────────────────────────────────────────────

DB_PATH             = Path.home() / ".valorant-mcp" / "data.db"
VLR_BASE            = "https://www.vlr.gg"
IST                 = ZoneInfo("Asia/Kolkata")
DAILY_SCRAPE_HOUR   = 0       # midnight IST

# How long after match start to attempt the first match-end check.
# Generous lower bounds; a match cannot end before this much time has elapsed.
MIN_MATCH_DURATION_SECS: dict[str, int] = {
    "bo1":  40 * 60,   # ~40 min minimum for a single map
    "bo2":  70 * 60,   # ~70 min for two maps
    "bo3":  70 * 60,   # ~70 min (2 maps minimum to clinch)
    "bo5": 100 * 60,   # ~100 min (3 maps minimum to clinch)
    "unknown": 60 * 60,
}
# How often to retry the match-end check after the first attempt fails.
CHECK_END_INTERVAL  = 20 * 60   # 20 minutes

MATCH_END_WAIT_SECS = 3 * 60    # wait after detecting end (stats lag on vlr.gg)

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
    log.info("NOTIFY: %s", text[:120].replace("\n", " "))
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
    if fmt == "bo2":
        return (s1 + s2) == 2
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
                log.debug("Match %s on results page but score %d-%d not final for %s",
                          match_id, s1, s2, fmt)
                return False, "", ""

            winner = series_winner(fmt, s1, s2, team1, team2)
            return True, f"{s1}-{s2}", winner

    except Exception as e:
        log.error("Error checking completion for %s: %s", match_id, e)

    return False, "", ""


def scrape_streams(match_id: str) -> list[str]:
    """
    Scrape live stream links from a match page.
    Returns a list of stream URLs (Twitch / YouTube).
    """
    try:
        soup = fetch(f"/{match_id}")
        links = []
        for a in soup.select("a[href]"):
            href = a["href"]
            if "twitch.tv" in href or "youtube.com/watch" in href or "youtu.be" in href:
                if href not in links:
                    links.append(href)
        return links[:3]  # cap at 3
    except Exception as e:
        log.debug("Could not scrape streams for %s: %s", match_id, e)
        return []


def scrape_vods(match_id: str) -> list[str]:
    """
    Scrape VOD links from a completed match page.
    Returns a list of VOD URLs (YouTube).
    """
    try:
        soup = fetch(f"/{match_id}")
        vods = []
        # vlr.gg typically labels VOD links with text like "VOD" or "Watch"
        for a in soup.select("a[href]"):
            href = a["href"]
            label = a.text.strip().lower()
            if ("youtube.com/watch" in href or "youtu.be" in href) and (
                "vod" in label or "watch" in label or "replay" in label or not label
            ):
                if href not in vods:
                    vods.append(href)
        return vods[:3]
    except Exception as e:
        log.debug("Could not scrape VODs for %s: %s", match_id, e)
        return []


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
        "SELECT r.*, m.url FROM reminders r LEFT JOIN matches m ON r.match_id = m.id"
        " WHERE r.notified = 0 AND r.notify_at <= ?",
        (int(time.time() * 1000),)
    ).fetchall()


def get_upcoming_unscheduled(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Upcoming matches not yet notified for end — i.e. still need monitoring."""
    now_ms = int(time.time() * 1000)
    return conn.execute("""
        SELECT * FROM matches
        WHERE status IN ('upcoming', 'live')
          AND notified_end = 0
          AND starts_at > ?
    """, (now_ms - 12 * 3_600_000,)).fetchall()  # look back up to 12h for late-running


def get_live_unnotified(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Matches that have started and haven't been post-match notified."""
    now_ms  = int(time.time() * 1000)
    ago_ms  = now_ms - 12 * 3_600_000
    return conn.execute("""
        SELECT * FROM matches
        WHERE status IN ('live', 'upcoming')
          AND starts_at <= ?
          AND starts_at >= ?
          AND notified_end = 0
    """, (now_ms, ago_ms)).fetchall()


def get_pending_reminders(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """All unsent reminders with their notify_at time."""
    return conn.execute(
        "SELECT r.*, m.url, m.team1, m.team2, m.event, m.series, m.starts_at"
        " FROM reminders r JOIN matches m ON r.match_id = m.id"
        " WHERE r.notified = 0"
    ).fetchall()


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

def reminder_message(team1: str, team2: str, event: str, match_id: str,
                     starts_ms: int, url: str, streams: list[str]) -> str:
    starts_dt    = datetime.fromtimestamp(starts_ms / 1000, tz=timezone.utc).astimezone(IST)
    minutes_left = max(0, int((starts_ms - int(time.time() * 1000)) / 60_000))
    ist_str      = starts_dt.strftime("%d %b %Y, %I:%M %p IST")
    match_url    = url or f"{VLR_BASE}/{match_id}"

    lines = [
        "🎮 *MATCH STARTING SOON*\n",
        f"*{team1}* vs *{team2}*",
        f"🏆 {event}",
        f"📅 {ist_str}",
        f"⏰ ~{minutes_left} minute(s) to go\n",
        f"🔗 {match_url}",
    ]
    if streams:
        lines.append("📺 *Live streams:*")
        lines.extend(f"  • {s}" for s in streams)

    return "\n".join(lines)


def match_end_message(m: sqlite3.Row, score: str, winner: str, vods: list[str]) -> str:
    fmt = parse_format(m["series"])
    if fmt == "bo2" and winner == "Draw":
        result_line = f"🤝 *Draw* — {m['team1']} {score} {m['team2']}"
    else:
        loser = m["team2"] if winner == m["team1"] else m["team1"]
        result_line = f"🏆 *{winner}* defeats *{loser}* {score}"

    lines = [
        "✅ *MATCH OVER*\n",
        result_line,
        f"🏟 {m['event']} — {m['series']}\n",
        f"🔗 {m['url']}",
    ]
    if vods:
        lines.append("🎬 *VODs:*")
        lines.extend(f"  • {v}" for v in vods)
    lines.append(f"\n_(Full analysis: `get_match_analysis` with ID `{m['id']}`)_")

    return "\n".join(lines)


# ── Scheduler Helpers ─────────────────────────────────────────────────────────

def next_midnight_ist() -> float:
    """Returns the Unix timestamp (seconds) of the next midnight IST."""
    now_ist  = datetime.now(tz=IST)
    midnight = now_ist.replace(hour=DAILY_SCRAPE_HOUR, minute=0, second=0, microsecond=0)
    if now_ist >= midnight:
        midnight += timedelta(days=1)
    return midnight.timestamp()


# ── Event Queue ───────────────────────────────────────────────────────────────
#
# Events are (fire_at_secs, seq, event_type, data).
# seq is a monotone counter so equal fire_at values never compare data dicts.

_seq = itertools.count()

EventQueue = list  # type alias for clarity

def push(q: EventQueue, fire_at: float, event_type: str, data: dict = None) -> None:
    heapq.heappush(q, (fire_at, next(_seq), event_type, data or {}))


def schedule_match_events(q: EventQueue, conn: sqlite3.Connection) -> None:
    """
    For every upcoming/live match in DB, ensure we have:
      • mark_live event at starts_at (skip if already live)
      • check_end event at starts_at + min_duration (skip if already past)
    Also re-schedule any pending reminder notifications.
    """
    now = time.time()

    # Reminder events
    for r in get_pending_reminders(conn):
        fire_at = r["notify_at"] / 1000.0
        if fire_at > now:
            push(q, fire_at, "reminder", {
                "rid": r["id"], "match_id": r["match_id"],
                "team1": r["team1"], "team2": r["team2"],
                "event": r["event"], "series": r["series"],
                "starts_at": r["starts_at"], "url": r["url"],
            })

    # Match lifecycle events
    for m in get_upcoming_unscheduled(conn):
        mid        = m["id"]
        starts_at  = m["starts_at"] / 1000.0
        fmt        = parse_format(m["series"])
        min_dur    = MIN_MATCH_DURATION_SECS.get(fmt, MIN_MATCH_DURATION_SECS["unknown"])
        check_at   = starts_at + min_dur

        if m["status"] == "upcoming" and starts_at > now:
            push(q, starts_at, "mark_live", {"mid": mid})

        if check_at > now:
            push(q, check_at, "check_end", {
                "mid": mid, "series": m["series"],
                "team1": m["team1"], "team2": m["team2"],
                "event": m["event"], "url": m["url"],
            })
        else:
            # Already past the minimum — check now
            push(q, now, "check_end", {
                "mid": mid, "series": m["series"],
                "team1": m["team1"], "team2": m["team2"],
                "event": m["event"], "url": m["url"],
            })


# ── Event Handlers ────────────────────────────────────────────────────────────

def handle_daily_scrape(q: EventQueue) -> None:
    log.info("Running daily scrape")
    try:
        with open_db() as conn:
            matches = scrape_schedule()
            added   = upsert_matches(conn, matches)
            log.info("Daily scrape: %d new matches added", added)
            schedule_match_events(q, conn)
    except Exception as e:
        log.error("Daily scrape error: %s", e)
    # Schedule next midnight scrape
    push(q, next_midnight_ist(), "daily_scrape", {})


def handle_reminder(q: EventQueue, data: dict) -> None:
    rid      = data["rid"]
    match_id = data["match_id"]
    log.info("Firing reminder for %s vs %s", data["team1"], data["team2"])
    try:
        streams = scrape_streams(match_id)
        msg     = reminder_message(
            team1=data["team1"], team2=data["team2"],
            event=data["event"], match_id=match_id,
            starts_ms=data["starts_at"], url=data.get("url", ""),
            streams=streams,
        )
        notify(msg)
        with open_db() as conn:
            mark_reminder_notified(conn, rid)
    except Exception as e:
        log.error("Reminder handler error: %s", e)


def handle_mark_live(data: dict) -> None:
    mid = data["mid"]
    log.info("Match %s start time reached — marking live", mid)
    try:
        with open_db() as conn:
            mark_match_live(conn, mid)
    except Exception as e:
        log.error("mark_live error for %s: %s", mid, e)


def handle_check_end(q: EventQueue, data: dict) -> None:
    mid    = data["mid"]
    series = data["series"]
    log.info("Checking if match %s has ended (%s vs %s)", mid, data["team1"], data["team2"])
    try:
        with open_db() as conn:
            # Check if already marked completed by a previous event
            row = conn.execute(
                "SELECT notified_end FROM matches WHERE id = ?", (mid,)
            ).fetchone()
            if row and row["notified_end"]:
                return  # already done

        completed, score, winner = check_if_completed(mid, series)
        if not completed:
            log.info("Match %s not yet finished — retry in %d min", mid, CHECK_END_INTERVAL // 60)
            push(q, time.time() + CHECK_END_INTERVAL, "check_end", data)
            return

        log.info("Match %s ended: %s (%s)", mid, score, winner)
        time.sleep(MATCH_END_WAIT_SECS)  # let vlr.gg stats settle

        vods = scrape_vods(mid)

        with open_db() as conn:
            m = conn.execute("SELECT * FROM matches WHERE id = ?", (mid,)).fetchone()
            if m is None:
                return
            mark_match_completed(conn, mid, score, winner)
            notify(match_end_message(m, score, winner, vods))

    except Exception as e:
        log.error("check_end error for %s: %s", mid, e)
        # Retry later so a transient network error doesn't drop monitoring
        push(q, time.time() + CHECK_END_INTERVAL, "check_end", data)


# ── Main Loop ─────────────────────────────────────────────────────────────────

def main() -> None:
    log.info("Valorant daemon starting")
    log.info("Telegram : %s", "configured" if TELEGRAM_BOT_TOKEN else "NOT configured")
    log.info("Discord  : %s", "configured" if DISCORD_WEBHOOK    else "NOT configured")

    q: EventQueue = []

    # ── Startup ──────────────────────────────────────────────────────────────
    try:
        with open_db() as conn:
            matches = scrape_schedule()
            added   = upsert_matches(conn, matches)
            log.info("Startup scrape: %d new matches added", added)
            schedule_match_events(q, conn)
    except Exception as e:
        log.error("Startup scrape failed: %s", e)

    # Schedule first daily scrape at next midnight IST
    push(q, next_midnight_ist(), "daily_scrape", {})

    log.info("Event queue ready — %d events scheduled", len(q))

    # ── Event loop ───────────────────────────────────────────────────────────
    while True:
        now = time.time()

        if not q:
            # Nothing pending — sleep and check again (e.g. new reminders added via MCP)
            time.sleep(60)
            with open_db() as conn:
                schedule_match_events(q, conn)
            continue

        next_fire, _, event_type, data = q[0]
        wait = next_fire - now

        if wait > 0:
            # Sleep until next event, but wake every 60 s to catch newly inserted reminders
            time.sleep(min(wait, 60))
            # If we woke early (60s cap), re-check for new DB entries
            if wait > 60:
                with open_db() as conn:
                    schedule_match_events(q, conn)
            continue

        # Fire the event
        heapq.heappop(q)

        if event_type == "daily_scrape":
            handle_daily_scrape(q)

        elif event_type == "reminder":
            handle_reminder(q, data)

        elif event_type == "mark_live":
            handle_mark_live(data)

        elif event_type == "check_end":
            handle_check_end(q, data)

        else:
            log.warning("Unknown event type: %s", event_type)


if __name__ == "__main__":
    main()
