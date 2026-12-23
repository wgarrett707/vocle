// Clip playback.
//
// Clips are downloaded ahead of time (fetch -> Blob -> object URL) so playback
// starts instantly. Playback itself uses one HTMLAudioElement, and play() is
// always called synchronously from a tap handler, which iOS requires. Once that
// element has played from a tap, iOS lets it play again later too, which
// playAfter() relies on. (An <audio> element also plays with the iPhone's silent
// switch on; Web Audio does not.)

export class ClipPlayer {
  constructor(maxSeconds, onUpdate, onEnd = null) {
    this.maxSeconds = maxSeconds;
    this.onUpdate = onUpdate;
    this.onEnd = onEnd; // called with the clip's key when it plays to the end (not when stopped)
    this.audio = new Audio();
    this.audio.preload = 'auto';
    this.audio.setAttribute('playsinline', '');
    this.pending = new Map(); // url -> Promise
    this.ready = new Map(); // url -> object URL
    this.blobs = new Map(); // url -> Blob
    this.peaks = new Map(); // `${url}|${bars}` -> Promise<number[]>
    this.src = null;
    this.key = null; // which clip is playing (null = stopped)
    this.raf = 0;
    this.delay = 0; // a playAfter() waiting to start
    this.unlocked = false; // has played from a tap, so it may start later without one
    this.tick = this.tick.bind(this);
    this.audio.addEventListener('ended', () => this.finish());
  }

  /** Starts downloading a clip in the background. Safe to call repeatedly. */
  preload(url) {
    if (this.blobs.has(url)) return Promise.resolve(this.blobs.get(url));
    if (this.pending.has(url)) return this.pending.get(url);
    const job = fetch(url)
      .then((res) => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        return res.blob();
      })
      .then((blob) => {
        this.blobs.set(url, blob);
        this.ready.set(url, URL.createObjectURL(blob));
        return blob;
      })
      .catch((err) => {
        console.warn('Clip preload failed:', url, err);
        return null;
      })
      .finally(() => this.pending.delete(url));
    this.pending.set(url, job);
    return job;
  }

  /**
   * Waveform of the first `maxSeconds` of a clip, as `bars` heights between 0 and 1.
   * Decoded with an OfflineAudioContext, which needs no user gesture.
   */
  waveform(url, bars) {
    const cacheKey = `${url}|${bars}`;
    if (!this.peaks.has(cacheKey)) {
      const job = this.preload(url).then(async (blob) => {
        if (!blob) return null;
        const Offline = window.OfflineAudioContext || window.webkitOfflineAudioContext;
        if (!Offline) return null;
        const buffer = await blob.arrayBuffer();
        const audio = await new Promise((resolve, reject) =>
          new Offline(1, 2, 44100).decodeAudioData(buffer, resolve, reject)); // callback form for older Safari
        return computePeaks(audio, bars, this.maxSeconds);
      }).catch((err) => {
        console.warn('Waveform failed:', url, err);
        return null;
      });
      this.peaks.set(cacheKey, job);
    }
    return this.peaks.get(cacheKey);
  }

  /** Must be called directly inside a user gesture (tap/click/keypress). */
  play(url, key) {
    this.stop();
    const src = this.ready.get(url) || url; // not downloaded yet: stream it
    if (this.src !== src) {
      this.audio.src = src;
      this.src = src;
    }
    this.audio.currentTime = 0;
    this.key = key;
    this.unlocked = true;
    const started = this.audio.play();
    if (started) {
      started.catch((err) => {
        console.warn('Playback failed:', err);
        if (this.key === key) this.stop();
      });
    }
    this.raf = requestAnimationFrame(this.tick);
    this.emit(0);
  }

  /**
   * Plays a clip after a short pause (so a sound effect can finish first). Call it from the
   * tap: if the element has never played from one, it starts now instead, as iOS requires.
   */
  playAfter(url, key, ms) {
    if (!this.unlocked) {
      this.play(url, key);
      return;
    }
    this.stop();
    this.delay = setTimeout(() => this.play(url, key), ms);
  }

  stop() {
    clearTimeout(this.delay);
    cancelAnimationFrame(this.raf);
    if (this.key === null) return;
    this.audio.pause();
    this.key = null;
    this.emit(0);
  }

  /** Played to the end: stop, then tell the app. */
  finish() {
    const key = this.key;
    if (key === null) return;
    this.stop();
    this.onEnd?.(key);
  }

  get playing() {
    return this.key !== null;
  }

  tick() {
    if (this.key === null) return;
    const duration = Number.isFinite(this.audio.duration)
      ? Math.min(this.audio.duration, this.maxSeconds)
      : this.maxSeconds;
    const t = this.audio.currentTime;
    if (t >= duration) {
      this.finish();
      return;
    }
    this.emit(t);
    this.raf = requestAnimationFrame(this.tick);
  }

  emit(time) {
    this.onUpdate({ key: this.key, time, progress: Math.min(time / this.maxSeconds, 1) });
  }
}

/** Loudness (RMS) per bar across all channels, scaled so the loudest bar is 1. */
function computePeaks(audio, bars, maxSeconds) {
  const length = Math.min(audio.length, Math.floor(audio.sampleRate * maxSeconds));
  const channels = Array.from({ length: audio.numberOfChannels }, (_, c) => audio.getChannelData(c));
  const size = Math.max(1, Math.floor(length / bars));
  const step = Math.max(1, Math.floor(size / 400)); // ~400 samples per bar is plenty
  const levels = new Array(bars).fill(0);
  for (let b = 0; b < bars; b++) {
    let sum = 0;
    let count = 0;
    for (let i = b * size; i < Math.min((b + 1) * size, length); i += step) {
      for (const data of channels) {
        sum += data[i] * data[i];
        count++;
      }
    }
    levels[b] = count ? Math.sqrt(sum / count) : 0;
  }
  const loudest = Math.max(...levels) || 1;
  return levels.map((v) => (v / loudest) ** 0.8);
}
