// A clean waveform: the clip's loudness, smoothed and drawn as one soft mirrored shape
// (no dot matrix). The part already played is drawn solid, the rest faint.

/** Gaussian-ish smoothing ([1 4 6 4 1] kernel), one pass: soft edges, details kept. */
function smooth(values) {
  let v = values.slice();
  for (let pass = 0; pass < 1; pass++) {
    const out = new Array(v.length);
    for (let i = 0; i < v.length; i++) {
      let sum = 0;
      let wsum = 0;
      [1, 4, 6, 4, 1].forEach((w, k) => {
        const j = i + k - 2;
        if (j >= 0 && j < v.length) { sum += v[j] * w; wsum += w; }
      });
      out[i] = sum / wsum;
    }
    v = out;
  }
  return v;
}

export class SmoothWave {
  constructor(canvas) {
    this.canvas = canvas;
    this.g = canvas.getContext('2d');
    this.levels = null;
    this.color = '#8a8a8a';
    this.played = null; // colour of the played part (default: this.color)
    this.faint = 0.35; // opacity of the part not yet played
    this.progress = 0;
    this.playing = false;
    this.ro = new ResizeObserver(() => this.draw());
    this.ro.observe(canvas);
  }

  setPeaks(peaks) {
    // The levels come in compressed (loud almost everywhere for a vocal); stretch them back
    // out so the shape has contrast, then soften.
    this.levels = peaks ? smooth(peaks.map((v) => 0.92 * Math.pow(Math.max(0, v), 2.2))) : null;
    this.draw();
  }

  /** { color, played, faint } */
  setStyle(style) {
    Object.assign(this, style);
    this.draw();
  }

  setProgress(progress, playing) {
    this.progress = progress;
    this.playing = playing;
    this.draw();
  }

  draw() {
    const cv = this.canvas;
    const dpr = Math.min(window.devicePixelRatio || 1, 3);
    const w = cv.offsetWidth; // layout size (unaffected by transforms)
    const h = cv.offsetHeight;
    if (!w || !h) return;
    const W = Math.round(w * dpr);
    const H = Math.round(h * dpr);
    if (cv.width !== W || cv.height !== H) { cv.width = W; cv.height = H; }
    const g = this.g;
    g.setTransform(1, 0, 0, 1, 0, 0);
    g.clearRect(0, 0, W, H);
    const mid = H / 2;

    if (!this.levels) { // still loading: a thin line
      g.fillStyle = this.color;
      g.globalAlpha = 0.25;
      g.fillRect(0, Math.round(mid - dpr / 2), W, Math.max(1, Math.round(dpr)));
      g.globalAlpha = 1;
      return;
    }

    const shape = this.path(W, H);
    g.globalAlpha = this.faint;
    g.fillStyle = this.color;
    g.fill(shape);
    g.globalAlpha = 1;

    const px = Math.max(0, Math.min(1, this.progress)) * W;
    if (px > 0) {
      g.save();
      g.beginPath();
      g.rect(0, 0, px, H);
      g.clip();
      g.fillStyle = this.played || this.color;
      g.fill(shape);
      g.restore();
      if (this.playing) { // playhead
        g.fillStyle = '#ffffff';
        g.globalAlpha = 0.9;
        g.fillRect(Math.round(px), 0, Math.max(1, Math.round(dpr)), H);
        g.globalAlpha = 1;
      }
    }
  }

  /** The mirrored outline through the smoothed levels, as curves through the midpoints. */
  path(W, H) {
    const v = this.levels;
    const n = v.length;
    const mid = H / 2;
    const amp = H / 2 - 1;
    const min = Math.max(0.6, H * 0.012); // a hairline even where it's silent
    const xs = v.map((_, i) => (i / (n - 1)) * W);
    const ys = v.map((x) => Math.max(min, x * amp));
    const p = new Path2D();
    p.moveTo(0, mid - ys[0]);
    for (let i = 1; i < n; i++) {
      const cx = (xs[i - 1] + xs[i]) / 2;
      const cy = (ys[i - 1] + ys[i]) / 2;
      p.quadraticCurveTo(xs[i - 1], mid - ys[i - 1], cx, mid - cy);
    }
    p.lineTo(W, mid - ys[n - 1]);
    p.lineTo(W, mid + ys[n - 1]);
    for (let i = n - 1; i > 0; i--) {
      const cx = (xs[i] + xs[i - 1]) / 2;
      const cy = (ys[i] + ys[i - 1]) / 2;
      p.quadraticCurveTo(xs[i], mid + ys[i], cx, mid + cy);
    }
    p.lineTo(0, mid + ys[0]);
    p.closePath();
    return p;
  }

  destroy() {
    this.ro.disconnect();
  }
}
