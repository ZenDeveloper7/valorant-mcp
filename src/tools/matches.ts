import { getUpcomingMatches, getRecentResults, getMatchDetails, searchMatches } from "../scraper/vlr.js";
import { cacheDb } from "../db/index.js";
import type { UpcomingMatch, MatchResult } from "../scraper/types.js";

const MAX_RESULTS_LIMIT = 30;

function formatUpcoming(m: UpcomingMatch): string {
  return [
    `🎮 **${m.team1.name}** vs **${m.team2.name}**`,
    `📅 ${m.startsAtIST}`,
    `🏆 ${m.event}`,
    `📋 ${m.series}`,
    `🔗 ${m.url}`,
    `🆔 Match ID: \`${m.id}\``,
    m.status === "live" ? "🔴 **LIVE NOW**" : "",
  ].filter(Boolean).join("\n");
}

function formatResult(m: MatchResult): string {
  return [
    `✅ **${m.winner}** won`,
    `👥 ${m.team1.name} ${m.score} ${m.team2.name}`,
    `📅 ${m.playedAtIST}`,
    `🏆 ${m.event} — ${m.series}`,
    `🔗 ${m.url}`,
    `🆔 Match ID: \`${m.id}\``,
  ].join("\n");
}

function formatMatchDetails(match: MatchResult): string {
  const mapSummaries = match.maps.length
    ? match.maps.map((m, i) => `**Map ${i + 1}: ${m.map}** — ${m.score} (${m.winner} wins)`).join("\n")
    : "No map data available";

  return [
    `# ${match.team1.name} vs ${match.team2.name}`,
    `**Winner:** ${match.winner} (${match.score})`,
    `**Event:** ${match.event} — ${match.series}`,
    `**Date:** ${match.playedAtIST}`,
    "",
    "## Maps",
    mapSummaries,
    "",
    `Use \`get_match_analysis\` with ID \`${match.id}\` for AI-powered breakdown.`,
  ].join("\n");
}

export async function toolGetUpcomingMatches(args: { hours_ahead?: number }): Promise<string> {
  const hours   = args.hours_ahead ?? 48;
  const matches = await getUpcomingMatches(hours);

  if (!matches.length) return `No upcoming matches found in the next ${hours} hours.`;

  const live     = matches.filter(m => m.status === "live");
  const upcoming = matches.filter(m => m.status === "upcoming");
  const parts: string[] = [];

  if (live.length) {
    parts.push(`## 🔴 Live Now (${live.length})`);
    parts.push(...live.map(formatUpcoming));
  }
  if (upcoming.length) {
    parts.push(`## 📅 Upcoming — Next ${hours}h (${upcoming.length})`);
    parts.push(...upcoming.map(formatUpcoming));
  }

  return parts.join("\n\n");
}

export async function toolGetRecentResults(args: { limit?: number }): Promise<string> {
  const limit   = Math.min(args.limit ?? 10, MAX_RESULTS_LIMIT);
  const results = await getRecentResults(limit);

  if (!results.length) return "No recent results found.";

  return [`## Recent Results (${results.length})`, ...results.map(formatResult)].join("\n\n");
}

export async function toolGetMatchDetails(args: { match_id: string }): Promise<string> {
  const cached = cacheDb.getMatch(args.match_id);
  if (cached) return cached;

  const match = await getMatchDetails(args.match_id);
  if (!match) return `Match \`${args.match_id}\` not found. Use \`get_recent_results\` to find valid match IDs.`;

  const formatted = formatMatchDetails(match);
  cacheDb.setMatch(args.match_id, formatted);
  return formatted;
}

export async function toolSearchMatches(args: { query: string; include_results?: boolean }): Promise<string> {
  const matches = await searchMatches(args.query, args.include_results ?? true);
  if (!matches.length) return `No matches found for "${args.query}".`;

  const upcoming = matches.filter((m): m is UpcomingMatch => "status" in m);
  const results  = matches.filter((m): m is MatchResult   => !("status" in m));
  const parts    = [`## Search: "${args.query}" (${matches.length} found)`];

  if (upcoming.length) {
    parts.push(`### Upcoming (${upcoming.length})`);
    parts.push(...upcoming.map(formatUpcoming));
  }
  if (results.length) {
    parts.push(`### Results (${results.length})`);
    parts.push(...results.map(formatResult));
  }

  return parts.join("\n\n");
}
