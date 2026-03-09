import { getMatchDetails } from "../scraper/vlr.js";
import { analyzeMatch, generateMatchPreview } from "../analysis/claude.js";
import { cacheDb } from "../db/index.js";

export async function toolGetMatchAnalysis(args: { match_id: string }): Promise<string> {
  const cached = cacheDb.getAnalysis(args.match_id);
  if (cached) return cached;

  const match = await getMatchDetails(args.match_id);
  if (!match) return `Match \`${args.match_id}\` not found. Use \`get_recent_results\` to find valid match IDs.`;

  if (!match.maps.length) {
    return "Match found but no detailed stats available yet. The match may still be in progress or stats haven't been published.";
  }

  const analysis = await analyzeMatch(match);
  cacheDb.setAnalysis(args.match_id, analysis);
  return analysis;
}

export async function toolGetMatchPreview(args: {
  team1: string;
  team2: string;
  event?: string;
  series?: string;
  starts_at_ist?: string;
}): Promise<string> {
  return generateMatchPreview(
    args.team1,
    args.team2,
    args.event        ?? "Valorant Esports",
    args.series       ?? "Best of 3",
    args.starts_at_ist ?? "TBD",
  );
}
