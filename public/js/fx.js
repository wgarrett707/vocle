// Screen effects: square pixel particles on one full-screen canvas (crash puffs,
// typing sparks, win confetti) and a light screen shake. Particles are drawn as
// whole-device-pixel squares so they match the dot-matrix look.

const reduced = matchMedia('(prefers-reduced-motion: reduce)');
let canvas = null;
let g = null;
let dpr = 1;
let parts = [];
let raf = 0;
let last = 0;

function ensure() {
  if (canvas) return;
  canvas = document.createElement('canvas');
  canvas.className = 'fx';
  canvas.setAttribute('aria-hidden', 'true');
  document.body.append(canvas);
  g = canvas.getContext('2d');
  const fit = () => {
    dpr = Math.min(window.devicePixelRatio || 1, 3);
    canvas.width = Math.round(innerWidth * dpr);
    canvas.height = Math.round(innerHeight * dpr);
  };
  fit();
  addEventListener('resize', fit);
}

function frame(now) {
  const dt = Math.min(0.05, (now - last) / 1000 || 0.016);
  last = now;
  g.clearRect(0, 0, canvas.width, canvas.height);
  parts = parts.filter((p) => (p.age += dt) < p.life);
  for (const p of parts) {
    p.vx *= 1 - p.drag * dt;
    p.vy = p.vy * (1 - p.drag * dt) + p.grav * dt;
    p.x += p.vx * dt;
    p.y += p.vy * dt;
    const k = p.age / p.life;
    const size = Math.max(1, Math.round(p.size * dpr * (p.shrink ? 1 - k * 0.6 : 1)));
    g.globalAlpha = Math.max(0, p.alpha * (1 - k * k));
    g.fillStyle = p.color;
    g.fillRect(Math.round(p.x * dpr - size / 2), Math.round(p.y * dpr - size / 2), size, size);
  }
  g.globalAlpha = 1;
  raf = parts.length ? requestAnimationFrame(frame) : 0;
}

function add(list) {
  if (reduced.matches) return;
  ensure();
  parts.push(...list);
  if (!raf) {
    last = performance.now();
    raf = requestAnimationFrame(frame);
  }
}

const rand = (a, b) => a + Math.random() * (b - a);
const pick = (arr) => arr[Math.floor(Math.random() * arr.length)];
const P = (o) => ({ age: 0, drag: 2, grav: 0, alpha: 1, shrink: true, ...o });

/** The explosion where the guess box hits the bottom of the screen. */
export function puff(x, y, { width = 200, color = '#ef4444' } = {}) {
  const list = [];
  // smoke: big soft grey pixels billowing up and out
  for (let i = 0; i < 46; i++) {
    const a = rand(Math.PI * 1.05, Math.PI * 1.95);
    const s = rand(60, 260);
    list.push(P({
      x: x + rand(-width / 2, width / 2), y: y - rand(0, 8),
      vx: Math.cos(a) * s, vy: Math.sin(a) * s,
      size: pick([4, 5, 6, 8]), life: rand(0.5, 1.1), drag: 3.2, grav: -40,
      color: pick(['#d8d8d8', '#9a9a9a', '#6a6a6a', '#f2f2f2']), alpha: rand(0.35, 0.8),
    }));
  }
  // sparks: small bright pixels flung high, falling back with gravity
  for (let i = 0; i < 30; i++) {
    const a = rand(Math.PI * 1.15, Math.PI * 1.85);
    const s = rand(260, 620);
    list.push(P({
      x: x + rand(-width / 3, width / 3), y,
      vx: Math.cos(a) * s, vy: Math.sin(a) * s,
      size: pick([2, 3, 3, 4]), life: rand(0.45, 0.9), drag: 1.2, grav: 1100,
      color: pick([color, color, '#ffd166', '#ffffff', '#f97316']), shrink: false,
    }));
  }
  add(list);
}

/** A few pixels popping off the caret on each key press. */
export function sparks(x, y, color, n = 4) {
  const list = [];
  for (let i = 0; i < n; i++) {
    const a = rand(-Math.PI * 0.95, -Math.PI * 0.05);
    const s = rand(50, 150);
    list.push(P({
      x, y, vx: Math.cos(a) * s, vy: Math.sin(a) * s,
      size: pick([2, 2, 3]), life: rand(0.25, 0.45), drag: 4, grav: 300,
      color: Math.random() < 0.35 ? '#ffffff' : color, shrink: false,
    }));
  }
  add(list);
}

/** Celebration: a fountain of pixels in the clip colours. */
export function confetti(x, y, colors) {
  const list = [];
  for (let i = 0; i < 110; i++) {
    const a = rand(Math.PI * 1.1, Math.PI * 1.9);
    const s = rand(250, 780);
    list.push(P({
      x: x + rand(-40, 40), y, vx: Math.cos(a) * s, vy: Math.sin(a) * s,
      size: pick([3, 4, 4, 5, 6]), life: rand(1.1, 1.9), drag: 1.6, grav: 700,
      color: pick(colors), shrink: false,
    }));
  }
  add(list);
}

/** Light camera shake on an element. */
export function shake(el, strength = 6, duration = 360) {
  if (reduced.matches || !el) return;
  const s = strength;
  el.animate([
    { transform: 'none' },
    { transform: `translate(${-s}px, ${s * 0.6}px)` },
    { transform: `translate(${s * 0.8}px, ${-s * 0.5}px)` },
    { transform: `translate(${-s * 0.5}px, ${s * 0.3}px)` },
    { transform: `translate(${s * 0.3}px, 0)` },
    { transform: 'none' },
  ], { duration, easing: 'ease-out' });
}
