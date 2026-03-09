#!/usr/bin/env node
/**
 * valorant-mcp — Valorant Esports MCP Server
 *
 * Exposes Valorant pro match schedules, results, reminders, and
 * AI-powered match analysis as MCP tools any agent can use.
 *
 * Tools:
 *   get_upcoming_matches   — Live + upcoming matches (next N hours)
 *   get_recent_results     — Latest completed match results
 *   get_match_details      — Full stats for a specific match
 *   search_matches         — Search by team name or event
 *   get_match_analysis     — AI-powered match breakdown (Claude)
 *   get_match_preview      — Pre-match hype & context (Claude)
 *   subscribe_reminder     — Set a reminder for a match
 *   list_reminders         — See all your reminders
 *   cancel_reminder        — Remove a reminder
 */

import { Server }               from "@modelcontextprotocol/sdk/server/index.js";
import { StdioServerTransport } from "@modelcontextprotocol/sdk/server/stdio.js";
import {
  CallToolRequestSchema,
  ListToolsRequestSchema,
  type Tool,
} from "@modelcontextprotocol/sdk/types.js";

import { toolGetUpcomingMatches, toolGetRecentResults, toolGetMatchDetails, toolSearchMatches } from "./tools/matches.js";
import { toolGetMatchAnalysis, toolGetMatchPreview }                                             from "./tools/analysis.js";
import { toolSubscribeReminder, toolListReminders, toolCancelReminder }                          from "./tools/reminders.js";

// ── Tool Definitions ──────────────────────────────────────────────────────────

const TOOLS: Tool[] = [
  {
    name: "get_upcoming_matches",
    description: "Get all upcoming and live Valorant pro matches. Returns match IDs, teams, event names, and start times in IST.",
    inputSchema: {
      type: "object",
      properties: {
        hours_ahead: {
          type: "number",
          description: "How many hours ahead to look for matches. Default: 48. Max: 168 (7 days).",
          default: 48,
        },
      },
    },
  },
  {
    name: "get_recent_results",
    description: "Get the most recent completed Valorant pro match results with scores and winners.",
    inputSchema: {
      type: "object",
      properties: {
        limit: {
          type: "number",
          description: "Number of results to return. Default: 10. Max: 30.",
          default: 10,
        },
      },
    },
  },
  {
    name: "get_match_details",
    description: "Get full details for a specific match including map-by-map scores and player stats. Use after get_recent_results to get a match_id.",
    inputSchema: {
      type: "object",
      properties: {
        match_id: {
          type: "string",
          description: "The match ID from get_upcoming_matches or get_recent_results.",
        },
      },
      required: ["match_id"],
    },
  },
  {
    name: "search_matches",
    description: "Search for upcoming and recent Valorant matches by team name, region, or event name. e.g. 'Sentinels', 'Team Liquid', 'Champions', 'EMEA'.",
    inputSchema: {
      type: "object",
      properties: {
        query: {
          type: "string",
          description: "Team name, event name, or keyword to search for.",
        },
        include_results: {
          type: "boolean",
          description: "Whether to include past results in the search. Default: true.",
          default: true,
        },
      },
      required: ["query"],
    },
  },
  {
    name: "get_match_analysis",
    description: "Get a comprehensive AI-powered analysis of a completed Valorant match. Includes MVP, highlight rounds, map breakdown, and team performance summary. Requires ANTHROPIC_API_KEY.",
    inputSchema: {
      type: "object",
      properties: {
        match_id: {
          type: "string",
          description: "The match ID from get_recent_results or search_matches.",
        },
      },
      required: ["match_id"],
    },
  },
  {
    name: "get_match_preview",
    description: "Generate an AI-powered pre-match preview and hype summary for an upcoming match. Requires ANTHROPIC_API_KEY.",
    inputSchema: {
      type: "object",
      properties: {
        team1:         { type: "string", description: "First team name." },
        team2:         { type: "string", description: "Second team name." },
        event:         { type: "string", description: "Event/tournament name." },
        series:        { type: "string", description: "Format e.g. 'Bo3', 'Bo5'." },
        starts_at_ist: { type: "string", description: "Match start time in IST." },
      },
      required: ["team1", "team2"],
    },
  },
  {
    name: "subscribe_reminder",
    description: "Set a reminder for an upcoming Valorant match. The Pi daemon will send a notification N minutes before the match starts.",
    inputSchema: {
      type: "object",
      properties: {
        team: {
          type: "string",
          description: "Team name to watch for. All upcoming matches for this team will get reminders.",
        },
        minutes_before: {
          type: "number",
          description: "How many minutes before the match to send the reminder. Default: 5.",
          default: 5,
        },
        match_id: {
          type: "string",
          description: "Optional: set reminder for a specific match ID instead of all matches for a team.",
        },
      },
      required: ["team"],
    },
  },
  {
    name: "list_reminders",
    description: "List all your set Valorant match reminders with their status (pending, notified, missed).",
    inputSchema: {
      type: "object",
      properties: {},
    },
  },
  {
    name: "cancel_reminder",
    description: "Cancel a previously set Valorant match reminder.",
    inputSchema: {
      type: "object",
      properties: {
        match_id: {
          type: "string",
          description: "The match ID of the reminder to cancel.",
        },
      },
      required: ["match_id"],
    },
  },
];

// ── Server Setup ──────────────────────────────────────────────────────────────

const server = new Server(
  { name: "valorant-mcp", version: "1.0.0" },
  { capabilities: { tools: {} } }
);

server.setRequestHandler(ListToolsRequestSchema, async () => ({ tools: TOOLS }));

server.setRequestHandler(CallToolRequestSchema, async (request) => {
  const { name, arguments: args = {} } = request.params;

  try {
    let result: string;

    switch (name) {
      case "get_upcoming_matches": result = await toolGetUpcomingMatches(args as any); break;
      case "get_recent_results":   result = await toolGetRecentResults(args as any);   break;
      case "get_match_details":    result = await toolGetMatchDetails(args as any);    break;
      case "search_matches":       result = await toolSearchMatches(args as any);      break;
      case "get_match_analysis":   result = await toolGetMatchAnalysis(args as any);   break;
      case "get_match_preview":    result = await toolGetMatchPreview(args as any);    break;
      case "subscribe_reminder":   result = await toolSubscribeReminder(args as any);  break;
      case "list_reminders":       result = await toolListReminders();                 break;
      case "cancel_reminder":      result = await toolCancelReminder(args as any);     break;
      default:
        return { content: [{ type: "text", text: `Unknown tool: ${name}` }], isError: true };
    }

    return { content: [{ type: "text", text: result }] };

  } catch (err) {
    const msg = err instanceof Error ? err.message : String(err);
    return { content: [{ type: "text", text: `Error: ${msg}` }], isError: true };
  }
});

// ── Start ─────────────────────────────────────────────────────────────────────

const transport = new StdioServerTransport();
await server.connect(transport);
console.error("valorant-mcp running on stdio");
