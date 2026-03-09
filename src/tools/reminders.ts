import { getUpcomingMatches, filterByTeam } from "../scraper/vlr.js";
import { reminderDb } from "../db/index.js";

const DAEMON_WARNING = "⚠️ Notifications require the Pi daemon to be running with a configured channel.";

export async function toolSubscribeReminder(args: {
  team: string;
  minutes_before?: number;
  match_id?: string;
}): Promise<string> {
  const minutesBefore = args.minutes_before ?? 5;
  const upcoming      = await getUpcomingMatches(168);

  if (args.match_id) {
    const match = upcoming.find(m => m.id === args.match_id);
    if (!match) return `Match ID \`${args.match_id}\` not found in upcoming matches.`;

    reminderDb.add(match.id, match.team1.name, match.team2.name, match.event, match.startsAt, minutesBefore);
    return [
      `✅ Reminder set!`,
      `📣 **${match.team1.name}** vs **${match.team2.name}**`,
      `🏆 ${match.event}`,
      `⏰ Alert ${minutesBefore} min before: ${match.startsAtIST}`,
      ``,
      DAEMON_WARNING,
    ].join("\n");
  }

  const matches = filterByTeam(upcoming, args.team);
  if (!matches.length) return `No upcoming matches found for "${args.team}" in the next 7 days.`;

  for (const match of matches) {
    reminderDb.add(match.id, match.team1.name, match.team2.name, match.event, match.startsAt, minutesBefore);
  }

  const list = matches.map(m =>
    `  • ${m.team1.name} vs ${m.team2.name} — ${m.startsAtIST} (${m.event})`
  ).join("\n");

  return [
    `✅ Set ${matches.length} reminder(s) for "${args.team}":`,
    list,
    ``,
    `⏰ Alert ${minutesBefore} minute(s) before each match.`,
    DAEMON_WARNING,
  ].join("\n");
}

export async function toolListReminders(): Promise<string> {
  const reminders = reminderDb.listAll();
  if (!reminders.length) return "No reminders set. Use `subscribe_reminder` to add some.";

  const now  = Date.now();
  const rows = reminders.map(r => {
    const startsAt = new Date(r.starts_at);
    const notifyAt = new Date(r.notify_at);
    const isPast   = r.starts_at < now;
    const status   = r.notified ? "✅ Notified" : isPast ? "❌ Missed" : "⏳ Pending";

    return [
      `${status} **${r.team1} vs ${r.team2}**`,
      `  📅 Match:  ${startsAt.toLocaleString("en-IN", { timeZone: "Asia/Kolkata" })}`,
      `  🔔 Alert:  ${notifyAt.toLocaleString("en-IN", { timeZone: "Asia/Kolkata" })}`,
      `  🏆 ${r.event}`,
      `  🆔 \`${r.match_id}\``,
    ].join("\n");
  });

  return [`## Your Reminders (${reminders.length})`, ...rows].join("\n\n");
}

export async function toolCancelReminder(args: { match_id: string }): Promise<string> {
  const found = reminderDb.listAll().find(r => r.match_id === args.match_id);
  if (!found) return `No reminder found for match ID \`${args.match_id}\`.`;

  reminderDb.markNotified(found.id);
  return `✅ Reminder cancelled for **${found.team1} vs ${found.team2}**.`;
}
