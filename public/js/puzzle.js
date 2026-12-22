// Date handling and the (lightly) obfuscated puzzle format.
//
// public/data/puzzles.json never contains the answer in plain text:
//   h     = sha256("answer|<date>|<artistId>")       -> checks a guess
//   t     = base64(titles JSON XOR keystream)         -> song titles, only decodable
//           where keystream = sha256("titles|<date>|<artistId>|<i>") blocks
//   p     = the same, keyed "photo|<date>|<artistId>"  -> the artist's photo for the
//           results card, {src, author, license, page} (optional)
//   clips = opaque file names
// scripts/build_puzzles.py produces this format. It stops someone casually reading
// network requests, not a determined cheater (the artist list is public, so the
// hash can be brute-forced). Real secrecy would need a server.

import { sha256Hex, sha256Of } from './sha256.js';
import { EPOCH_DATE, RESET_HOUR_UTC } from './config.js';

const DAY_MS = 86400000;

/** The puzzle date (YYYY-MM-DD) that is live at the given moment. */
export function currentPuzzleDate(now = Date.now()) {
  return new Date(now - RESET_HOUR_UTC * 3600000).toISOString().slice(0, 10);
}

/** Timestamp at which the puzzle after `date` goes live. */
export function nextResetTime(date) {
  const [y, m, d] = date.split('-').map(Number);
  return Date.UTC(y, m - 1, d + 1, RESET_HOUR_UTC);
}

export function puzzleNumber(date) {
  return Math.round((Date.parse(`${date}T00:00:00Z`) - Date.parse(`${EPOCH_DATE}T00:00:00Z`)) / DAY_MS) + 1;
}

export function isCorrect(puzzle, date, artistId) {
  return sha256Hex(`answer|${date}|${artistId}`) === puzzle.h;
}

/** Finds the answer by hashing every artist (the answer is always in the list). */
export function findAnswer(puzzle, date, artists) {
  return artists.find((a) => isCorrect(puzzle, date, a.id)) || null;
}

export function decryptTitles(puzzle, date, artistId) {
  return unscramble(puzzle.t, `titles|${date}|${artistId}`);
}

/** The artist's photo for the results card: {src, author, license, page}, or null. */
export function decryptPhoto(puzzle, date, artistId) {
  return puzzle.p ? unscramble(puzzle.p, `photo|${date}|${artistId}`) : null;
}

function unscramble(text, key) {
  try {
    const data = Uint8Array.from(atob(text), (c) => c.charCodeAt(0));
    for (let block = 0; block * 32 < data.length; block++) {
      const stream = sha256Of(`${key}|${block}`);
      for (let i = 0; i < 32 && block * 32 + i < data.length; i++) data[block * 32 + i] ^= stream[i];
    }
    return JSON.parse(new TextDecoder().decode(data));
  } catch {
    return null;
  }
}
