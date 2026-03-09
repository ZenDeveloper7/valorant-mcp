import Database from "better-sqlite3";
import { join } from "path";
import { homedir } from "os";
import { mkdirSync } from "fs";

const DIR              = join(homedir(), ".valorant-mcp");
const CACHE_TTL_MS     = 60 * 60 * 1000; // 1 hour in milliseconds

mkdirSync(DIR, { recursive: true });

const db = new Database(join(DIR, "data.db"));

db.exec(`
  CREATE TABLE IF NOT EXISTS reminders (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    match_id    TEXT NOT NULL,
    team1       TEXT NOT NULL,
    team2       TEXT NOT NULL,
    event       TEXT NOT NULL,
    starts_at   INTEGER NOT NULL,
    notify_at   INTEGER NOT NULL,
    notified    INTEGER DEFAULT 0,
    created_at  INTEGER DEFAULT (unixepoch() * 1000)
  );

  CREATE TABLE IF NOT EXISTS match_cache (
    match_id    TEXT PRIMARY KEY,
    formatted   TEXT NOT NULL,
    cached_at   INTEGER DEFAULT (unixepoch() * 1000)
  );

  CREATE TABLE IF NOT EXISTS analysis_cache (
    match_id    TEXT PRIMARY KEY,
    analysis    TEXT NOT NULL,
    cached_at   INTEGER DEFAULT (unixepoch() * 1000)
  );
`);

// ── Typed row interfaces ──────────────────────────────────────────────────────

interface ReminderRow {
  id: number;
  match_id: string;
  team1: string;
  team2: string;
  event: string;
  starts_at: number;   // milliseconds since epoch
  notify_at: number;   // milliseconds since epoch
  notified: number;
  created_at: number;
}

interface CacheRow {
  formatted: string;
  cached_at: number;
}

interface AnalysisRow {
  analysis: string;
}

// ── Reminder DB ───────────────────────────────────────────────────────────────

export const reminderDb = {
  add(matchId: string, team1: string, team2: string, event: string, startsAt: Date, minutesBefore: number): void {
    const notifyAt = startsAt.getTime() - minutesBefore * 60_000;
    db.prepare(`
      INSERT OR REPLACE INTO reminders (match_id, team1, team2, event, starts_at, notify_at)
      VALUES (?, ?, ?, ?, ?, ?)
    `).run(matchId, team1, team2, event, startsAt.getTime(), notifyAt);
  },

  listPending(): ReminderRow[] {
    return db.prepare(`
      SELECT * FROM reminders WHERE notified = 0 AND notify_at > ? ORDER BY notify_at ASC
    `).all(Date.now()) as ReminderRow[];
  },

  listAll(): ReminderRow[] {
    return db.prepare(`
      SELECT * FROM reminders ORDER BY starts_at DESC LIMIT 50
    `).all() as ReminderRow[];
  },

  getDue(): ReminderRow[] {
    return db.prepare(`
      SELECT * FROM reminders WHERE notified = 0 AND notify_at <= ? ORDER BY notify_at ASC
    `).all(Date.now()) as ReminderRow[];
  },

  markNotified(id: number): void {
    db.prepare(`UPDATE reminders SET notified = 1 WHERE id = ?`).run(id);
  },
};

// ── Match + Analysis Cache ────────────────────────────────────────────────────

export const cacheDb = {
  setMatch(matchId: string, formatted: string): void {
    db.prepare(`INSERT OR REPLACE INTO match_cache (match_id, formatted) VALUES (?, ?)`).run(matchId, formatted);
  },

  getMatch(matchId: string): string | null {
    const row = db.prepare(`
      SELECT formatted FROM match_cache WHERE match_id = ? AND cached_at > ?
    `).get(matchId, Date.now() - CACHE_TTL_MS) as CacheRow | undefined;
    return row?.formatted ?? null;
  },

  setAnalysis(matchId: string, analysis: string): void {
    db.prepare(`INSERT OR REPLACE INTO analysis_cache (match_id, analysis) VALUES (?, ?)`).run(matchId, analysis);
  },

  getAnalysis(matchId: string): string | null {
    const row = db.prepare(`SELECT analysis FROM analysis_cache WHERE match_id = ?`).get(matchId) as AnalysisRow | undefined;
    return row?.analysis ?? null;
  },
};

export { ReminderRow };
