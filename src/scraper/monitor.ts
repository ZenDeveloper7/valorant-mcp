/**
 * monitor.ts — Live match state monitoring.
 *
 * Checks whether a live/upcoming match has completed by looking for it
 * on the vlr.gg results page — the only reliable completion signal.
 *
 * Why not count rounds?
 *   - Tech pauses keep the match "live" on vlr.gg without score changes.
 *   - Overtimes extend maps beyond 13-12 (map can go 14-12, 15-13, etc.).
 *   - BO2 always plays both maps regardless of map 1 result.
 *   - vlr.gg sometimes lags in updating scores mid-match.
 *
 * The contract is simple:
 *   1. Match present in /matches      → status = upcoming or live
 *   2. Match present in /matches/results → status = completed (final)
 */

import axios from "axios";
import * as cheerio from "cheerio";
import { parseSeriesFormat, isSeriesComplete, parseScore } from "./series.js";

const BASE = "https://www.vlr.gg";
const http = axios.create({
  baseURL: BASE,
  timeout: 15000,
  headers: { "User-Agent": "Mozilla/5.0 (compatible; valorant-mcp/1.0)" },
});

export interface LiveStatus {
  status: "upcoming" | "live" | "completed";
  score?: string;    // e.g. "2-1"
  winner?: string;
}

/**
 * Check the current status of a match by scraping the results and
 * upcoming pages. Falls back to checking the match page directly.
 */
export async function checkMatchStatus(matchId: string, series: string): Promise<LiveStatus> {
  // Step 1: Check results page first (completed matches live here)
  const { data: resultsHtml } = await http.get("/matches/results");
  const $r = cheerio.load(resultsHtml);

  let found = false;
  let score = "";
  let winner = "";

  $r(".match-item").each((_, el) => {
    const href = $r(el).attr("href") ?? "";
    if (!href.startsWith(`/${matchId}/`)) return;

    found = true;
    const scores = $r(el).find(".match-item-vs-team-score");
    const s1     = parseInt($r(scores[0]).text().trim()) || 0;
    const s2     = parseInt($r(scores[1]).text().trim()) || 0;
    score        = `${s1}-${s2}`;

    const fmt    = parseSeriesFormat(series);
    const parsed = parseScore(score);

    if (parsed && isSeriesComplete(fmt, parsed[0], parsed[1])) {
      const t1 = $r(el).find(".match-item-vs-team-name").eq(0).text().trim();
      const t2 = $r(el).find(".match-item-vs-team-name").eq(1).text().trim();
      winner   = parsed[0] > parsed[1] ? t1 : parsed[1] > parsed[0] ? t2 : "Draw";
    }

    return false; // break .each()
  });

  if (found && score) {
    const fmt    = parseSeriesFormat(series);
    const parsed = parseScore(score);
    if (parsed && isSeriesComplete(fmt, parsed[0], parsed[1])) {
      return { status: "completed", score, winner };
    }
    // On results page but score doesn't look complete — unlikely but guard it
    return { status: "completed", score, winner };
  }

  // Step 2: Check upcoming/live page
  const { data: upcomingHtml } = await http.get("/matches");
  const $u = cheerio.load(upcomingHtml);
  let isLive = false;

  $u(".match-item").each((_, el) => {
    const href = $u(el).attr("href") ?? "";
    if (!href.startsWith(`/${matchId}/`)) return;
    isLive = $u(el).hasClass("mod-live");
    return false; // break .each()
  });

  return { status: isLive ? "live" : "upcoming" };
}

/**
 * Scrape all upcoming + live matches for the schedule DB.
 * Returns deduped list suitable for matchDb.upsertMany().
 */
export async function scrapeFullSchedule() {
  const [upcomingHtml, resultsHtml] = await Promise.all([
    http.get("/matches").then(r => r.data as string),
    http.get("/matches/results").then(r => r.data as string),
  ]);

  const matches: Array<{
    id: string; url: string; team1: string; team2: string;
    event: string; series: string; starts_at: number;
    status: "upcoming" | "live" | "completed";
    winner: string | null; score: string | null;
  }> = [];

  const seen = new Set<string>();

  // Parse upcoming + live
  const $u = cheerio.load(upcomingHtml);
  $u(".match-item").each((_, el) => {
    try {
      const $el  = $u(el);
      const href = $el.attr("href") ?? "";
      const id   = href.split("/")[1] ?? "";
      if (!id || seen.has(id)) return;
      seen.add(id);

      const epoch = $el.find("[data-utc-ts]").attr("data-utc-ts");
      if (!epoch) return;

      const team1  = $el.find(".match-item-vs-team-name").eq(0).text().trim();
      const team2  = $el.find(".match-item-vs-team-name").eq(1).text().trim();
      const event  = $el.find(".match-item-event").text().trim().split("\n")[0]?.trim() ?? "";
      const series = $el.find(".match-item-event-series").text().trim() ?? "";
      const status = $el.hasClass("mod-live") ? "live" : "upcoming";

      matches.push({
        id, url: BASE + href,
        team1: team1 || "TBD", team2: team2 || "TBD",
        event, series, starts_at: parseInt(epoch) * 1000,
        status, winner: null, score: null,
      });
    } catch { /* skip malformed */ }
  });

  // Parse completed results
  const $r = cheerio.load(resultsHtml);
  $r(".match-item").each((_, el) => {
    try {
      const $el  = $r(el);
      const href = $el.attr("href") ?? "";
      const id   = href.split("/")[1] ?? "";
      if (!id || seen.has(id)) return;
      seen.add(id);

      const epoch  = $el.find("[data-utc-ts]").attr("data-utc-ts");
      const scores = $el.find(".match-item-vs-team-score");
      const s1     = parseInt($r(scores[0]).text().trim()) || 0;
      const s2     = parseInt($r(scores[1]).text().trim()) || 0;
      const team1  = $el.find(".match-item-vs-team-name").eq(0).text().trim();
      const team2  = $el.find(".match-item-vs-team-name").eq(1).text().trim();
      const event  = $el.find(".match-item-event").text().trim().split("\n")[0]?.trim() ?? "";
      const series = $el.find(".match-item-event-series").text().trim() ?? "";
      const winner = s1 > s2 ? team1 : s2 > s1 ? team2 : "Draw";

      matches.push({
        id, url: BASE + href,
        team1: team1 || "TBD", team2: team2 || "TBD",
        event, series,
        starts_at: epoch ? parseInt(epoch) * 1000 : Date.now(),
        status: "completed",
        winner, score: `${s1}-${s2}`,
      });
    } catch { /* skip */ }
  });

  return matches;
}
