/**
 * series.ts — Series format detection and match-end logic.
 *
 * KEY PRINCIPLE: Never infer match end from round scores.
 * Tech pauses, overtimes, and vlr.gg scrape lag all make that unreliable.
 * The only trustworthy signal is: match appears on /matches/results page.
 *
 * This module handles:
 *   - Parsing the series format string ("Bo1", "Bo2", "Bo3", "Bo5")
 *   - Validating that a reported score is genuinely final (guards against
 *     partial scores mid-series being misread as complete)
 */

export type SeriesFormat = "Bo1" | "Bo2" | "Bo3" | "Bo5" | "unknown";

/** Maps won needed to close a series. BO2 is special — always plays 2 maps. */
const WINS_NEEDED: Record<string, number> = {
  Bo1: 1,
  Bo2: 2, // not "wins needed" — maps played needed
  Bo3: 2,
  Bo5: 3,
};

export function parseSeriesFormat(raw: string): SeriesFormat {
  const s = raw.trim().replace(/\s+/g, "");
  if (/bo1/i.test(s)) return "Bo1";
  if (/bo2/i.test(s)) return "Bo2";
  if (/bo3/i.test(s)) return "Bo3";
  if (/bo5/i.test(s)) return "Bo5";
  return "unknown";
}

/**
 * Returns true only if the series score represents a completed series.
 *
 * Examples:
 *   isSeriesComplete("Bo3", 2, 0) → true   (2 map wins = done)
 *   isSeriesComplete("Bo3", 1, 1) → false  (still playing)
 *   isSeriesComplete("Bo2", 1, 1) → true   (BO2 always plays 2 maps)
 *   isSeriesComplete("Bo5", 3, 1) → true
 *   isSeriesComplete("Bo5", 2, 1) → false  (need 3 wins)
 */
export function isSeriesComplete(
  format: SeriesFormat,
  team1Maps: number,
  team2Maps: number,
): boolean {
  const mapsPlayed = team1Maps + team2Maps;

  if (format === "Bo2") {
    // BO2 is always played to completion (2 maps), including 1-1 draws
    return mapsPlayed === 2;
  }

  const needed = WINS_NEEDED[format];
  if (!needed) return false; // unknown format — don't guess

  return team1Maps >= needed || team2Maps >= needed;
}

/**
 * Parse a map score string like "2-1" or "2-0" into [team1Maps, team2Maps].
 * Returns null if the string is malformed.
 */
export function parseScore(score: string): [number, number] | null {
  const parts = score.trim().split("-");
  if (parts.length !== 2) return null;
  const a = parseInt(parts[0]);
  const b = parseInt(parts[1]);
  if (isNaN(a) || isNaN(b)) return null;
  return [a, b];
}

/**
 * Given a series format and a score string, determine the winner name.
 * Returns null if the series isn't complete yet.
 */
export function getSeriesWinner(
  format: SeriesFormat,
  score: string,
  team1Name: string,
  team2Name: string,
): string | null {
  const parsed = parseScore(score);
  if (!parsed) return null;

  const [s1, s2] = parsed;
  if (!isSeriesComplete(format, s1, s2)) return null;

  if (format === "Bo2") {
    if (s1 > s2) return team1Name;
    if (s2 > s1) return team2Name;
    return "Draw"; // 1-1
  }

  return s1 > s2 ? team1Name : team2Name;
}
