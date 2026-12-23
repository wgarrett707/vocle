// Interface sounds, made on the fly with Web Audio: soft sine/triangle notes with gentle
// attacks and fading tails, through a low-pass filter so nothing is sharp. Each is one or
// two notes. The exception is the lightning when the answer card lands after a first-guess
// win: a recording (sounds/lightning.mp3), with a synthesized thunder in case it hasn't loaded.
//
// The clips themselves play through an <audio> element (see player.js). Browsers only allow
// audio after a tap or key press, so the context is created on the first one (unlock()).

let ac = null;
let soft = null; // notes go through this low-pass
let master = null;
let noiseBuf = null;
const recordings = {}; // name -> decoded AudioBuffer, once loaded

const LIGHTNING_SKIP = 0.08; // seconds of near-silence at the start of lightning.mp3
const LIGHTNING_LEVEL = 0.55; // playback volume of the recording (1 = as recorded; 0.55 is about 5 dB down)

function loadRecording(name) {
  fetch(`sounds/${name}.mp3`)
    .then((res) => (res.ok ? res.arrayBuffer() : Promise.reject(new Error(`HTTP ${res.status}`))))
    .then((data) => new Promise((resolve, reject) => ac.decodeAudioData(data, resolve, reject))) // callback form for older Safari
    .then((buf) => { recordings[name] = buf; })
    .catch((err) => console.warn(`Sound ${name} failed to load:`, err));
}

/** Call from a tap/keypress handler: creates or resumes the audio context. */
export function unlock() {
  if (!ac) {
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return;
    ac = new AC();
    master = ac.createGain();
    master.gain.value = 1.07;
    // a limiter at the end, so the loud thunder peaks don't clip
    const limit = ac.createDynamicsCompressor();
    limit.threshold.value = -3;
    limit.knee.value = 0;
    limit.ratio.value = 20;
    limit.attack.value = 0.002;
    limit.release.value = 0.1;
    master.connect(limit).connect(ac.destination);
    soft = ac.createBiquadFilter();
    soft.type = 'lowpass';
    soft.frequency.value = 2600;
    soft.connect(master);
    // two seconds of white noise for the thunder
    noiseBuf = ac.createBuffer(1, ac.sampleRate * 2, ac.sampleRate);
    const d = noiseBuf.getChannelData(0);
    for (let i = 0; i < d.length; i++) d[i] = Math.random() * 2 - 1;
    loadRecording('lightning');
  }
  if (ac.state === 'suspended') ac.resume();
}

const ready = () => Boolean(ac && ac.state === 'running');

/** One soft note: quick fade in, exponential fade out. `bell` adds a quiet octave on top. */
function note(freq, { at = 0, dur = 0.25, vol = 0.1, type = 'sine', bell = false } = {}) {
  const t0 = ac.currentTime + at;
  const g = ac.createGain();
  g.gain.setValueAtTime(0.0001, t0);
  g.gain.exponentialRampToValueAtTime(vol, t0 + 0.012);
  g.gain.exponentialRampToValueAtTime(0.0001, t0 + dur);
  g.connect(soft);
  const voices = bell ? [[freq, 1], [freq * 2, 0.25]] : [[freq, 1]];
  for (const [f, level] of voices) {
    const o = ac.createOscillator();
    o.type = type;
    o.frequency.value = f;
    const lg = ac.createGain();
    lg.gain.value = level;
    o.connect(lg).connect(g);
    o.start(t0);
    o.stop(t0 + dur + 0.05);
  }
}

/** Filtered noise with an attack/decay envelope. */
function noise({ at = 0, dur = 0.5, vol = 0.3, type = 'lowpass', freq = 400, attack = 0.005, sweepTo = null }) {
  const t0 = ac.currentTime + at;
  const src = ac.createBufferSource();
  src.buffer = noiseBuf;
  const f = ac.createBiquadFilter();
  f.type = type;
  f.frequency.setValueAtTime(freq, t0);
  if (sweepTo) f.frequency.exponentialRampToValueAtTime(sweepTo, t0 + dur);
  const g = ac.createGain();
  g.gain.setValueAtTime(0.0001, t0);
  g.gain.exponentialRampToValueAtTime(vol, t0 + attack);
  g.gain.exponentialRampToValueAtTime(0.0001, t0 + dur);
  src.connect(f).connect(g).connect(master);
  src.start(t0, Math.random() * 0.8);
  src.stop(t0 + dur + 0.05);
}

export const sfx = {
  /** picking an artist from the suggestions: one soft tick */
  select() {
    if (!ready()) return;
    note(880, { dur: 0.09, vol: 0.06 });
  },
  /** skip: two soft notes stepping down */
  skip() {
    if (!ready()) return;
    note(587, { dur: 0.12, vol: 0.06 });
    note(440, { at: 0.08, dur: 0.2, vol: 0.06 });
  },
  /** wrong guess: two low, muted notes falling */
  wrong() {
    if (!ready()) return;
    note(311, { type: 'triangle', dur: 0.2, vol: 0.1 });
    note(233, { type: 'triangle', at: 0.11, dur: 0.32, vol: 0.1 });
  },
  /** right answer: two bell notes going up */
  correct() {
    if (!ready()) return;
    note(523, { dur: 0.3, vol: 0.08, bell: true });
    note(784, { at: 0.1, dur: 0.55, vol: 0.08, bell: true });
  },

  /** the answer card landing: the lightning recording */
  lightning() {
    if (!ready()) return;
    const t0 = ac.currentTime;
    if (recordings.lightning) {
      const src = ac.createBufferSource();
      src.buffer = recordings.lightning;
      const g = ac.createGain();
      g.gain.value = LIGHTNING_LEVEL;
      src.connect(g).connect(ac.destination);
      src.start(t0, LIGHTNING_SKIP);
    } else {
      this.thunder();
    }
  },
  /** stand-in while the recording loads: an electric crack, a zap and a short rumble */
  thunder() {
    if (!ready()) return;
    noise({ dur: 0.09, vol: 0.35, type: 'highpass', freq: 2500 }); // crack
    noise({ dur: 0.22, vol: 0.2, type: 'bandpass', freq: 3000, sweepTo: 400 }); // sizzle
    const t0 = ac.currentTime;
    const zap = ac.createOscillator();
    zap.type = 'sawtooth';
    zap.frequency.setValueAtTime(1400, t0);
    zap.frequency.exponentialRampToValueAtTime(70, t0 + 0.16);
    const zg = ac.createGain();
    zg.gain.setValueAtTime(0.06, t0);
    zg.gain.exponentialRampToValueAtTime(0.0001, t0 + 0.18);
    zap.connect(zg).connect(soft);
    zap.start(t0);
    zap.stop(t0 + 0.2);
    noise({ dur: 0.9, vol: 0.55, freq: 160, attack: 0.02 }); // rumble
    noise({ at: 0.12, dur: 0.7, vol: 0.3, freq: 110, attack: 0.08 }); // its roll
  },
};
