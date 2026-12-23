// Screen effects for a first-guess win: jagged lightning bolts on a full-screen canvas, a
// white lightning flash over the whole page (both well under half a second), and sparks
// thrown up off the card that fall to the bottom of the screen. All are skipped when the
// system asks for reduced motion.

export const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)');

const rand = (a, b) => a + Math.random() * (b - a);

/** One bolt: a zigzag from (x, y) heading down at a slant, with a short fork or two. */
function bolt(x, y, length, lean) {
  const paths = [];
  const main = [[x, y]];
  let px = x;
  let py = y;
  while (py - y < length) {
    px += rand(-28, 28) + lean * 14;
    py += rand(18, 42);
    main.push([px, py]);
    if (Math.random() < 0.14 && main.length > 2) { // a fork off this point
      const fork = [[px, py]];
      let fx = px;
      let fy = py;
      const dir = Math.random() < 0.5 ? -1 : 1;
      for (let i = 0; i < 3; i++) {
        fx += dir * rand(10, 30);
        fy += rand(14, 30);
        fork.push([fx, fy]);
      }
      paths.push({ points: fork, width: 1.5 });
    }
  }
  paths.push({ points: main, width: 3 });
  return { paths, delay: rand(0, 0.07) };
}

/** Lightning bolts across the screen; they flicker twice and fade, about 0.45 s in all. */
export function lightning(count = 8) {
  if (reducedMotion.matches) return;
  const canvas = document.createElement('canvas');
  canvas.className = 'fx';
  canvas.setAttribute('aria-hidden', 'true');
  document.body.append(canvas);
  const dpr = Math.min(window.devicePixelRatio || 1, 3);
  const w = innerWidth;
  const h = innerHeight;
  canvas.width = Math.round(w * dpr);
  canvas.height = Math.round(h * dpr);
  const g = canvas.getContext('2d');
  g.scale(dpr, dpr);
  g.lineJoin = 'miter';
  g.lineCap = 'square';

  // spread the starts across the top, with every fourth bolt coming in from a side
  const bolts = Array.from({ length: count }, (_, i) => {
    const fromSide = i % 4 === 3;
    const left = i % 8 === 3;
    const x = fromSide ? (left ? 0 : w) : ((i + rand(0.15, 0.85)) / count) * w;
    const y = fromSide ? rand(0.1, 0.6) * h : rand(-20, 0.1 * h);
    const lean = fromSide ? (left ? 1.4 : -1.4) : rand(-0.6, 0.6);
    return bolt(x, y, rand(0.3, 0.65) * h, lean);
  });

  // on, off, back on, then fading out
  const alphaAt = (t) => {
    if (t < 0) return 0;
    if (t < 0.06) return 1;
    if (t < 0.1) return 0.15;
    if (t < 0.2) return 1;
    return Math.max(0, 1 - (t - 0.2) / 0.22);
  };

  const start = performance.now();
  const draw = (now) => {
    const t = (now - start) / 1000;
    g.clearRect(0, 0, w, h);
    g.strokeStyle = '#ffffff';
    for (const b of bolts) {
      const a = alphaAt(t - b.delay);
      if (!a) continue;
      g.globalAlpha = a;
      for (const p of b.paths) {
        g.lineWidth = p.width;
        g.beginPath();
        p.points.forEach(([px, py], i) => (i ? g.lineTo(px, py) : g.moveTo(px, py)));
        g.stroke();
      }
    }
    if (t < 0.5) requestAnimationFrame(draw);
    else canvas.remove();
  };
  requestAnimationFrame(draw);
}

/** A white flash over the whole screen, with one lightning-style flicker. */
export function flash() {
  if (reducedMotion.matches) return;
  const el = document.createElement('div');
  el.className = 'flash';
  el.setAttribute('aria-hidden', 'true');
  document.body.append(el);
  el.animate([
    { opacity: 0.9 },
    { opacity: 0.1, offset: 0.2 },
    { opacity: 0.6, offset: 0.32 },
    { opacity: 0 },
  ], { duration: 380, easing: 'linear' }).finished.then(() => el.remove());
}

/** A full-screen canvas for one effect, scaled for the screen's pixel density. */
function overlay() {
  const canvas = document.createElement('canvas');
  canvas.className = 'fx';
  canvas.setAttribute('aria-hidden', 'true');
  document.body.append(canvas);
  const dpr = Math.min(window.devicePixelRatio || 1, 3);
  canvas.width = Math.round(innerWidth * dpr);
  canvas.height = Math.round(innerHeight * dpr);
  const g = canvas.getContext('2d');
  g.scale(dpr, dpr);
  return { canvas, g, w: innerWidth, h: innerHeight };
}

/**
 * Sparks off the top edge of `rect` (the card, just landed): thrown up and out, then falling
 * under gravity until they leave the bottom of the screen. Drawn as short streaks.
 */
export function sparks(rect, count = 40) {
  if (reducedMotion.matches) return;
  const { canvas, g, w, h } = overlay();
  g.lineCap = 'round';
  const list = Array.from({ length: count }, () => ({
    x: rand(rect.left + 6, rect.right - 6),
    y: rect.top,
    vx: rand(-240, 240),
    vy: rand(-560, -140),
    width: rand(1.2, 2.4),
    color: Math.random() < 0.6 ? '#ffffff' : '#ffe8a3',
  }));
  const GRAVITY = 1500;
  let last = performance.now();
  const start = last;
  const draw = (now) => {
    const dt = Math.max(0, Math.min(0.05, (now - last) / 1000));
    last = now;
    g.clearRect(0, 0, w, h);
    let alive = 0;
    for (const p of list) {
      p.vy += GRAVITY * dt;
      p.x += p.vx * dt;
      p.y += p.vy * dt;
      if (p.y > h + 30) continue;
      alive++;
      g.strokeStyle = p.color;
      g.lineWidth = p.width;
      g.beginPath();
      g.moveTo(p.x, p.y);
      g.lineTo(p.x - p.vx * 0.022, p.y - p.vy * 0.022); // a short tail behind it
      g.stroke();
    }
    if (alive && now - start < 4000) requestAnimationFrame(draw);
    else canvas.remove();
  };
  requestAnimationFrame(draw);
}
