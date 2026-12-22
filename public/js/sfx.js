// 8-bit sound effects, made on the fly with Web Audio: square/triangle oscillators
// with stepped pitch, and bit-crushed noise. No audio files.
//
// The clips themselves play through an <audio> element (see player.js); these are only
// the interface sounds. Browsers only allow audio after a tap or key press, so the
// context is created on the first one (see unlock()).

const KEY = 'vocle:muted';
let ac = null;
let master = null;
let noiseBuf = null;
let muted = localStorage.getItem(KEY) === '1';

export const isMuted = () => muted;
export function setMuted(on) {
  muted = on;
  try { localStorage.setItem(KEY, on ? '1' : '0'); } catch { /* private mode */ }
}

/** Call from a tap/keypress handler: creates or resumes the audio context. */
export function unlock() {
  if (!ac) {
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return;
    ac = new AC();
    master = ac.createGain();
    master.gain.value = 0.22;
    master.connect(ac.destination);
    // NES-style noise: random values held for several samples (a lower "sample rate") and
    // squeezed to 16 levels (4-bit)
    const len = ac.sampleRate;
    noiseBuf = ac.createBuffer(1, len, ac.sampleRate);
    const d = noiseBuf.getChannelData(0);
    let v = 0;
    for (let i = 0; i < len; i++) {
      if (i % 6 === 0) v = Math.round((Math.random() * 2 - 1) * 8) / 8;
      d[i] = v;
    }
  }
  if (ac.state === 'suspended') ac.resume();
}

function ready() {
  if (muted || !ac || ac.state !== 'running') return false;
  return true;
}

/**
 * One note. `steps` gives an 8-bit arpeggio/slide as a list of frequencies played back to back
 * (pitch jumps instead of gliding).
 */
function tone({ type = 'square', freq = 440, steps = null, at = 0, dur = 0.08, vol = 0.3, slide = null }) {
  const t0 = ac.currentTime + at;
  const osc = ac.createOscillator();
  const g = ac.createGain();
  osc.type = type;
  if (steps) {
    const each = dur / steps.length;
    steps.forEach((f, i) => osc.frequency.setValueAtTime(f, t0 + i * each));
  } else {
    osc.frequency.setValueAtTime(freq, t0);
    if (slide) osc.frequency.exponentialRampToValueAtTime(slide, t0 + dur);
  }
  g.gain.setValueAtTime(0, t0);
  g.gain.linearRampToValueAtTime(vol, t0 + 0.004);
  g.gain.setValueAtTime(vol, t0 + dur * 0.6);
  g.gain.linearRampToValueAtTime(0, t0 + dur);
  osc.connect(g).connect(master);
  osc.start(t0);
  osc.stop(t0 + dur + 0.02);
}

function noise({ at = 0, dur = 0.1, vol = 0.3, cutoff = 4000, sweepTo = null }) {
  const t0 = ac.currentTime + at;
  const src = ac.createBufferSource();
  src.buffer = noiseBuf;
  src.loop = true;
  const f = ac.createBiquadFilter();
  f.type = 'lowpass';
  f.frequency.setValueAtTime(cutoff, t0);
  if (sweepTo) f.frequency.exponentialRampToValueAtTime(sweepTo, t0 + dur);
  const g = ac.createGain();
  g.gain.setValueAtTime(vol, t0);
  g.gain.exponentialRampToValueAtTime(0.001, t0 + dur);
  src.connect(f).connect(g).connect(master);
  src.start(t0, Math.random() * 0.5);
  src.stop(t0 + dur + 0.02);
}

const jitter = (f, amount = 0.08) => f * (1 + (Math.random() * 2 - 1) * amount);

export const sfx = {
  /** typing: a short key click, a slightly different pitch each time */
  key() {
    if (!ready()) return;
    tone({ freq: jitter(1650, 0.12), dur: 0.028, vol: 0.13 });
    noise({ dur: 0.02, vol: 0.06, cutoff: 7000 });
  },
  /** backspace */
  del() {
    if (!ready()) return;
    tone({ freq: jitter(700, 0.05), dur: 0.03, vol: 0.1 });
  },
  /** moving through the suggestion list */
  nav() {
    if (!ready()) return;
    tone({ freq: 1200, dur: 0.02, vol: 0.07 });
  },
  /** picking a suggestion */
  select() {
    if (!ready()) return;
    tone({ steps: [880, 1320], dur: 0.08, vol: 0.14 });
  },
  /** pressing Guess */
  submit() {
    if (!ready()) return;
    tone({ steps: [523, 784], dur: 0.07, vol: 0.14 });
  },
  /** wrong guess: a sad little descending phrase */
  wrong() {
    if (!ready()) return;
    tone({ steps: [494, 466, 440], dur: 0.18, vol: 0.18 });
    tone({ type: 'triangle', freq: 247, at: 0.0, dur: 0.18, vol: 0.12 });
  },
  /** the guess box falling: a classic 8-bit dropping slide */
  fall() {
    if (!ready()) return;
    const steps = [];
    for (let f = 900; f > 140; f *= 0.88) steps.push(f);
    tone({ steps, dur: 0.55, vol: 0.12 });
  },
  /** hitting the floor: crunchy noise burst and a low thump */
  crash() {
    if (!ready()) return;
    noise({ dur: 0.45, vol: 0.5, cutoff: 5000, sweepTo: 300 });
    tone({ type: 'triangle', freq: 110, slide: 35, dur: 0.3, vol: 0.45 });
    tone({ type: 'square', freq: 70, slide: 40, dur: 0.12, vol: 0.12 });
  },
  /** the guess box popping back in */
  pop() {
    if (!ready()) return;
    tone({ steps: [330, 440, 660], dur: 0.09, vol: 0.12 });
  },
  /** skip: two quick falling blips */
  skip() {
    if (!ready()) return;
    tone({ steps: [660, 440], dur: 0.1, vol: 0.12 });
    noise({ dur: 0.12, vol: 0.05, cutoff: 2500, sweepTo: 600 });
  },
  /** the panels swapping places */
  swoosh() {
    if (!ready()) return;
    noise({ dur: 0.22, vol: 0.05, cutoff: 1200, sweepTo: 5000 });
  },
  /** solved: a bright arpeggio and a held top note */
  correct() {
    if (!ready()) return;
    tone({ steps: [523, 659, 784, 1047], dur: 0.28, vol: 0.16 });
    tone({ freq: 1047, at: 0.28, dur: 0.32, vol: 0.14 });
    tone({ type: 'triangle', steps: [262, 330, 392, 523], dur: 0.28, vol: 0.14 });
    tone({ type: 'triangle', freq: 523, at: 0.28, dur: 0.32, vol: 0.12 });
  },
  /** out of clips */
  lose() {
    if (!ready()) return;
    tone({ steps: [392, 370, 349, 330, 311, 294], dur: 0.6, vol: 0.14 });
    tone({ type: 'triangle', freq: 98, at: 0.6, dur: 0.4, vol: 0.2, slide: 60 });
  },
};
