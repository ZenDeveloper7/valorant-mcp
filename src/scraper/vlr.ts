import axios from "axios";
import * as cheerio from "cheerio";
import { formatInTimeZone } from "date-fns-tz";
import type { UpcomingMatch, MatchResult, MapResult, PlayerStats, RoundResult, Team } from "./types.js";

const BASE            = "https://www.vlr.gg";
const IST             = "Asia/Kolkata";
const ROUNDS_PER_SIDE = 12; // standard half-length in a Valorant map

const http = axios.create({
  baseURL: BASE,
  timeout: 15000,
  headers: {
    "User-Agent": "Mozilla/5.0 (compatible; valorant-mcp/1.0)",
    "Accept-Language": "en-US,en;q=0.9",
  },
});

function toIST(date: Date): string {
  return formatInTimeZone(date, IST, "dd MMM yyyy, hh:mm a 'IST'");
}

function parseTeam($el: cheerio.Cheerio<cheerio.Element>, $: cheerio.CheerioAPI): Team {
  const name = $el.find(".match-item-vs-team-name").text().trim();
  const tag  = $el.find(".ge-text-light").first().text().trim();
  const logo = $el.find("img").attr("src") ?? undefined;
  return { name: name || tag, tag, logo: logo ? `https:${logo}` : undefined };
}

/** Returns items whose team1, team2, or event contains the query (case-insensitive). */
export function filterByTeam<T extends { team1: Team; team2: Team; event: string }>(
  items: T[],
  query: string,
): T[] {
  const q = query.toLowerCase();
  return items.filter(
    m =>
      m.team1.name.toLowerCase().includes(q) ||
      m.team2.name.toLowerCase().includes(q) ||
      m.event.toLowerCase().includes(q),
  );
}

// ── Upcoming Matches ──────────────────────────────────────────────────────────

export async function getUpcomingMatches(hoursAhead = 48): Promise<UpcomingMatch[]> {
  const { data } = await http.get("/matches");
  const $        = cheerio.load(data);
  const results: UpcomingMatch[] = [];
  const cutoff   = new Date(Date.now() + hoursAhead * 3_600_000);

  $(".match-item").each((_, el) => {
    try {
      const $el  = $(el);
      const href = $el.attr("href") ?? "";
      const id   = href.split("/")[1] ?? "";

      const epoch = $el.find("[data-utc-ts]").attr("data-utc-ts");
      if (!epoch) return;
      const startsAt = new Date(parseInt(epoch) * 1000);
      if (startsAt > cutoff) return;

      const teams  = $el.find(".match-item-vs-team");
      const team1  = parseTeam($(teams[0]), $);
      const team2  = parseTeam($(teams[1]), $);
      const event  = $el.find(".match-item-event").text().trim().split("\n")[0]?.trim() ?? "";
      const series = $el.find(".match-item-event-series").text().trim() ?? "";
      const status = $el.hasClass("mod-live") ? "live" : "upcoming";

      results.push({ id, url: BASE + href, team1, team2, event, series, startsAt, startsAtIST: toIST(startsAt), status });
    } catch { /* skip malformed rows */ }
  });

  return results.sort((a, b) => a.startsAt.getTime() - b.startsAt.getTime());
}

// ── Recent Results ────────────────────────────────────────────────────────────

export async function getRecentResults(limit = 20): Promise<MatchResult[]> {
  const { data } = await http.get("/matches/results");
  const $        = cheerio.load(data);
  const results: MatchResult[] = [];

  $(".match-item").each((_, el) => {
    if (results.length >= limit) return false; // break early once limit reached
    try {
      const $el  = $(el);
      const href = $el.attr("href") ?? "";
      const id   = href.split("/")[1] ?? "";

      const teams  = $el.find(".match-item-vs-team");
      const team1  = parseTeam($(teams[0]), $);
      const team2  = parseTeam($(teams[1]), $);

      const scores = $el.find(".match-item-vs-team-score");
      const s1     = parseInt($(scores[0]).text().trim()) || 0;
      const s2     = parseInt($(scores[1]).text().trim()) || 0;
      const winner = s1 > s2 ? team1.name : team2.name;

      const epoch    = $el.find("[data-utc-ts]").attr("data-utc-ts");
      const playedAt = epoch ? new Date(parseInt(epoch) * 1000) : new Date();
      const event    = $el.find(".match-item-event").text().trim().split("\n")[0]?.trim() ?? "";
      const series   = $el.find(".match-item-event-series").text().trim() ?? "";

      results.push({
        id, url: BASE + href, team1, team2,
        winner, score: `${s1}-${s2}`, event, series,
        playedAt, playedAtIST: toIST(playedAt), maps: [],
      });
    } catch { /* skip */ }
  });

  return results;
}

// ── Full Match Details ────────────────────────────────────────────────────────

/** Resolves a match URL from the listing pages, breaking early once found. */
async function resolveMatchUrl(matchId: string): Promise<string> {
  // Check results page first, then upcoming — both in parallel
  const [resultsHtml, upcomingHtml] = await Promise.all([
    http.get("/matches/results").then(r => r.data as string),
    http.get("/matches").then(r => r.data as string),
  ]);

  for (const html of [resultsHtml, upcomingHtml]) {
    const $ = cheerio.load(html);
    let found = "";
    $(".match-item").each((_, el) => {
      const href = $(el).attr("href") ?? "";
      if (href.startsWith(`/${matchId}/`)) {
        found = BASE + href;
        return false; // break .each()
      }
    });
    if (found) return found;
  }

  return "";
}

export async function getMatchDetails(matchId: string): Promise<MatchResult | null> {
  const matchUrl = await resolveMatchUrl(matchId);
  if (!matchUrl) return null;

  const { data } = await http.get(matchUrl);
  const $        = cheerio.load(data);

  const team1Name = $(".match-header-vs .mod-1 .wf-title-med").text().trim();
  const team2Name = $(".match-header-vs .mod-2 .wf-title-med").text().trim();
  const scores    = $(".match-header-vs-score .js-spoiler");
  const s1 = parseInt($(scores[0]).text().trim()) || 0;
  const s2 = parseInt($(scores[1]).text().trim()) || 0;

  const team1: Team = { name: team1Name, tag: team1Name.slice(0, 4) };
  const team2: Team = { name: team2Name, tag: team2Name.slice(0, 4) };
  const winner      = s1 > s2 ? team1.name : team2.name;
  const event       = $(".match-header-event").text().trim().split("\n")[0]?.trim() ?? "";
  const series      = $(".match-header-vs-note").text().trim() ?? "";
  const epoch       = $("[data-utc-ts]").first().attr("data-utc-ts");
  const playedAt    = epoch ? new Date(parseInt(epoch) * 1000) : new Date();

  const maps: MapResult[] = [];

  $(".vm-stats-game").each((_, mapEl) => {
    const $map    = $(mapEl);
    const mapName = $map.find(".map").text().trim().split("\n")[0]?.trim() ?? "Unknown";
    if (mapName === "All Maps") return;

    const mapScores = $map.find(".score");
    const ms1       = $(mapScores[0]).text().trim();
    const ms2       = $(mapScores[1]).text().trim();
    const mapWinner = parseInt(ms1) > parseInt(ms2) ? team1.name : team2.name;

    const team1Stats: PlayerStats[] = [];
    const team2Stats: PlayerStats[] = [];
    let teamIdx = 0;

    $map.find(".wf-table-inset tbody").each((_, tbody) => {
      const stats: PlayerStats[] = [];
      $(tbody).find("tr").each((_, row) => {
        const cells = $(row).find("td");
        if (cells.length < 6) return;
        stats.push({
          name:    $(cells[0]).find(".text-of").text().trim(),
          agent:   $(cells[1]).find("img").attr("title") ?? "",
          acs:     parseInt($(cells[2]).text().trim()) || 0,
          kills:   parseInt($(cells[3]).text().trim()) || 0,
          deaths:  parseInt($(cells[4]).find(".mod-both").text().trim()) || 0,
          assists: parseInt($(cells[4]).find(".mod-t").text().trim()) || 0,
          kast:    $(cells[6]).text().trim(),
          adr:     parseFloat($(cells[7]).text().trim()) || 0,
          fk:      parseInt($(cells[9]).text().trim()) || 0,
          fd:      parseInt($(cells[10]).text().trim()) || 0,
        });
      });
      if (teamIdx === 0) team1Stats.push(...stats);
      else               team2Stats.push(...stats);
      teamIdx++;
    });

    const rounds: RoundResult[] = [];
    $map.find(".vlr-rounds .rnd-sq").each((i, rnd) => {
      const side    = $(rnd).attr("class") ?? "";
      const winType = $(rnd).attr("title") ?? "";
      const isFirstHalf = i < ROUNDS_PER_SIDE;
      const roundWinner = side.includes("mod-win")
        ? (isFirstHalf ? team1.name : team2.name)
        : (isFirstHalf ? team2.name : team1.name);
      rounds.push({ number: i + 1, winner: roundWinner, winType });
    });

    maps.push({ map: mapName, winner: mapWinner, score: `${ms1}-${ms2}`, team1Stats, team2Stats, rounds });
  });

  return { id: matchId, url: matchUrl, team1, team2, winner, score: `${s1}-${s2}`, event, series, playedAt, playedAtIST: toIST(playedAt), maps };
}

// ── Search ────────────────────────────────────────────────────────────────────

export async function searchMatches(query: string, includeResults = true): Promise<(UpcomingMatch | MatchResult)[]> {
  const [upcoming, results] = await Promise.all([
    getUpcomingMatches(168),
    includeResults ? getRecentResults(50) : Promise.resolve([]),
  ]);

  return [
    ...filterByTeam(upcoming, query),
    ...filterByTeam(results, query),
  ];
}
