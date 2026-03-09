import Anthropic from "@anthropic-ai/sdk";
import type { MatchResult } from "../scraper/types.js";
import { matchAnalysisPrompt, matchPreviewPrompt } from "./prompts.js";

if (!process.env.ANTHROPIC_API_KEY) {
  throw new Error("ANTHROPIC_API_KEY environment variable is not set.");
}

const client = new Anthropic();

function extractText(response: Anthropic.Message): string {
  const block = response.content.find(b => b.type === "text");
  return block?.type === "text" ? block.text : "Analysis unavailable.";
}

export async function analyzeMatch(match: MatchResult): Promise<string> {
  if (!match.maps.length) {
    return `**${match.team1.name} vs ${match.team2.name}**\nScore: ${match.score}\nWinner: ${match.winner}\nNo detailed map data available yet.`;
  }

  const response = await client.messages.create({
    model: "claude-opus-4-6",
    max_tokens: 2048,
    thinking: { type: "adaptive" },
    messages: [{ role: "user", content: matchAnalysisPrompt(match) }],
  });

  return extractText(response);
}

export async function generateMatchPreview(
  team1: string,
  team2: string,
  event: string,
  series: string,
  startsAtIST: string,
): Promise<string> {
  const response = await client.messages.create({
    model: "claude-opus-4-6",
    max_tokens: 512,
    messages: [{ role: "user", content: matchPreviewPrompt(team1, team2, event, series, startsAtIST) }],
  });

  return extractText(response);
}
