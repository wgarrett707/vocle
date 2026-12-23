// Central settings. To rename the game, change GAME_NAME here and the two
// "Vocle" strings in index.html (<title> and the header). The header wordmark
// is drawn from GAME_NAME, one LED colour per letter for the first five.
export const GAME_NAME = 'Vocle';

// Puzzle #1. Puzzle numbers are counted in days from this date.
export const EPOCH_DATE = '2026-12-04';

// Everyone switches to the next puzzle at midnight in this time zone (New York, so midnight
// EST in winter and EDT in summer). RESET_LABEL is how the help screen words it.
export const RESET_TIME_ZONE = 'America/New_York';
export const RESET_LABEL = 'midnight ET';

export const MAX_ATTEMPTS = 5;
export const CLIP_SECONDS = 5;
export const MAX_SUGGESTIONS = 8;

// Prefix for localStorage keys. Changing it wipes everyone's saved stats.
export const STORAGE_PREFIX = 'singer-game';

export const ARTISTS_URL = 'data/artists.json';
export const PUZZLES_URL = 'data/puzzles.json';
// Local only, never committed: a puzzle for every finished singer (scripts/build_debug.py).
export const DEBUG_PUZZLES_URL = 'debug/puzzles.json';

// Running on this computer (python -m http.server, etc.), not on the live site.
const LOCAL_DEV = ['localhost', '127.0.0.1', '[::1]'].includes(location.hostname) || location.hostname.endsWith('.localhost');

// Enables ?date=YYYY-MM-DD and ?reset=1 for testing. Local only: on the live site anyone
// could otherwise open a future puzzle.
export const ALLOW_DEBUG_PARAMS = LOCAL_DEV;

// TEMPORARY: shows a "Reset" button that wipes today's guesses (and takes a finished
// game back out of the stats) so the puzzle can be replayed. Local only.
export const SHOW_RESET_BUTTON = LOCAL_DEV;

// Hint shown under each clip number (clip 1 = least popular song).
export const CLIP_LABELS = ['Deep cut', 'Lesser-known song', 'Known song', 'Popular song', 'Biggest hit'];

// Each clip's colour, fixed for every puzzle: clip 1 is always green, clip 5 always orange.
// Used by the waveform, clip tabs, song list and stats bars.
export const CLIP_COLORS = ['#22C55E', '#3B82F6', '#EC4899', '#8B5CF6', '#F97316'];

// Accounts (sign in with Google to keep stats across devices). Paste the web app config
// from your Firebase project here (README, "Accounts"). These values are not secret:
// the database rules in firestore.rules are what protect each player's data.
// null = no accounts: the sign-in button is hidden and progress stays on each device.
// authDomain: on vocle.io it is vocle.io itself, whose /__/auth/ pages vercel.json passes
// through to Firebase. Sign-in then stays on one site, which Safari and other browsers that
// block third-party storage need. Elsewhere (localhost) Firebase's own domain is used.
const FIREBASE_HOSTS = ['vocle.io', 'www.vocle.io'];
export const FIREBASE_CONFIG = {
  apiKey: 'AIzaSyCMwIOWr84yaVfAT8nOZe3Yp2KXdJiJHTc',
  authDomain: FIREBASE_HOSTS.includes(location.hostname) ? location.hostname : 'vocle-2f17a.firebaseapp.com',
  projectId: 'vocle-2f17a',
  storageBucket: 'vocle-2f17a.firebasestorage.app',
  messagingSenderId: '125981984013',
  appId: '1:125981984013:web:5a9ad57cc0e3d2861cdc44',
};
