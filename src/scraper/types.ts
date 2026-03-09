export interface Team {
  name: string;
  tag: string;
  logo?: string;
}

export interface UpcomingMatch {
  id: string;
  url: string;
  team1: Team;
  team2: Team;
  event: string;
  series: string;       // e.g. "Bo3", "Bo5"
  startsAt: Date;
  startsAtIST: string;  // human-readable IST
  status: "upcoming" | "live";
}

export interface PlayerStats {
  name: string;
  agent: string;
  kills: number;
  deaths: number;
  assists: number;
  acs: number;    // Average Combat Score
  adr: number;    // Average Damage per Round
  fk: number;     // First Kills
  fd: number;     // First Deaths
  kast: string;   // KAST%
}

export interface MapResult {
  map: string;
  winner: string;
  score: string;         // e.g. "13-7"
  team1Stats: PlayerStats[];
  team2Stats: PlayerStats[];
  rounds: RoundResult[];
}

export interface RoundResult {
  number: number;
  winner: string;
  winType: string;       // e.g. "Elimination", "Defuse", "Timeout"
}

export interface MatchResult {
  id: string;
  url: string;
  team1: Team;
  team2: Team;
  winner: string;
  score: string;         // e.g. "2-1" (maps)
  event: string;
  series: string;
  playedAt: Date;
  playedAtIST: string;
  maps: MapResult[];
}
