// Optional accounts: sign in with Google to keep stats and streaks across devices.
//
// Uses Firebase (Authentication + Cloud Firestore), loaded from Google's CDN only when
// FIREBASE_CONFIG is set in config.js; without it the game is exactly as before (this
// device only). Setup steps: README, "Accounts".
//
// Data: one document per player, users/{uid} = { games, results, updated }. Nothing else
// about the player is stored (no name or email). Each sync is a transaction: read the
// account's copy, merge it with this device's (storage.js merge), write the result to both.

import { FIREBASE_CONFIG } from './config.js';
import * as store from './storage.js';

const SDK = 'https://www.gstatic.com/firebasejs/10.12.2';

export const accountsEnabled = Boolean(FIREBASE_CONFIG && FIREBASE_CONFIG.apiKey);

/** status: 'off' | 'loading' | 'signed-out' | 'syncing' | 'synced' | 'error' */
const state = { status: accountsEnabled ? 'loading' : 'off', user: null, error: '' };
const listeners = new Set();
let fb = null;
let onRemote = null;

export function onAccount(fn) {
  listeners.add(fn);
  fn(state);
}

function emit(patch) {
  Object.assign(state, patch);
  listeners.forEach((fn) => fn(state));
}

/**
 * Starts the account system. onRemoteChange(dates) is called when syncing brought in
 * progress made on another device (e.g. today's puzzle was finished there).
 */
export async function initAccount({ onRemoteChange } = {}) {
  if (!accountsEnabled) return;
  onRemote = onRemoteChange;
  try {
    const [app, auth, fs] = await Promise.all([
      import(`${SDK}/firebase-app.js`),
      import(`${SDK}/firebase-auth.js`),
      import(`${SDK}/firebase-firestore.js`),
    ]);
    const instance = app.initializeApp(FIREBASE_CONFIG);
    fb = { auth: auth.getAuth(instance), db: fs.getFirestore(instance), authApi: auth, fs };
  } catch (err) {
    console.warn('Accounts unavailable:', err);
    emit({ status: 'error', error: 'Accounts are unavailable right now' });
    return;
  }

  fb.authApi.getRedirectResult(fb.auth).catch((err) => console.warn('Sign-in failed:', err));
  fb.authApi.onAuthStateChanged(fb.auth, (user) => {
    emit({
      user: user ? { uid: user.uid, name: user.displayName || 'Signed in' } : null,
      status: user ? 'syncing' : 'signed-out',
      error: '',
    });
    if (user) syncNow({ notify: true });
  });

  store.onChange(syncSoon);
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') syncNow({ notify: true }); // pick up other devices' progress
  });
  addEventListener('online', () => syncNow({ notify: true }));
}

/**
 * Opens Google sign-in. Call straight from a tap (no awaits before it), or the popup is blocked.
 * Falls back to a full-page redirect where popups don't work.
 */
export function signIn() {
  if (!fb) return Promise.resolve();
  const { authApi, auth } = fb;
  const provider = new authApi.GoogleAuthProvider();
  provider.setCustomParameters({ prompt: 'select_account' });
  return authApi.signInWithPopup(auth, provider).catch((err) => {
    if (['auth/popup-blocked', 'auth/operation-not-supported-in-environment'].includes(err.code)) {
      return authApi.signInWithRedirect(auth, provider);
    }
    if (['auth/popup-closed-by-user', 'auth/cancelled-popup-request'].includes(err.code)) return null;
    console.warn('Sign-in failed:', err);
    emit({ error: 'Sign-in failed. Try again.' });
    return null;
  });
}

/** Signs out. Progress stays on this device; the account keeps its copy. */
export function signOut() {
  return fb ? fb.authApi.signOut(fb.auth) : Promise.resolve();
}

// ---------------------------------------------------------------------------
// Sync
// ---------------------------------------------------------------------------

let timer = 0;
let running = null;
let again = false;
let notifyNext = false;

function syncSoon() {
  if (!state.user) return;
  clearTimeout(timer);
  timer = setTimeout(() => syncNow(), 1000);
}

export async function syncNow({ notify = false } = {}) {
  if (!fb || !state.user) return;
  notifyNext ||= notify;
  if (running) {
    again = true;
    return;
  }
  clearTimeout(timer);
  running = sync();
  const changedDays = await running;
  running = null;
  if (notifyNext && changedDays.length) onRemote?.(changedDays);
  notifyNext = false;
  if (again) {
    again = false;
    syncNow();
  }
}

/** One round: merge this device with the account, inside a transaction. Returns changed days. */
async function sync() {
  const { fs, db } = fb;
  const uid = state.user.uid;
  const ref = fs.doc(db, 'users', uid);
  const local = store.snapshot();
  emit({ status: 'syncing' });
  try {
    const merged = await fs.runTransaction(db, async (tx) => {
      const snap = await tx.get(ref);
      const cloud = snap.exists() ? snap.data() : {};
      const m = store.merge(local, cloud);
      const same = snap.exists() && stable(m.games) === stable(cloud.games || {})
        && stable(m.results) === stable(cloud.results || {});
      if (!same) tx.set(ref, { games: m.games, results: m.results, updated: fs.serverTimestamp() });
      return m;
    });
    if (state.user?.uid !== uid) return []; // signed out meanwhile
    // a guess may have landed while this ran: fold it in, and send it on the next round
    const now = store.snapshot();
    const final = store.merge({ ...now, removed: now.removed.filter((d) => !local.removed.includes(d)) }, merged);
    if (stable(final) !== stable(merged)) again = true;
    const changedDays = store.adopt(final, local.removed);
    emit({ status: 'synced', error: '' });
    return changedDays;
  } catch (err) {
    console.warn('Sync failed:', err);
    emit({ status: 'error', error: navigator.onLine ? 'Couldn’t sync. Will retry.' : 'Offline. Will sync later.' });
    return [];
  }
}

/** JSON with sorted keys, for comparing. */
function stable(value) {
  if (Array.isArray(value)) return `[${value.map(stable).join(',')}]`;
  if (value && typeof value === 'object') {
    return `{${Object.keys(value).sort().map((k) => `${JSON.stringify(k)}:${stable(value[k])}`).join(',')}}`;
  }
  return JSON.stringify(value ?? null);
}
