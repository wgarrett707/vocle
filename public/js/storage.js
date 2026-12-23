// Progress and stats in localStorage, plus the merge used to sync them with an account
// (see account.js).
//
// Stats aren't stored as running totals. Each finished day keeps one small result
// ({ w: won 0/1, n: clips used }) and the stats are counted from that history. That makes
// combining two devices exact: the union of their days, never double counting.

import { STORAGE_PREFIX, MAX_ATTEMPTS } from './config.js';
import { puzzleNumber } from './puzzle.js';

const KEYS = {
  games: `${STORAGE_PREFIX}:games`, // { "YYYY-MM-DD": game } (recent days only)
  results: `${STORAGE_PREFIX}:results`, // { "YYYY-MM-DD": { w, n } } (every finished day)
  removed: `${STORAGE_PREFIX}:removed`, // days wiped with Reset, still to be wiped from the account
  seenHelp: `${STORAGE_PREFIX}:seenHelp`,
};
const KEEP_GAMES = 30;

function read(key, fallback) {
  try {
    const raw = localStorage.getItem(key);
    return raw ? JSON.parse(raw) : fallback;
  } catch {
    return fallback;
  }
}

function write(key, value) {
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch {
    // Storage full or blocked (e.g. some private modes): the game still works, it just won't persist.
  }
}

// Something to sync changed (account.js listens).
const listeners = new Set();
export function onChange(fn) { listeners.add(fn); }
function changed() { listeners.forEach((fn) => fn()); }

function setRemoved(date, on) {
  const list = new Set(read(KEYS.removed, []));
  if (on === list.has(date)) return;
  if (on) list.add(date); else list.delete(date);
  write(KEYS.removed, [...list]);
}

/**
 * A game: { attempts: [{ r: 'skip' | 'wrong' | 'correct', id?: artistId }],
 *           status: 'playing' | 'won' | 'lost', recorded: boolean,
 *           p: the puzzle it was played on (app.js puzzleTag) }
 */
export function loadGame(date) {
  const game = read(KEYS.games, {})[date];
  if (game && Array.isArray(game.attempts)) return game;
  return { attempts: [], status: 'playing', recorded: false };
}

function keepRecent(games) {
  const keep = Object.keys(games).sort().slice(-KEEP_GAMES);
  return Object.fromEntries(keep.map((d) => [d, games[d]]));
}

export function saveGame(date, game) {
  const games = read(KEYS.games, {});
  games[date] = game;
  write(KEYS.games, keepRecent(games));
  setRemoved(date, false);
  changed();
}

export function clearGame(date) {
  const games = read(KEYS.games, {});
  delete games[date];
  write(KEYS.games, games);
  setRemoved(date, true);
  changed();
}

// ---------------------------------------------------------------------------
// Results and stats
// ---------------------------------------------------------------------------

function loadResults() {
  let results = read(KEYS.results, null);
  if (!results) {
    // first run of this version: rebuild the history from the saved games
    results = {};
    for (const [date, g] of Object.entries(read(KEYS.games, {}))) {
      if (g?.recorded && g.status !== 'playing') results[date] = { w: g.status === 'won' ? 1 : 0, n: g.attempts.length };
    }
    write(KEYS.results, results);
  }
  return results;
}

function emptyStats() {
  return { played: 0, wins: 0, streak: 0, maxStreak: 0, lastWon: null, dist: Array(MAX_ATTEMPTS).fill(0) };
}

/** Counts the stats from the day-by-day results. */
export function loadStats() {
  const s = emptyStats();
  const days = Object.entries(loadResults())
    .map(([date, r]) => ({ num: puzzleNumber(date), ...r }))
    .sort((a, b) => a.num - b.num);
  for (const day of days) {
    s.played += 1;
    if (day.w) {
      s.wins += 1;
      s.dist[day.n - 1] = (s.dist[day.n - 1] || 0) + 1;
      s.streak = s.lastWon === day.num - 1 ? s.streak + 1 : 1;
      s.maxStreak = Math.max(s.maxStreak, s.streak);
      s.lastWon = day.num;
    } else {
      s.streak = 0;
    }
  }
  return s;
}

/** Records a finished game for `date`; `used` = clips used. */
export function recordResult(date, won, used) {
  const results = loadResults();
  results[date] = { w: won ? 1 : 0, n: used };
  write(KEYS.results, results);
  setRemoved(date, false);
  changed();
}

/** Takes a day back out of the stats (for the temporary Reset button). */
export function unrecordResult(date) {
  const results = loadResults();
  delete results[date];
  write(KEYS.results, results);
  setRemoved(date, true);
  changed();
}

/** The streak as of puzzle `number`: it lapses if yesterday's puzzle wasn't won. */
export function currentStreak(stats, number) {
  return stats.lastWon !== null && stats.lastWon >= number - 1 ? stats.streak : 0;
}

export function hasSeenHelp() {
  return read(KEYS.seenHelp, false);
}

export function markHelpSeen() {
  write(KEYS.seenHelp, true);
}

// ---------------------------------------------------------------------------
// Sync (used by account.js)
// ---------------------------------------------------------------------------

/** Everything that gets synced, as stored on this device. */
export function snapshot() {
  return { games: read(KEYS.games, {}), results: loadResults(), removed: read(KEYS.removed, []) };
}

/** Of two copies of one day's game, the one that got further. */
function further(a, b) {
  if (!a) return b;
  if (!b) return a;
  // a game tagged with its puzzle beats an untagged one: the untagged one is from before
  // tagging and may be for a puzzle that was since replaced (app.js discards those)
  if (Boolean(a.p) !== Boolean(b.p)) return a.p ? a : b;
  const done = (g) => g.status !== 'playing';
  if (done(a) !== done(b)) return done(a) ? a : b;
  return (b.attempts?.length || 0) > (a.attempts?.length || 0) ? b : a;
}

/** Combines this device (`local`, from snapshot()) with the account's copy (`cloud`). */
export function merge(local, cloud) {
  const removed = new Set(local.removed || []);
  const results = { ...(cloud.results || {}), ...local.results };
  const games = {};
  for (const date of new Set([...Object.keys(cloud.games || {}), ...Object.keys(local.games)])) {
    const g = further(local.games[date], cloud.games?.[date]);
    if (g && Array.isArray(g.attempts)) {
      const { statsBefore, ...clean } = g; // old saves carried a stats copy; not needed any more
      games[date] = clean;
    }
  }
  for (const date of removed) {
    delete results[date];
    delete games[date];
  }
  return { games: keepRecent(games), results };
}

/** Saves merged data on this device. Returns the days whose game changed. */
export function adopt(merged, doneRemoving = []) {
  const before = read(KEYS.games, {});
  write(KEYS.games, merged.games);
  write(KEYS.results, merged.results);
  const left = read(KEYS.removed, []).filter((d) => !doneRemoving.includes(d));
  write(KEYS.removed, left);
  return Object.keys({ ...before, ...merged.games })
    .filter((d) => JSON.stringify(before[d]) !== JSON.stringify(merged.games[d]));
}
