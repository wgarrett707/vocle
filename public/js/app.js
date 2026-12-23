import {
  GAME_NAME, MAX_ATTEMPTS, CLIP_SECONDS, MAX_SUGGESTIONS, RESET_LABEL,
  ARTISTS_URL, PUZZLES_URL, DEBUG_PUZZLES_URL, ALLOW_DEBUG_PARAMS, CLIP_COLORS, SHOW_RESET_BUTTON,
} from './config.js';
import {
  currentPuzzleDate, nextResetTime, puzzleNumber, isCorrect, findAnswer, decryptTitles, decryptPhoto,
} from './puzzle.js';
import { ArtistIndex } from './search.js';
import { ClipPlayer } from './player.js';
import * as store from './storage.js';
import { SmoothWave } from './wave.js';
import { accountsEnabled, initAccount, onAccount, signIn, signOut } from './account.js';
import { sfx, unlock as unlockSound } from './sfx.js';
import { lightning, flash, sparks, reducedMotion } from './fx.js';

const FADE_OUT_MS = 500; // game over: the screen fades to black...
const FADE_IN_MS = 400; // ...and back in on the result
const SLAM_MS = 400; // the answer card's rise after a first-clip win (style.css times the rest from it)
const FLIP_MS = 1400; // the card turning over after any other ending
const NEXT_CLIP_DELAY = 450; // ms between a skip/wrong guess and the next clip starting

const SQUARES = { correct: '🟩', wrong: '🟥', skip: '⬛', unused: '⬜' };

const $ = (id) => document.getElementById(id);

/** Tiny element builder: h('li', { class: 'x', text: 'hi', onclick }, ...children) */
function h(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value == null || value === false) continue;
    if (key === 'class') node.className = value;
    else if (key === 'text') node.textContent = value;
    else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? '' : value);
  }
  for (const child of children.flat()) if (child != null && child !== false) node.append(child);
  return node;
}

const finePointer = matchMedia('(pointer: fine)'); // mouse: safe to focus the guess box without opening a keyboard
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const formatTime = (s) => `0:${String(Math.floor(s)).padStart(2, '0')}`;
const WAVE_RESOLUTION = 180; // waveform levels per clip (smoothed when drawn)
const clipColor = (i) => CLIP_COLORS[i % CLIP_COLORS.length];
const GREY = '#6e6e6e'; // a clip already guessed

/** Crossfades a .swap element to new text (old text fades out underneath). */
function swapText(slot, text) {
  const cur = slot.lastElementChild;
  if (cur && !cur.classList.contains('out') && cur.textContent === text) return;
  for (const old of [...slot.children]) {
    if (old.classList.contains('out')) continue;
    old.classList.replace('in', 'out') || old.classList.add('out');
    setTimeout(() => old.remove(), 400);
  }
  slot.append(h('span', { class: 'in', text }));
}

// ---------------------------------------------------------------------------
// State
// ---------------------------------------------------------------------------

const ctx = {
  date: null, // puzzle date being played (YYYY-MM-DD)
  isDebugDate: false,
  scratch: false, // a debug singer's puzzle: played in memory only, never saved
  number: 0,
  puzzle: null, // { h, clips[], t }
  artists: [],
  byId: new Map(),
  index: null,
  game: null, // see storage.js
  chosenArtist: null, // picked from suggestions, not yet submitted
  results: [], // current suggestions
  active: -1, // highlighted suggestion
  answer: undefined, // artist object once revealed
  titles: null,
  player: null,
  rows: [], // one per clip: { li, btn, text, side, time, wave }
  peaks: {}, // clip -> waveform levels (or 'loading')
  resultShown: false,
  slam: false, // won on the first clip just now (not a finished game reopened): the card slams in
  flip: false, // ended just now, but not on the first clip: the card turns over from its back
  fading: false, // the game just ended and the screen is fading to black: the rows stay as they were
  countdownTimer: 0,
  heard: new Set(), // clips played this visit (an unheard current clip invites a tap)
  expanded: null, // the clip tapped last while guessing: its row is the tall one (null = the current clip)
  // while a guess animates, the rows lag behind the saved game:
  lastKey: null,
};

const isOver = () => ctx.game.status !== 'playing';
const unlockedCount = () => (isOver() ? MAX_ATTEMPTS : ctx.game.attempts.length + 1);
const clipUrl = (i) => ctx.puzzle.clips[i];
/** The clip being guessed now. */
const currentClip = () => Math.min(ctx.game.attempts.length, MAX_ATTEMPTS - 1);

// ---------------------------------------------------------------------------
// Boot
// ---------------------------------------------------------------------------

async function main() {
  document.title = GAME_NAME;
  document.querySelectorAll('[data-game-name]').forEach((n) => { n.textContent = GAME_NAME; });
  $('reset-time').textContent = RESET_LABEL;
  wireDialogs();
  wireAccount();

  const params = new URLSearchParams(location.search);
  const forcedDate = ALLOW_DEBUG_PARAMS && params.get('date');
  ctx.isDebugDate = Boolean(forcedDate && /^\d{4}-\d{2}-\d{2}$/.test(forcedDate));
  ctx.date = ctx.isDebugDate ? forcedDate : currentPuzzleDate();
  ctx.number = puzzleNumber(ctx.date);

  let puzzles;
  try {
    const [artistsRes, puzzlesRes] = await Promise.all([fetch(ARTISTS_URL), fetch(PUZZLES_URL, { cache: 'no-cache' })]); // revalidate: new days get added
    if (!artistsRes.ok || !puzzlesRes.ok) throw new Error('HTTP error');
    ctx.artists = await artistsRes.json();
    puzzles = (await puzzlesRes.json()).puzzles || {};
  } catch (err) {
    console.error(err);
    showMessage('Offline', 'Refresh to try again');
    return;
  }

  // Local only: debug puzzles for every finished singer (scripts/build_debug.py), picked
  // from a menu in the corner. Their games are never saved, so nothing reaches the stats
  // or an account.
  if (ALLOW_DEBUG_PARAMS) {
    const debug = await fetch(DEBUG_PUZZLES_URL, { cache: 'no-cache' })
      .then((res) => (res.ok ? res.json() : null))
      .catch(() => null);
    if (debug?.puzzles) {
      Object.assign(puzzles, debug.puzzles);
      ctx.scratch = ctx.date in debug.puzzles;
      addDebugPicker(debug.artists || []);
    }
    if (params.has('reset') && !ctx.scratch) store.clearGame(ctx.date);
  }

  ctx.puzzle = puzzles[ctx.date];
  if (!ctx.puzzle) {
    const hint = ALLOW_DEBUG_PARAMS
      ? `?date=${Object.keys(puzzles).sort().join(' · ') || 'none'}`
      : 'Back soon';
    showMessage('No puzzle today', hint);
    return;
  }

  ctx.byId = new Map(ctx.artists.map((a) => [a.id, a]));
  ctx.index = new ArtistIndex(ctx.artists);
  ctx.game = store.loadGame(ctx.date);
  // Each saved game is tagged with the puzzle it was played on. One saved against another
  // puzzle (or before tagging, which started when the Dec 23 2026 puzzle was swapped after
  // people had played it) is thrown away, result and all, so the player starts fresh.
  if (!ctx.scratch && ctx.game.attempts.length && ctx.game.p !== puzzleTag()) {
    if (ctx.game.recorded) store.unrecordResult(ctx.date);
    store.clearGame(ctx.date); // also wipes it from the player's account on the next sync
    ctx.game = store.loadGame(ctx.date);
  }
  ctx.player = new ClipPlayer(CLIP_SECONDS, onPlayerUpdate, onClipEnd);
  $('game').hidden = false; // fields measure their canvas, so show it first
  buildRows();
  if (isOver()) revealAnswer();
  preloadClips();

  wireGame();
  wireDock();
  wireReset();
  render();

  if (!store.hasSeenHelp()) {
    store.markHelpSeen();
    $('help-dialog').showModal();
  }
}

/** Identifies today's puzzle (a slice of its answer hash, which differs for every puzzle). */
function puzzleTag() {
  return ctx.puzzle.h.slice(0, 12);
}

/**
 * Local only: a menu in the corner to play any finished singer's debug puzzle as if it were
 * their day (or go back to the real puzzle for today).
 */
function addDebugPicker(list) {
  if (!list.length) return;
  const select = h('select', { class: 'debug-pick', 'aria-label': 'Debug: play a singer' },
    h('option', { value: '', text: 'Debug: today\'s puzzle' }),
    list.map((a) => h('option', { value: a.day, text: a.name })));
  select.value = list.some((a) => a.day === ctx.date) ? ctx.date : '';
  select.addEventListener('change', () => {
    const url = new URL(location.href);
    url.search = select.value ? `?date=${select.value}` : '';
    location.href = url.href;
  });
  document.body.append(select);
}

function showMessage(title, detail) {
  const box = $('message');
  box.replaceChildren(h('h2', { text: title }), detail ? h('p', { text: detail }) : '');
  box.hidden = false;
}

/** Downloads every unlocked clip plus the next one, so the next clip plays instantly. */
function preloadClips() {
  const upTo = Math.min(unlockedCount() + 1, MAX_ATTEMPTS);
  for (let i = 0; i < upTo; i++) ctx.player.preload(clipUrl(i));
}

// ---------------------------------------------------------------------------
// Actions
// ---------------------------------------------------------------------------

/** Plays (or stops) clip i. Must run inside a tap handler (iOS). */
function playClip(i) {
  if (i >= unlockedCount()) return;
  if (!isOver()) ctx.expanded = i;
  if (ctx.player.playing && ctx.player.key === i) ctx.player.stop();
  else {
    ctx.player.play(clipUrl(i), i);
    ctx.heard.add(i);
  }
  renderRows();
}

/**
 * Records a guess (or skip). The clip's row turns grey with the guess written in it, the next
 * clip takes the next row and plays, and the box is cleared. A first-clip win slams the card in.
 */
function submitAttempt(result, artistId) {
  if (isOver()) return;
  const game = ctx.game;
  game.attempts.push(artistId ? { r: result, id: artistId } : { r: result });
  if (result === 'correct') {
    game.status = 'won';
    ctx.slam = game.attempts.length === 1;
  } else if (game.attempts.length >= MAX_ATTEMPTS) {
    game.status = 'lost';
  }
  ctx.flip = isOver() && !ctx.slam; // every other ending played now: the card turns over
  ctx.fading = isOver(); // set before anything redraws the rows in their finished state

  if (!ctx.scratch) {
    game.p = puzzleTag();
    if (isOver() && !game.recorded) {
      store.recordResult(ctx.date, game.status === 'won', game.attempts.length);
      game.recorded = true;
    }
    store.saveGame(ctx.date, game);
  }
  ctx.player.stop();
  ctx.expanded = null; // the next clip gets the tall row
  $('guess-input').blur();
  clearChoice();
  preloadClips();

  if (isOver()) {
    // fade to black, swap in the result screen, and fade back in (a first-guess slam
    // starts as it fades in, so the card lands just as the screen is clear)
    revealAnswer();
    fadeThroughBlack(() => {
      ctx.fading = false;
      render();
    });
    return;
  }
  // Called from the tap or key press, so the browser lets the next clip play. It starts a
  // moment later, once the skip/wrong sound has played.
  const next = currentClip();
  ctx.player.playAfter(clipUrl(next), next, NEXT_CLIP_DELAY);
  ctx.heard.add(next);
  renderRows();
}

function onSubmit(event) {
  event.preventDefault();
  if (isOver() || !ctx.chosenArtist) return;
  const id = ctx.chosenArtist.id;
  const right = isCorrect(ctx.puzzle, ctx.date, id);
  if (!right) sfx.wrong();
  else if (ctx.game.attempts.length > 0) sfx.correct(); // right on clips 2-5 (a first-clip win has only its thunder)
  submitAttempt(right ? 'correct' : 'wrong', id);
}

// ---------------------------------------------------------------------------
// Motion
// ---------------------------------------------------------------------------

/** A clip played to the end: with a mouse, put the cursor in the guess box. */
function onClipEnd() {
  renderRows();
  if (isOver() || !finePointer.matches) return;
  if (document.activeElement instanceof HTMLInputElement || document.querySelector('dialog[open]')) return;
  $('guess-input').focus({ preventScroll: true });
}

/**
 * After a win on the first clip: the answer card shoots up from the bottom of the screen, speeding up for 0.4 s,
 * and stops dead in its place. On impact: lightning bolts, a white flash and the lightning sound.
 */
function slamCard() {
  const result = $('result');
  const card = result.querySelector('.tcard');
  if (!card) return;
  const impact = () => {
    sfx.lightning();
    flash();
    lightning();
    sparks(card.getBoundingClientRect());
  };
  if (reducedMotion.matches) { // no motion or flashes, just the sound
    impact();
    return;
  }
  result.classList.add('slam');
  window.scrollTo(0, 0);
  const from = Math.max(innerHeight - card.getBoundingClientRect().top, 0);
  card.animate(
    [{ transform: `translateY(${from}px)` }, { transform: 'translateY(0)' }],
    { duration: SLAM_MS, easing: 'cubic-bezier(.32, 0, .67, 0)' }, // accelerating, no slow-down at the end
  ).finished.then(impact, () => {});
}

/**
 * After a loss or a win after the first clip: the card starts face down (a plain back), lower
 * down, and turns over slowly to show the singer while rising into place.
 */
function flipCard() {
  const card = $('result').querySelector('.tcard');
  if (!card || reducedMotion.matches) return;
  $('result').classList.add('flip');
  const back = h('span', { class: 'tcard-back', 'aria-hidden': 'true' });
  card.append(back);
  card.classList.add('flipping'); // replaces the usual entrance (kept on, or that would replay)
  const timing = { duration: FLIP_MS, delay: 150, easing: 'cubic-bezier(.45, 0, .55, 1)', fill: 'backwards' }; // symmetric: edge-on at half time
  card.animate(
    [
      { transform: 'perspective(1200px) translateY(70px) rotateY(180deg)' },
      { transform: 'perspective(1200px) translateY(0) rotateY(0deg)' },
    ],
    timing,
  );
  // the back shows until the card is edge-on, then the front
  back.animate([{ opacity: 1 }, { opacity: 1, offset: 0.5 }, { opacity: 0, offset: 0.5 }, { opacity: 0 }], { ...timing, fill: 'both' })
    .finished.then(() => back.remove(), () => {});
}

/** Fades the screen to black, calls swap() while it's black, fades back in, then calls after(). */
function fadeThroughBlack(swap, after = null) {
  const veil = h('div', { class: 'veil', 'aria-hidden': 'true' });
  document.body.append(veil);
  veil.animate([{ opacity: 0 }, { opacity: 1 }], { duration: FADE_OUT_MS, easing: 'ease-in', fill: 'forwards' })
    .finished.then(() => {
      swap();
      return veil.animate([{ opacity: 1 }, { opacity: 0 }], { duration: FADE_IN_MS, easing: 'ease-out', fill: 'forwards' }).finished;
    })
    .then(() => after?.(), () => {})
    .finally(() => veil.remove());
}

function revealAnswer() {
  if (ctx.answer !== undefined) return;
  const last = ctx.game.attempts.at(-1);
  ctx.answer = last?.r === 'correct' && ctx.byId.get(last.id)
    ? ctx.byId.get(last.id)
    : findAnswer(ctx.puzzle, ctx.date, ctx.artists);
  ctx.titles = ctx.answer ? decryptTitles(ctx.puzzle, ctx.date, ctx.answer.id) : null;
  ctx.photo = ctx.answer ? decryptPhoto(ctx.puzzle, ctx.date, ctx.answer.id) : null;
}

function shareText() {
  const squares = Array.from({ length: MAX_ATTEMPTS }, (_, i) => SQUARES[ctx.game.attempts[i]?.r || 'unused']);
  return `${GAME_NAME} #${ctx.number}\n${squares.join('')}`;
}

async function copyToClipboard(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    // navigator.clipboard needs https/localhost; fall back for plain-http testing.
    const area = h('textarea', { readonly: true, style: 'position:fixed;opacity:0' });
    area.value = text;
    document.body.append(area);
    area.select();
    let ok = false;
    try { ok = document.execCommand('copy'); } catch { /* ignore */ }
    area.remove();
    return ok;
  }
}

/** Copies the result. The Share button itself turns grey and says "Copied" for a moment. */
async function share(event) {
  const btn = event?.currentTarget;
  const ok = await copyToClipboard(shareText());
  $('announce').textContent = ok ? 'Copied' : 'Copy failed'; // for screen readers
  if (!btn) return;
  clearTimeout(btn.copiedTimer);
  btn.textContent = ok ? 'Copied' : 'Copy failed';
  btn.classList.add('copied');
  btn.copiedTimer = setTimeout(() => {
    btn.textContent = 'Share';
    btn.classList.remove('copied');
    $('announce').textContent = '';
  }, 2000);
}

// ---------------------------------------------------------------------------
// Autocomplete
// ---------------------------------------------------------------------------

function updateSuggestions() {
  const query = $('guess-input').value;
  const guessed = new Set(ctx.game.attempts.map((a) => a.id).filter(Boolean));
  ctx.results = ctx.index.search(query, { exclude: guessed, limit: MAX_SUGGESTIONS });
  ctx.active = ctx.results.length ? 0 : -1;
  renderSuggestions(query.trim() !== '');
}

function renderSuggestions(open) {
  const list = $('suggestions');
  const input = $('guess-input');
  if (!open) {
    list.hidden = true;
    input.setAttribute('aria-expanded', 'false');
    input.removeAttribute('aria-activedescendant');
    return;
  }
  const items = ctx.results.map((artist, i) =>
    h('li', {
      id: `option-${i}`,
      role: 'option',
      class: `option${i === ctx.active ? ' active' : ''}`,
      'aria-selected': String(i === ctx.active),
      onmousedown: (e) => e.preventDefault(), // keep focus in the input
      onclick: () => choose(artist),
    },
    h('span', { class: 'option-name', text: artist.name }),
    artist.bands?.length ? h('span', { class: 'option-bands', text: artist.bands.join(', ') }) : null));
  list.replaceChildren(...(items.length ? items : [h('li', { class: 'no-results', text: 'No match' })]));
  list.hidden = false;
  input.setAttribute('aria-expanded', 'true');
  if (ctx.active >= 0) {
    input.setAttribute('aria-activedescendant', `option-${ctx.active}`);
    $(`option-${ctx.active}`).scrollIntoView({ block: 'nearest' });
  } else {
    input.removeAttribute('aria-activedescendant');
  }
}

function choose(artist) {
  ctx.chosenArtist = artist;
  const input = $('guess-input');
  input.value = artist.name;
  input.classList.add('chosen');
  sfx.select();
  renderSuggestions(false);
  if (!finePointer.matches) input.blur(); // drop the mobile keyboard so Guess is visible
  updateFormButtons();
}

function clearChoice() {
  ctx.chosenArtist = null;
  const input = $('guess-input');
  input.value = '';
  input.classList.remove('chosen');
  renderSuggestions(false);
  updateFormButtons();
}

function onInputKey(event) {
  const open = !$('suggestions').hidden;
  if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
    if (!open || !ctx.results.length) return;
    event.preventDefault();
    const step = event.key === 'ArrowDown' ? 1 : -1;
    ctx.active = (ctx.active + step + ctx.results.length) % ctx.results.length;
    renderSuggestions(true);
  } else if (event.key === 'Enter') {
    if (open && ctx.active >= 0) {
      event.preventDefault();
      choose(ctx.results[ctx.active]);
    } else if (!ctx.chosenArtist) {
      event.preventDefault(); // guesses must come from the list
    }
  } else if (event.key === 'Escape') {
    renderSuggestions(false);
  }
}

// ---------------------------------------------------------------------------
// Rendering
// ---------------------------------------------------------------------------

function render() {
  const over = isOver();
  document.body.classList.toggle('playing', !over);
  $('guess-form').hidden = over;
  $('result').hidden = !over;
  renderRows();
  if (over && !ctx.resultShown) {
    ctx.resultShown = true;
    window.scrollTo(0, 0);
    renderResult();
    if (ctx.slam) slamCard();
    else if (ctx.flip) flipCard();
  }
  if (!over) updateFormButtons();
}

const PLAY_ICONS = '<svg class="icon-play" viewBox="0 0 24 24"><path d="M8 5.5v13l10.5-6.5z"/></svg>'
  + '<svg class="icon-stop" viewBox="0 0 24 24"><rect x="6.5" y="6.5" width="11" height="11" rx="1"/></svg>';

/** The column of five clip rows (built once; renderRows updates them). */
function buildRows() {
  const list = $('rows');
  ctx.rows = Array.from({ length: MAX_ATTEMPTS }, (_, i) => {
    const canvas = h('canvas');
    const text = h('span', { class: 'row-text' });
    const side = h('span', { class: 'row-side' });
    const time = h('span', { class: 'row-time', text: '0:00' });
    const play = h('span', { class: 'row-play', 'aria-hidden': 'true' });
    play.innerHTML = PLAY_ICONS;
    const btn = h('button', { type: 'button', class: 'row-btn', onclick: () => playClip(i) },
      h('span', { class: 'row-wave', 'aria-hidden': 'true' }, canvas),
      h('span', { class: 'row-head' }, h('span', { class: 'row-num', text: String(i + 1) }), text, side, time, play));
    const box = h('div', { class: 'row empty' }, btn);
    // under the clip on the results screen: "Song - Artist", then the guess
    const title = h('p', { class: 'row-title' });
    const guess = h('p', { class: 'row-guess' });
    const item = h('li', { class: 'row-item', style: `--c:${clipColor(i)}` }, box, h('div', { class: 'row-caption' }, title, guess));
    list.append(item);
    return { item, box, btn, text, side, time, title, guess, wave: new SmoothWave(canvas), active: false };
  });
}

function loadPeaks(i) {
  if (ctx.peaks[i]) return;
  ctx.peaks[i] = 'loading';
  ctx.player.waveform(clipUrl(i), WAVE_RESOLUTION).then((peaks) => {
    ctx.peaks[i] = peaks || new Array(WAVE_RESOLUTION).fill(0.3);
    ctx.rows[i].wave.setPeaks(ctx.peaks[i]);
  });
}

const nameOf = (attempt) => (attempt.r === 'skip' ? 'Skipped' : ctx.byId.get(attempt.id)?.name || 'Unknown');

/** Puts each row in its state: current / past / empty while playing, done at the end. */
function renderRows() {
  if (!ctx.rows.length || ctx.fading) return;
  const { attempts } = ctx.game;
  const done = isOver();
  const shown = attempts.length;
  const current = done ? -1 : shown;
  // the tall row: the clip tapped last, or else the one being guessed
  const open = done ? -1 : ctx.expanded !== null && ctx.expanded <= current ? ctx.expanded : current;
  ctx.rows.forEach((row, i) => {
    const a = i < shown ? attempts[i] : null;
    const state = done ? 'done' : a ? 'past' : i === current ? 'current' : 'empty';
    const playing = ctx.player.key === i;
    const invite = state === 'current' && !playing && !ctx.heard.has(i);
    const cls = ['row', state, i === open && 'open', a?.r, playing && 'playing', invite && 'invite'].filter(Boolean).join(' ');
    if (row.box.className !== cls) row.box.className = cls;

    // While playing, a clip only ever shows the guess made on it. At the end, the song and
    // the guess go underneath instead.
    const guessText = !a ? '' : a.r === 'skip' ? 'Skipped' : `Guess: ${nameOf(a)}`;
    const text = state === 'past' ? guessText : '';
    const side = '';
    row.text.textContent = text;
    row.side.textContent = side;
    if (state === 'done') {
      const song = ctx.titles?.[i] || `Clip ${i + 1}`;
      row.title.textContent = ctx.answer ? `${song} - ${ctx.answer.name}` : song;
      row.guess.textContent = guessText;
    }
    row.btn.disabled = state === 'empty';
    row.btn.setAttribute('aria-label', state === 'empty'
      ? `Clip ${i + 1} (locked)`
      : `${playing ? 'Stop' : 'Play'} clip ${i + 1}${text ? ` (${text})` : ''}${state === 'done' ? `: ${row.title.textContent}` : ''}`);
    if (state !== 'empty') loadPeaks(i);
    row.wave.setStyle(state === 'past'
      ? { color: GREY, played: '#d6d6d6', faint: 0.55 }
      : { color: clipColor(i), played: null, faint: 0.4 });
  });
  const color = clipColor(currentClip());
  $('game').style.setProperty('--clip', color);
}

/** Called by the player on every animation frame while playing (and once when it stops). */
function onPlayerUpdate({ key, time, progress }) {
  ctx.rows.forEach((row, i) => {
    const active = key === i;
    if (!active && !row.active) return;
    row.active = active;
    row.wave.setProgress(active ? progress : 0, active);
    row.time.textContent = formatTime(active ? time : 0);
  });
  if (key !== ctx.lastKey) { // started or stopped: update the rows' classes
    ctx.lastKey = key;
    renderRows();
  }
}

function updateFormButtons() {
  $('submit-btn').disabled = !ctx.chosenArtist;
  $('clear-btn').hidden = !$('guess-input').value;
  const remaining = MAX_ATTEMPTS - ctx.game.attempts.length;
  $('skip-btn').textContent = remaining === 1 ? 'Reveal' : 'Skip';
}

/**
 * The answer as a card: a flat grey card holding a 3:4 black and white photo, with the name
 * under it and the photo credit (if any) on the right.
 */
function artistCard(name, photo, credit = null) {
  const initials = name.split(/\s+/).map((w) => w[0]).join('').slice(0, 3);
  return h('figure', { class: 'tcard' },
    h('div', { class: 'tcard-photo' },
      photo?.src
        ? h('img', { src: photo.src, alt: name, decoding: 'async' })
        : h('span', { class: 'tcard-blank', 'aria-hidden': 'true', text: initials })),
    h('figcaption', { class: 'tcard-name' }, h('h2', { text: name }), credit));
}

function renderResult() {
  const { attempts } = ctx.game;
  const answer = ctx.answer;
  const results = Array.from({ length: MAX_ATTEMPTS }, (_, i) => attempts[i]?.r || 'unused');
  // flat squares, one per clip, matching the shared text
  const tiles = h('div', { class: 'tiles', role: 'img', 'aria-label': shareText().split('\n')[1] },
    results.map((r) => h('span', { class: `tile ${r}` })));
  const sub = answer?.bands?.join(', ') || ''; // their bands, if any
  const used = attempts.length;
  const headline = ctx.game.status !== 'won' ? 'Not this time...'
    : ['First guess!', 'Got it in two!', 'Got it in three!'][used - 1] || 'You got it!';

  // Two screens. The first: the card dead centre in the window below the header, the headline
  // centred between the header and the card, and an arrow at the bottom, which leads down to
  // the second: the clips, Share and the countdown.
  const toClips = h('button', {
    type: 'button', class: 'to-results', 'aria-label': 'Clips and results',
    onclick: () => {
      const top = $('result-more').getBoundingClientRect().top + scrollY - document.querySelector('.topbar').offsetHeight - 14;
      window.scrollTo({ top, behavior: reducedMotion.matches ? 'auto' : 'smooth' });
    },
  });
  toClips.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6.5 9.5l5.5 5.5 5.5-5.5"/></svg>';

  $('result').replaceChildren(
    h('div', { class: 'answer' },
      h('div', { class: 'answer-top' }, h('p', { class: 'answer-head', text: headline })),
      artistCard(answer?.name || 'Unknown', ctx.photo,
        ctx.photo?.author && h('p', { class: 'photo-credit' },
          'Photo: ',
          h('a', { href: ctx.photo.page, target: '_blank', rel: 'noopener', text: ctx.photo.author }),
          ctx.photo.license ? ` · ${ctx.photo.license}` : '')),
      h('div', { class: 'answer-bottom' },
        h('div', { class: 'answer-notes' }, sub && h('p', { class: 'answer-sub', text: sub })),
        toClips)),
    h('div', { class: 'result-more', id: 'result-more' },
      $('rows'), // the five clips move under the answer
      h('div', { class: 'share-row card' },
        tiles,
        h('button', { type: 'button', class: 'btn primary', text: 'Share', onclick: share })),
      ctx.isDebugDate
        ? h('p', { class: 'next-note', text: 'Test date' })
        : h('div', { class: 'next card' },
          h('span', { class: 'label', text: 'Next voice' }),
          h('span', { class: 'countdown', id: 'countdown', role: 'timer' }))),
  );
  startCountdown();
  fitAnswer();
}

/**
 * Sizes the two result screens to the window (style.css uses --answer-top and --header-h
 * with 100svh, which doesn't change as a phone's address bar slides away).
 */
function fitAnswer() {
  const result = $('result');
  if (!result.querySelector('.answer')) return;
  // where the answer would start on the page: the top of the result, which it opens (its
  // own position is shifted by the margin set from this). Offsets ignore transforms.
  let top = 0;
  for (let el = result; el; el = el.offsetParent) top += el.offsetTop;
  const root = document.documentElement.style;
  root.setProperty('--answer-top', `${top}px`);
  root.setProperty('--header-h', `${document.querySelector('.topbar').offsetHeight}px`);
}
addEventListener('resize', fitAnswer);

function startCountdown() {
  clearTimeout(ctx.countdownTimer);
  if (ctx.isDebugDate) return;
  const target = nextResetTime(ctx.date);
  const tick = () => {
    clearTimeout(ctx.countdownTimer);
    const left = target - Date.now();
    if (left <= 0) {
      location.reload();
      return;
    }
    const s = Math.floor(left / 1000);
    const pad = (n) => String(n).padStart(2, '0');
    const node = $('countdown');
    if (!node) return;
    const text = `${pad(Math.floor(s / 3600))}:${pad(Math.floor(s / 60) % 60)}:${pad(s % 60)}`;
    if (!node.childElementCount) {
      node.append(...[...text].map((ch) => (ch === ':' ? h('span', { class: 'colon', text: ':' }) : h('span', { class: 'slot swap' }))));
    }
    node.setAttribute('aria-label', text);
    [...node.children].forEach((el, i) => { if (el.classList.contains('slot')) swapText(el, text[i]); });
    // Wake just after the next whole-second change, so the display steps exactly one second per tick.
    // (A plain 1000 ms interval drifts against the clock and now and then skips or repeats a second.)
    ctx.countdownTimer = setTimeout(tick, (left % 1000) + 20);
  };
  tick();
  if (!ctx.countdownWired) { // background tabs throttle timers: catch up as soon as the tab is visible
    ctx.countdownWired = true;
    document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible' && $('countdown')) tick(); });
  }
}

function renderStats() {
  const s = store.loadStats();
  const streak = store.currentStreak(s, ctx.number);
  const winPct = s.played ? Math.round((s.wins / s.played) * 100) : 0;
  const max = Math.max(1, ...s.dist);
  const todayWin = ctx.game?.status === 'won' ? ctx.game.attempts.length : 0;
  const stat = (value, label) => h('div', { class: 'stat' },
    h('div', { class: 'stat-value', text: String(value) }),
    h('div', { class: 'stat-label', text: label }));

  $('stats-body').replaceChildren(
    h('div', { class: 'stat-grid' },
      stat(s.played, 'Played'), stat(winPct, 'Win %'), stat(streak, 'Streak'), stat(s.maxStreak, 'Best')),
    h('div', { class: 'dist', role: 'img', 'aria-label': `Wins by clip: ${s.dist.join(', ')}` },
      ...s.dist.map((count, i) => {
        const today = todayWin === i + 1;
        return h('div', { class: `dist-row${today ? ' today' : ''}`, style: `--c:${clipColor(i)}` },
          h('span', { text: String(i + 1) }),
          h('span', { class: 'bar' }, h('span', { class: 'bar-fill', style: `width:${(count / max) * 100}%` })),
          h('span', { class: 'count', text: String(count) }));
      })),
    ctx.game && isOver()
      ? h('div', { class: 'stats-share' }, h('button', { type: 'button', class: 'btn primary', text: 'Share', onclick: share }))
      : '',
    accountsEnabled && !ctx.account?.user
      ? h('div', { class: 'stats-account' },
        h('span', { text: 'Save your streak' }),
        h('button', {
          type: 'button', class: 'btn secondary', text: 'Sign in',
          onclick: () => { $('stats-dialog').close(); $('account-dialog').showModal(); },
        }))
      : '',
  );
}

// ---------------------------------------------------------------------------
// Wiring
// ---------------------------------------------------------------------------

function wireDialogs() {
  const helpWave = new SmoothWave($('help-wave'));
  helpWave.setStyle({ color: CLIP_COLORS[0], faint: 0.4 });
  helpWave.setPeaks(Array.from({ length: 90 }, (_, i) => 0.2 + 0.75 * Math.abs(Math.sin(i * 0.25) * Math.sin(i * 0.06 + 1))));
  helpWave.setProgress(0.45, false);
  $('help-btn').addEventListener('click', () => $('help-dialog').showModal());
  $('stats-btn').addEventListener('click', () => {
    renderStats();
    $('stats-dialog').showModal();
  });
  // Close when tapping the backdrop.
  document.querySelectorAll('dialog').forEach((d) =>
    d.addEventListener('click', (e) => { if (e.target === d) d.close(); }));
}

/** TEMPORARY (config SHOW_RESET_BUTTON): replay today's puzzle from clip 1. Tap twice to confirm. */
function wireReset() {
  if (!SHOW_RESET_BUTTON) return;
  const btn = $('reset-btn');
  btn.hidden = false;
  let armed = 0;
  btn.addEventListener('click', () => {
    if (!armed) {
      btn.textContent = 'Sure?';
      armed = setTimeout(() => { armed = 0; btn.textContent = 'Reset'; }, 3000);
      return;
    }
    clearTimeout(armed);
    ctx.player.stop();
    if (!ctx.scratch) {
      store.unrecordResult(ctx.date);
      store.clearGame(ctx.date);
    }
    const url = new URL(location.href);
    url.searchParams.delete('reset');
    location.replace(url); // fresh start: clip 1, no guesses
  });
}

const GOOGLE_G = '<svg viewBox="0 0 48 48" aria-hidden="true"><path fill="#FFC107" d="M43.6 20.5H42V20H24v8h11.3C33.7 32.7 29.2 36 24 36c-6.6 0-12-5.4-12-12s5.4-12 12-12c3.1 0 5.8 1.2 7.9 3.1l5.7-5.7C34 6.1 29.3 4 24 4 12.9 4 4 12.9 4 24s8.9 20 20 20 20-8.9 20-20c0-1.3-.1-2.4-.4-3.5z"/><path fill="#FF3D00" d="M6.3 14.7l6.6 4.8C14.7 15.1 19 12 24 12c3.1 0 5.8 1.2 7.9 3.1l5.7-5.7C34 6.1 29.3 4 24 4 16.3 4 9.7 8.3 6.3 14.7z"/><path fill="#4CAF50" d="M24 44c5.2 0 9.9-2 13.4-5.2l-6.2-5.2C29.2 35.1 26.7 36 24 36c-5.2 0-9.6-3.3-11.3-8l-6.5 5C9.5 39.6 16.2 44 24 44z"/><path fill="#1976D2" d="M43.6 20.5H42V20H24v8h11.3c-.8 2.2-2.2 4.2-4.1 5.6l6.2 5.2C37 39.2 44 34 44 24c0-1.3-.1-2.4-.4-3.5z"/></svg>';

/** Sign in with Google (when FIREBASE_CONFIG is set): header button + account dialog. */
function wireAccount() {
  if (!accountsEnabled) return;
  const btn = $('account-btn');
  btn.hidden = false;
  btn.addEventListener('click', () => $('account-dialog').showModal());
  onAccount((state) => {
    ctx.account = state;
    const user = state.user;
    btn.classList.toggle('signed-in', Boolean(user));
    btn.querySelector('.initial').textContent = user ? [...user.name.trim()][0]?.toUpperCase() || '·' : '';
    btn.classList.toggle('synced', Boolean(user) && state.status === 'synced');
    btn.classList.toggle('syncing', Boolean(user) && state.status === 'syncing');
    btn.classList.toggle('error', Boolean(user) && state.status === 'error');
    btn.setAttribute('aria-label', user ? `Account: ${user.name}` : 'Sign in');
    renderAccount(state);
  });
  // progress made on another device (e.g. today's puzzle finished there): reload to show it
  initAccount({
    onRemoteChange: (days) => {
      if (ctx.date && days.includes(ctx.date) ) location.reload();
    },
  });
}

function renderAccount(state) {
  const body = $('account-body');
  const error = state.error ? h('p', { class: 'account-error', text: state.error }) : '';
  if (state.user) {
    const label = { syncing: 'Syncing…', synced: 'Stats saved to your account', error: 'Not synced yet' }[state.status] || '';
    body.replaceChildren(
      h('p', { class: 'account-name', text: state.user.name }),
      h('p', { class: `account-status ${state.status}`, text: label }),
      h('div', { class: 'account-actions' },
        h('button', { type: 'button', class: 'btn secondary', text: 'Sign out', onclick: () => signOut() })),
      state.status === 'error' ? error : '',
    );
    return;
  }
  const google = h('button', {
    type: 'button', class: 'btn primary google',
    disabled: state.status === 'loading' || (state.status === 'error' && !state.user && state.error.startsWith('Accounts')),
    onclick: () => signIn(), // straight from the tap, or the popup gets blocked
  });
  google.innerHTML = `${GOOGLE_G}<span>Continue with Google</span>`;
  body.replaceChildren(
    h('p', { class: 'account-note', text: 'Sign in to keep your streak and stats, and carry on from any device.' }),
    h('div', { class: 'account-actions' }, google),
    error,
  );
}

/** The guess box is fixed to the bottom; keep it above the phone keyboard. Typing anywhere goes into it. */
function wireDock() {
  const root = document.documentElement.style;
  const fit = () => {
    const vv = window.visualViewport;
    const kb = vv ? Math.max(0, innerHeight - vv.height - vv.offsetTop) : 0;
    root.setProperty('--kb', `${Math.round(kb)}px`);
    root.setProperty('--vvh', `${Math.round(vv ? vv.height : innerHeight)}px`);
  };
  fit();
  addEventListener('resize', fit);
  window.visualViewport?.addEventListener('resize', fit);
  window.visualViewport?.addEventListener('scroll', fit);

  document.addEventListener('keydown', (e) => {
    if (e.key.length !== 1 || e.key === ' ' || e.ctrlKey || e.metaKey || e.altKey) return;
    if (isOver() || document.querySelector('dialog[open]')) return;
    if (document.activeElement instanceof HTMLInputElement) return;
    $('guess-input').focus({ preventScroll: true }); // the key lands in the box
  });
}

function wireGame() {
  const input = $('guess-input');
  input.addEventListener('input', (e) => {
    ctx.chosenArtist = null;
    input.classList.remove('chosen');
    updateFormButtons();
    updateSuggestions();
  });
  input.addEventListener('keydown', onInputKey);
  input.addEventListener('focus', () => {
    if (ctx.chosenArtist) input.select();
    else if (input.value.trim()) updateSuggestions();
  });
  input.addEventListener('blur', () => setTimeout(() => renderSuggestions(false), 150));

  $('clear-btn').addEventListener('click', () => {
    clearChoice();
    input.focus();
  });
  $('guess-form').addEventListener('submit', onSubmit);
  $('skip-btn').addEventListener('click', () => {
    if (isOver()) return;
    sfx.skip();
    submitAttempt('skip');
  });

  // Sounds may only start after a tap or key press: set up audio on the first one.
  document.addEventListener('pointerdown', unlockSound, { capture: true });
  document.addEventListener('keydown', unlockSound, { capture: true });

  // Spacebar toggles playback when not typing.
  document.addEventListener('keydown', (e) => {
    if (e.key === ' ' && document.activeElement === document.body) {
      e.preventDefault();
      playClip(isOver() ? (ctx.player.key ?? 0) : (ctx.expanded ?? currentClip()));
    }
  });

  // Coming back to a finished game after the reset: load the new puzzle.
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible' && !ctx.isDebugDate && isOver() && currentPuzzleDate() !== ctx.date) {
      location.reload();
    }
  });
}

main();
