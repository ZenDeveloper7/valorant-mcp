import type { MatchResult } from "../scraper/types.js";

export function matchAnalysisPrompt(match: MatchResult): string {
  const statsPayload = match.maps.map((m, i) => {
    const allPlayers = [...m.team1Stats, ...m.team2Stats];

    // Single pass to find top ACS and top kills
    let topACS   = allPlayers[0];
    let topKills = allPlayers[0];
    for (const p of allPlayers) {
      if (p.acs   > (topACS?.acs   ?? 0)) topACS   = p;
      if (p.kills > (topKills?.kills ?? 0)) topKills = p;
    }

    const t1rounds = m.rounds.filter(r => r.winner === match.team1.name).length;
    const t2rounds = m.rounds.filter(r => r.winner === match.team2.name).length;
    const roundSummary = m.rounds.length
      ? `${t1rounds} rounds won by ${match.team1.name}, ${t2rounds} by ${match.team2.name}`
      : "Round data unavailable";

    const formatStats = (players: typeof m.team1Stats) =>
      players.map(p =>
        `  ${p.name} (${p.agent}): ${p.kills}/${p.deaths}/${p.assists} | ACS: ${p.acs} | ADR: ${p.adr} | KAST: ${p.kast}`
      ).join("\n");

    return [
      `Map ${i + 1}: ${m.map}`,
      `Score: ${m.score} (Winner: ${m.winner})`,
      roundSummary,
      ``,
      `${match.team1.name} Players:`,
      formatStats(m.team1Stats),
      ``,
      `${match.team2.name} Players:`,
      formatStats(m.team2Stats),
      ``,
      `Map MVP by ACS: ${topACS?.name ?? "N/A"} (${topACS?.acs ?? 0} ACS)`,
      `Most Kills: ${topKills?.name ?? "N/A"} (${topKills?.kills ?? 0} kills)`,
    ].join("\n");
  }).join("\n\n---\n\n");

  return `You are a Valorant esports analyst. Analyze this professional match and provide a detailed summary.

MATCH: ${match.team1.name} vs ${match.team2.name}
EVENT: ${match.event} — ${match.series}
FINAL SCORE: ${match.winner} wins ${match.score}
DATE: ${match.playedAtIST}

DETAILED STATS:
${statsPayload}

Provide a comprehensive match analysis with these sections:

## Match Summary
2-3 sentence overview of how the match went.

## MVP
Who was the match MVP and why? Back it up with stats.

## Map-by-Map Breakdown
For each map: key moments, standout players, how it was won/lost.

## Highlight Round
Identify the most important round(s) that swung the match. Explain why.

## Key Stats
Notable individual performances, any exceptional stats worth mentioning.

## Conclusion
What does this result mean for both teams? Tournament implications if relevant.

Keep it engaging, analytical, and concise. Use Valorant-specific terminology naturally.`;
}

export function matchPreviewPrompt(
  team1: string,
  team2: string,
  event: string,
  series: string,
  startsAtIST: string,
): string {
  return `You are a Valorant esports analyst. Write a brief match preview.

UPCOMING MATCH: ${team1} vs ${team2}
EVENT: ${event} — ${series}
TIME: ${startsAtIST}

Write a 3-4 sentence preview covering:
- What's at stake in this match
- Any notable context about these teams (recent form, rivalry, tournament position)
- What to watch for

Keep it hype and concise. If you don't have specific recent context, focus on general team strengths and what makes this matchup interesting.`;
}
