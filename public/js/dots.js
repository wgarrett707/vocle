// Dot-matrix renderers. Every visual in the game is a grid of small squares on a
// canvas: brightness and density (ordered Bayer dithering) carry the shading,
// and the dots shimmer a little so the page feels alive.

const BAYER = [0, 8, 2, 10, 12, 4, 14, 6, 3, 11, 1, 9, 15, 7, 13, 5].map((v) => (v + 0.5) / 16);
const bayer = (c, r) => BAYER[(r & 3) * 4 + (c & 3)];

export const HUE = {
  blue: [59, 130, 246], green: [34, 197, 94], magenta: [236, 72, 153], violet: [139, 92, 246],
  teal: [20, 184, 166], amber: [245, 158, 11], orange: [249, 115, 22], red: [239, 68, 68],
  cyan: [34, 211, 238], grey: [138, 138, 138],
};
const WHITE = 'rgb(242,242,242)';
const rgb = (c) => `rgb(${c[0] | 0},${c[1] | 0},${c[2] | 0})`;
const rgba = (c, a) => `rgba(${c[0]},${c[1]},${c[2]},${a})`;
const mix = (a, b, k) => a.map((v, i) => v + (b[i] - v) * k);
export const hexToRgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));

/** A colour that eases toward its target each frame (colour themes crossfade). */
class Tint {
  constructor(c) { this.now = [...c]; this.target = [...c]; }
  set(c) { this.target = [...c]; if (reduced.matches) this.now = [...c]; }
  step() {
    this.now = mix(this.now, this.target, 0.1);
    this.main = rgb(this.now);
    this.core = rgb(mix(this.now, [255, 255, 255], 0.45)); // hottest dots run toward white
  }
}

/** Colour along a multi-stop gradient, k in 0..1. */

const reduced = matchMedia('(prefers-reduced-motion: reduce)');

// ---------------------------------------------------------------------------
// One animation loop for every field on the page.
// ---------------------------------------------------------------------------

const fields = new Set();
let raf = 0;

function frame(now) {
  raf = 0;
  const t = now / 1000;
  for (const f of fields) {
    if (!f.canvas.isConnected) { f.destroy(); continue; }
    if (f.w && f.h) f.draw(t);
  }
  if (fields.size && !document.hidden) raf = requestAnimationFrame(frame);
}
function wake() {
  if (!raf && !document.hidden && fields.size) raf = requestAnimationFrame(frame);
}
document.addEventListener('visibilitychange', wake);

class Field {
  constructor(canvas, { dot = 3, gap = 2 } = {}) {
    this.canvas = canvas;
    this.ctx = canvas.getContext('2d');
    this.dot = dot;
    this.gap = gap;
    this.w = 0;
    this.h = 0;
    this.ro = new ResizeObserver(() => this.resize());
    this.ro.observe(canvas);
    this.resize();
    this.keepSnapped();
    fields.add(this);
    wake();
  }

  resize() {
    let { width: w, height: h } = this.canvas.getBoundingClientRect();
    const ow = this.canvas.offsetWidth;
    const oh = this.canvas.offsetHeight;
    // Mid-animation (a parent scaled by a transform) the box on screen isn't the real size: use the layout size.
    if (Math.abs(w - ow) > 1 || Math.abs(h - oh) > 1) { w = ow; h = oh; }
    if (!w || !h) { this.w = this.h = 0; return; }
    const dpr = Math.min(window.devicePixelRatio || 1, 3);
    if (w === this.w && h === this.h && dpr === this.dpr) return;
    Object.assign(this, { w, h, dpr });
    const W = Math.round(w * dpr);
    const H = Math.round(h * dpr);
    this.canvas.width = W;
    this.canvas.height = H;
    this.lattice(W, H);
    this.onResize?.();
  }

  /** Dots on whole device pixels with one fixed pitch, so spacing never wobbles at 125%/150% zoom. */
  lattice(W, H) {
    const dpr = this.dpr;
    const size = Math.max(1, Math.round(this.dot * dpr));
    const pitch = Math.max(size + 1, Math.round((this.dot + this.gap) * dpr));
    const gap = pitch - size;
    this.cols = Math.max(1, Math.floor((W + gap) / pitch));
    this.rows = Math.max(1, Math.floor((H + gap) / pitch));
    const ox = Math.floor((W - (this.cols * pitch - gap)) / 2);
    const oy = Math.floor((H - (this.rows * pitch - gap)) / 2);
    this.xs = Float32Array.from({ length: this.cols }, (_, c) => ox + c * pitch);
    this.ys = Float32Array.from({ length: this.rows }, (_, r) => oy + r * pitch);
    this.size = size;
    this.pitch = pitch;
    this.seeds = Float32Array.from({ length: this.cols * this.rows }, () => Math.random() * 6.283);
  }

  /** Re-snaps whenever the surrounding layout moves (fonts loading, centring, window resize). */
  keepSnapped() {
    const again = () => requestAnimationFrame(() => this.snapToPixels());
    const ro = new ResizeObserver(again);
    this.snapRo = ro;
    ro.observe(this.canvas.parentElement);
    ro.observe(document.body); // e.g. a scrollbar appearing re-centres the header without resizing it
    document.fonts.ready.then(again);
    again();
  }

  /** Nudges the canvas so its top-left corner sits on a whole device pixel (crisp dots). */
  snapToPixels() {
    const el = this.canvas;
    if (!this.dpr) return;
    el.style.translate = '';
    const r = el.getBoundingClientRect();
    const frac = (v) => { const f = v * this.dpr - Math.round(v * this.dpr); return Math.abs(f) < 0.01 ? 0 : f; };
    const fx = frac(r.left);
    const fy = frac(r.top);
    if (fx || fy) el.style.translate = `${-fx / this.dpr}px ${-fy / this.dpr}px`;
  }

  begin() {
    const c = this.ctx;
    c.setTransform(1, 0, 0, 1, 0, 0);
    c.globalAlpha = 1;
    c.clearRect(0, 0, this.canvas.width, this.canvas.height);
    this.style = null;
  }

  dotAt(c, r, style, a) {
    if (a <= 0.004) return;
    const ctx = this.ctx;
    if (style !== this.style) { ctx.fillStyle = style; this.style = style; }
    ctx.globalAlpha = a > 1 ? 1 : a;
    ctx.fillRect(this.xs[c], this.ys[r], this.size, this.size);
  }

  /** Small per-dot brightness wobble. */
  shimmer(c, r, t, amount = 0.2) {
    if (reduced.matches) return 1;
    return 1 - amount + amount * Math.sin(t * 2.7 + this.seeds[r * this.cols + c] * 3);
  }

  destroy() {
    fields.delete(this);
    this.ro.disconnect();
    this.snapRo?.disconnect();
  }
}

// ---------------------------------------------------------------------------
// Player waveform: mirrored around the centre row, played part in colour.
// ---------------------------------------------------------------------------

export class WaveField extends Field {
  constructor(canvas) {
    super(canvas, { dot: 3, gap: 2 });
    this.peaks = null; // high-res levels 0..1, or null while loading
    this.progress = 0;
    this.playing = false;
    this.loadedAt = 0;
    this.tint = new Tint(HUE.green);
  }

  onResize() {
    this.amp = new Float32Array(this.cols).fill(0.05);
  }

  setColor(c) {
    this.tint.set(c);
  }

  setPeaks(peaks) {
    this.peaks = peaks;
    this.loadedAt = performance.now() / 1000;
  }

  setProgress(progress, playing) {
    this.progress = progress;
    this.playing = playing;
  }

  level(c) {
    const p = this.peaks;
    const a = Math.floor((c / this.cols) * p.length);
    const b = Math.max(a + 1, Math.floor(((c + 1) / this.cols) * p.length));
    let m = 0;
    for (let i = a; i < b && i < p.length; i++) m = Math.max(m, p[i]);
    return m;
  }

  draw(t) {
    this.begin();
    const { cols, rows } = this;
    const mid = (rows - 1) / 2;
    const minAmp = 0.6 / (mid + 0.5);
    const breathe = this.playing || reduced.matches ? 1 : 0.86 + 0.14 * Math.sin(t * 1.3);
    const loading = !this.peaks;
    for (let c = 0; c < cols; c++) {
      const target = loading ? 0.08 + 0.05 * Math.sin(c * 0.33 + t * 1.6) : Math.max(minAmp, this.level(c));
      this.amp[c] += (target - this.amp[c]) * 0.14;
    }
    const head = this.progress * cols;
    this.tint.step();
    const { main, core } = this.tint;

    for (let c = 0; c < cols; c++) {
      const a = this.amp[c];
      const played = this.playing && c < head;
      for (let r = 0; r < rows; r++) {
        const d = Math.abs(r - mid) / (mid + 0.5);
        if (d > a) { this.dotAt(c, r, WHITE, 0.05); continue; }
        const v = 1 - (d / a) * 0.75; // brightest on the centre line
        const lit = v * breathe > bayer(c, r) * 0.9;
        const s = this.shimmer(c, r, t, played ? 0.25 : 0.15);
        if (!lit) this.dotAt(c, r, played ? main : WHITE, played ? 0.18 : 0.07);
        else if (played) this.dotAt(c, r, v > 0.8 ? core : main, (0.5 + 0.5 * v) * s);
        else this.dotAt(c, r, WHITE, (0.2 + 0.3 * v) * s * breathe);
      }
    }

    // glowing leading edge while playing; a sweeping column while loading
    let edge = -1;
    if (this.playing) edge = head;
    else if (loading) edge = ((t * 0.55) % 1.25) * cols;
    if (edge >= 0) {
      for (let c = Math.max(0, Math.floor(edge - 4)); c <= Math.min(cols - 1, Math.floor(edge)); c++) {
        const k = 1 - (edge - c) / 4.5;
        for (let r = 0; r < rows; r++) {
          const d = Math.abs(r - mid) / (mid + 0.5);
          const inside = d <= this.amp[c];
          this.dotAt(c, r, WHITE, (inside ? 0.95 : 0.16) * k * k * this.shimmer(c, r, t, 0.3));
        }
      }
    }
  }
}

// ---------------------------------------------------------------------------
// "Listening": a pixel equalizer rising from the bottom edge of the guess box.
// ---------------------------------------------------------------------------

export class EqField extends Field {
  constructor(canvas) {
    super(canvas, { dot: 2, gap: 1 });
    this.peaks = null;
    this.progress = 0;
    this.playing = false;
    this.tint = new Tint(HUE.green);
  }

  onResize() {
    this.heights = new Float32Array(this.cols);
  }

  setColor(c) {
    this.tint.set(c);
  }

  set(playing, progress, peaks) {
    this.playing = playing;
    this.progress = progress;
    if (peaks) this.peaks = peaks;
  }

  draw(t) {
    const { cols, rows } = this;
    let any = false;
    for (let c = 0; c < cols; c++) {
      let target = 0;
      if (this.playing && this.peaks) {
        const n = this.peaks.length;
        const i = Math.floor(this.progress * n + ((c / cols) - 0.5) * 18);
        const lvl = this.peaks[Math.min(n - 1, Math.max(0, i))] || 0;
        const jitter = reduced.matches ? 1 : 0.55 + 0.45 * Math.abs(Math.sin(t * 7 + this.seeds[c] * 5));
        target = lvl * jitter * rows;
      }
      this.heights[c] += (target - this.heights[c]) * (target > this.heights[c] ? 0.35 : 0.12);
      if (this.heights[c] > 0.05) any = true;
    }
    if (!any && !this.dirty) return;
    this.dirty = any;
    this.begin();
    this.tint.step();
    for (let c = 0; c < cols; c++) {
      const hgt = this.heights[c];
      for (let k = 0; k < rows; k++) {
        const fill = Math.min(1, hgt - k);
        if (fill <= 0) break;
        const top = hgt - k < 1.5;
        this.dotAt(c, rows - 1 - k, top ? this.tint.core : this.tint.main, fill * (top ? 0.95 : 0.7));
      }
    }
  }
}

// ---------------------------------------------------------------------------
// Result: a dithered sphere lit like a moon phase. Full moon = solved on clip 1.
// ---------------------------------------------------------------------------

export class SphereField extends Field {
  constructor(canvas, { lit = 1, hue = HUE.green } = {}) {
    super(canvas, { dot: 3, gap: 2 });
    this.lit = lit;
    this.hue = hue;
    this.hueStyle = rgb(hue);
    this.rimStyle = rgb(mix(hue, [255, 255, 255], 0.45));
    this.born = null;
  }

  draw(t) {
    if (this.born === null) this.born = t;
    this.begin();
    const k = reduced.matches ? 1 : Math.min(1, (t - this.born) / 1.6);
    const ease = 1 - (1 - k) ** 3;
    const f = 0.02 + (this.lit - 0.02) * ease; // lit fraction of the disc
    const phi = Math.acos(2 * f - 1); // 0 = lit from the front (full)
    let L = [Math.sin(phi), -0.22, Math.cos(phi)];
    const n = Math.hypot(...L);
    L = L.map((v) => v / n);

    const { cols, rows } = this;
    const cx = (cols - 1) / 2;
    const cy = (rows - 1) / 2;
    const R = Math.min(cols, rows) / 2 - 2.5;
    const wob = reduced.matches ? 0 : 1;
    for (let r = 0; r < rows; r++) {
      for (let c = 0; c < cols; c++) {
        const x = (c - cx) / R;
        const y = (r - cy) / R;
        const d = Math.hypot(x, y);
        if (d > 1.08) continue;
        const th = Math.atan2(y, x);
        const rr = 1 + wob * (0.022 * Math.sin(5 * th + t * 1.2) + 0.014 * Math.sin(9 * th - t * 1.7));
        if (d > rr) continue;
        const q = d / rr;
        const z = Math.sqrt(Math.max(0, 1 - q * q));
        const lam = Math.max(0, (x / rr) * L[0] + (y / rr) * L[1] + z * L[2]);
        const s = this.shimmer(c, r, t, 0.22);
        const rim = q > 0.9;
        if (lam > bayer(c, r) * 0.95) {
          const style = lam > 0.78 ? WHITE : rim ? this.rimStyle : this.hueStyle;
          this.dotAt(c, r, style, (0.45 + 0.55 * lam) * s * (rim ? 1.2 : 1));
        } else {
          this.dotAt(c, r, rim ? this.hueStyle : WHITE, rim ? 0.16 * s : 0.055);
        }
      }
    }
  }
}

// ---------------------------------------------------------------------------
// Stats: one horizontal bar; fills with a sweeping bright column when shown.
// ---------------------------------------------------------------------------

export class BarField extends Field {
  constructor(canvas, { value = 0, hue = null } = {}) {
    super(canvas, { dot: 3, gap: 2 });
    this.value = value;
    this.style = null;
    this.dotStyle = hue ? rgb(hue) : WHITE;
    this.born = null;
  }

  draw(t) {
    if (this.born === null) this.born = t;
    this.begin();
    const k = reduced.matches ? 1 : Math.min(1, (t - this.born) / 0.7);
    const ease = 1 - (1 - k) ** 3;
    const { cols, rows } = this;
    const fill = this.value * ease * cols;
    for (let c = 0; c < cols; c++) {
      for (let r = 0; r < rows; r++) {
        if (c < fill) {
          const edge = k < 1 && fill - c < 1.5;
          const v = 0.55 + 0.45 * (c / Math.max(1, cols - 1));
          this.dotAt(c, r, edge ? WHITE : this.dotStyle, (edge ? 1 : 0.4 + 0.5 * v) * this.shimmer(c, r, t, 0.18));
        } else {
          this.dotAt(c, r, WHITE, 0.05);
        }
      }
    }
  }
}

// ---------------------------------------------------------------------------
// Result squares: five 5x5 dot tiles, tinted by how each clip went.
// ---------------------------------------------------------------------------

const TILE = { correct: HUE.green, wrong: HUE.red, skip: HUE.grey };

export class TilesField extends Field {
  constructor(canvas, results) {
    super(canvas, { dot: 3, gap: 1 });
    this.results = results; // 'correct' | 'wrong' | 'skip' | 'unused'
  }

  draw(t) {
    this.begin();
    const ctx = this.ctx;
    const n = this.results.length;
    const per = 5; // dots per tile edge
    const avail = this.cols - 2; // keep a cell free at each end for the tile borders
    const step = Math.max(per + 1, Math.floor((avail + 2) / n));
    const start = 1 + Math.max(0, Math.floor((avail - (n * step - (step - per))) / 2));
    const r0 = Math.max(0, Math.floor((this.rows - per) / 2));
    for (let i = 0; i < n; i++) {
      const hue = TILE[this.results[i]];
      const c0 = start + i * step;
      if (hue) {
        const m = Math.round(this.dpr * 2); // tile margin, whole device pixels
        const lw = Math.max(1, Math.round(this.dpr));
        const x0 = this.xs[c0] - m;
        const y0 = this.ys[r0] - m;
        const w = this.xs[c0 + per - 1] + this.size - x0 + m;
        const hh = this.ys[r0 + per - 1] + this.size - y0 + m;
        ctx.globalAlpha = 1;
        ctx.fillStyle = rgba(hue, 0.1);
        ctx.fillRect(x0, y0, w, hh);
        ctx.strokeStyle = rgba(hue, 0.5);
        ctx.lineWidth = lw;
        ctx.strokeRect(x0 + lw / 2, y0 + lw / 2, w - lw, hh - lw);
        this.style = null;
      }
      for (let c = 0; c < per; c++) {
        for (let r = 0; r < per && r0 + r < this.rows; r++) {
          if (!hue) { this.dotAt(c0 + c, r0 + r, WHITE, 0.08); continue; }
          const v = 1 - Math.hypot(c - 1, r - 1) / 6; // light from the top-left
          const lit = v > bayer(c, r) * 0.8;
          this.dotAt(c0 + c, r0 + r, lit && v > 0.75 ? WHITE : rgb(hue), (lit ? 0.85 : 0.3) * this.shimmer(c0 + c, r0 + r, t, 0.2));
        }
      }
    }
  }
}

// ---------------------------------------------------------------------------
// Header mark: a slowly turning dithered cube.
// ---------------------------------------------------------------------------

const CUBE_FACES = [
  [[1, -1, -1], [1, 1, -1], [1, 1, 1], [1, -1, 1]],
  [[-1, -1, 1], [-1, 1, 1], [-1, 1, -1], [-1, -1, -1]],
  [[-1, 1, -1], [-1, 1, 1], [1, 1, 1], [1, 1, -1]],
  [[-1, -1, 1], [-1, -1, -1], [1, -1, -1], [1, -1, 1]],
  [[-1, -1, 1], [1, -1, 1], [1, 1, 1], [-1, 1, 1]],
  [[1, -1, -1], [-1, -1, -1], [-1, 1, -1], [1, 1, -1]],
];

export class CubeField extends Field {
  constructor(canvas) {
    super(canvas, { dot: 2, gap: 1 });
  }

  draw(t) {
    this.begin();
    const a = reduced.matches ? 0.6 : t * 0.45;
    const b = reduced.matches ? 0.5 : t * 0.3 + 0.5;
    const rot = ([x, y, z]) => {
      const x1 = x * Math.cos(a) + z * Math.sin(a);
      const z1 = -x * Math.sin(a) + z * Math.cos(a);
      const y2 = y * Math.cos(b) - z1 * Math.sin(b);
      const z2 = y * Math.sin(b) + z1 * Math.cos(b);
      return [x1 * 0.56, y2 * 0.56, z2 * 0.56];
    };
    const L = [-0.45, -0.6, 0.66];
    const faces = [];
    for (const face of CUBE_FACES) {
      const p = face.map(rot);
      const u = p[1].map((v, i) => v - p[0][i]);
      const w = p[3].map((v, i) => v - p[0][i]);
      const nz = u[0] * w[1] - u[1] * w[0];
      if (nz <= 0) continue; // facing away
      const nx = u[1] * w[2] - u[2] * w[1];
      const ny = u[2] * w[0] - u[0] * w[2];
      const len = Math.hypot(nx, ny, nz);
      faces.push({ p, lam: 0.12 + 0.88 * Math.max(0, (nx * L[0] + ny * L[1] + nz * L[2]) / len) });
    }
    const { cols, rows } = this;
    for (let r = 0; r < rows; r++) {
      for (let c = 0; c < cols; c++) {
        const x = ((c + 0.5) / cols) * 2 - 1;
        const y = ((r + 0.5) / rows) * 2 - 1;
        const f = faces.find(({ p }) => p.every((q, i) => {
          const n = p[(i + 1) % 4];
          return (n[0] - q[0]) * (y - q[1]) - (n[1] - q[1]) * (x - q[0]) >= 0;
        }));
        if (!f) continue;
        const lit = f.lam > bayer(c, r) * 0.9;
        this.dotAt(c, r, WHITE, lit ? 0.35 + 0.65 * f.lam : 0.1);
      }
    }
  }
}

// ---------------------------------------------------------------------------
// Wordmark: text set in Departure Mono at its native 11px, where one font pixel is
// one screen pixel. Each lit font pixel becomes one LED dot on the same 2px-dot /
// 1px-gap lattice as the cube, so the letters sit exactly on the dot grid.
// ---------------------------------------------------------------------------

const FONT_PX = 11; // Departure Mono is drawn on an 11px grid

async function glyphBitmap(text, family) {
  await document.fonts.load(`${FONT_PX}px "${family}"`, text);
  const c = document.createElement('canvas');
  const g = c.getContext('2d', { willReadFrequently: true });
  const font = `${FONT_PX}px "${family}"`;
  g.font = font;
  const advance = g.measureText(text).width / text.length;
  const w = Math.ceil(advance * text.length) + 8;
  const h = FONT_PX * 2 + 8;
  c.width = w;
  c.height = h;
  let best = null;
  for (const dx of [0, 0.5]) {
    for (const dy of [0, 0.5]) { // keep the offset that lands glyph pixels on canvas pixels
      g.clearRect(0, 0, w, h);
      g.font = font;
      g.textBaseline = 'alphabetic';
      g.fillStyle = '#fff';
      g.fillText(text, 4 + dx, FONT_PX + 4 + dy);
      const a = g.getImageData(0, 0, w, h).data;
      let fuzz = 0;
      const on = new Uint8Array(w * h);
      for (let i = 0; i < w * h; i++) {
        const v = a[i * 4 + 3];
        if (v > 24 && v < 232) fuzz++;
        on[i] = v >= 128 ? 1 : 0;
      }
      if (!best || fuzz < best.fuzz) best = { fuzz, on, dx };
    }
  }
  let x0 = w, x1 = -1, y0 = h, y1 = -1;
  for (let y = 0; y < h; y++) {
    for (let x = 0; x < w; x++) {
      if (!best.on[y * w + x]) continue;
      x0 = Math.min(x0, x); x1 = Math.max(x1, x);
      y0 = Math.min(y0, y); y1 = Math.max(y1, y);
    }
  }
  if (x1 < 0) return null;
  const cols = x1 - x0 + 1;
  const rows = y1 - y0 + 1;
  const on = new Uint8Array(cols * rows);
  const letter = new Uint8Array(cols);
  for (let x = 0; x < cols; x++) {
    letter[x] = Math.min(text.length - 1, Math.floor((x + x0 - 4 - best.dx) / advance));
    for (let y = 0; y < rows; y++) on[y * cols + x] = best.on[(y + y0) * w + x + x0];
  }
  return { cols, rows, on, letter };
}

export class WordField extends Field {
  constructor(canvas, text, { family = 'Departure Mono', colors = [] } = {}) {
    super(canvas, { dot: 2, gap: 1 });
    this.colors = colors.map(hexToRgb); // one per letter, shown by a passing light band
    glyphBitmap(text, family).then((bitmap) => {
      this.bitmap = bitmap;
      this.layout();
      wake();
    });
    window.addEventListener('resize', () => this.layout());
  }

  resize() {
    if (this.bitmap) this.layout();
  }

  layout() {
    const b = this.bitmap;
    if (!b) return;
    this.dpr = Math.min(window.devicePixelRatio || 1, 3);
    const pad = 1; // a ring of unlit dots shows the matrix around the letters
    const size = Math.max(1, Math.round(this.dot * this.dpr));
    const pitch = Math.max(size + 1, Math.round((this.dot + this.gap) * this.dpr));
    const W = (b.cols + 2 * pad) * pitch - (pitch - size);
    const H = (b.rows + 2 * pad) * pitch - (pitch - size);
    if (this.canvas.width !== W || this.canvas.height !== H) {
      this.canvas.width = W;
      this.canvas.height = H;
      this.canvas.style.width = `${W / this.dpr}px`;
      this.canvas.style.height = `${H / this.dpr}px`;
    }
    this.w = W / this.dpr;
    this.h = H / this.dpr;
    this.lattice(W, H);
    this.pad = pad;
    this.snapToPixels();
  }

  draw(t) {
    const b = this.bitmap;
    if (!b) return;
    this.begin();
    const { cols, rows, pad } = this;
    const period = 8;
    const band = reduced.matches ? -99 : ((t % period) / period) * (cols + 24) - 12;
    for (let r = 0; r < rows; r++) {
      for (let c = 0; c < cols; c++) {
        const bx = c - pad;
        const by = r - pad;
        const lit = bx >= 0 && by >= 0 && bx < b.cols && by < b.rows && b.on[by * b.cols + bx];
        if (!lit) { this.dotAt(c, r, WHITE, 0.06); continue; }
        const k = Math.max(0, 1 - Math.abs(c - band) / 6);
        const hue = this.colors[b.letter[bx]];
        const style = k > 0.02 && hue ? rgb(mix([242, 242, 242], hue, Math.min(1, k * 1.4))) : WHITE;
        this.dotAt(c, r, style, (0.82 + 0.18 * k) * this.shimmer(c, r, t, 0.12));
      }
    }
  }
}

// ---------------------------------------------------------------------------
// Page backdrop: a barely visible grid and a few loose clouds of pixels. Drawn once.
// ---------------------------------------------------------------------------

export function drawBackdrop(canvas) {
  const paint = () => {
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const w = window.innerWidth;
    const h = window.innerHeight;
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
    const ctx = canvas.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    const cell = 64;
    ctx.fillStyle = 'rgba(255,255,255,0.035)';
    for (let x = ((w / 2) % cell); x < w; x += cell) ctx.fillRect(Math.round(x), 0, 1, h);
    for (let y = 0; y < h; y += cell) ctx.fillRect(0, Math.round(y), w, 1);

    let seed = 7;
    const rand = () => ((seed = (seed * 16807) % 2147483647) / 2147483647);
    const gauss = () => (rand() + rand() + rand() - 1.5) / 1.5;
    const clouds = Math.max(3, Math.round((w * h) / 260000));
    for (let k = 0; k < clouds; k++) {
      const cx = rand() * w;
      const cy = rand() * h;
      const spread = 50 + rand() * 120;
      const count = 25 + Math.floor(rand() * 50);
      for (let i = 0; i < count; i++) {
        const s = rand() < 0.7 ? 2 : 3;
        const x = Math.round((cx + gauss() * spread * 1.6) / 4) * 4;
        const y = Math.round((cy + gauss() * spread) / 4) * 4;
        ctx.fillStyle = `rgba(255,255,255,${(0.05 + rand() * 0.2).toFixed(3)})`;
        ctx.fillRect(x, y, s, s);
      }
    }
  };
  paint();
  let timer = 0;
  window.addEventListener('resize', () => { clearTimeout(timer); timer = setTimeout(paint, 150); });
}
