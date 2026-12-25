// Espacio: the session as a small planetary system, in three dimensions.
//
//   the Maestro ...... the nova at the centre, with the same halo as every other nova in the app
//   an open ticket ... a planet. On the inner orbit, lit in cyan: someone is working on it. On the
//                      next one, with a ring that calls: it waits for the person (green when it is
//                      ready, red when it failed or is stuck). Further out, grey: queued or paused.
//                      In the far belt, faint: closed. Violet, wherever it is: its agent is stopped
//                      on a permission.
//   an agent ......... a moon of its ticket, in the colour of its lab; it turns while it works
//   a question ....... a comet on a tilted orbit: amber for a decision the Maestro asks for, violet
//                      for a permission an agent waits on
//   work going on .... a light that travels between the Maestro and the planet
//   an integration ... the planet falls into the nova while its work goes into the project's branch:
//                      it spirals in, faster the closer it gets, stretched by the pull and shedding a
//                      stream of matter that winds onto a disc around the star, and the nova throws
//                      out two jets meanwhile. When it is in, it shows up in the far belt, grey.
//
// The sky and the light of the central star are the house's own: the star field, the nova, its wide
// halo and its burst come from the Nova IA website (espacio/novaia-espacio.js, with its numbers). The bodies,
// the orbits, the names and the hands are orq's, on top.
//
// Canvas 2D and nothing else: a rotation matrix for the camera, a perspective divide and a sort by
// depth. One finger turns the system, two zoom, move and twist it; with a mouse, dragging turns it,
// the wheel zooms towards the cursor and Shift (or the right or middle button) moves it. A tap says
// what a body is and the card that comes up opens it. The key filters: pressing one of its entries
// lights the bodies of that kind and dims the rest. And the clean view leaves the scene alone: no
// names, no hint, and only the buttons to centre it and to bring everything back.

import { h, add, clear, icon, shorten, reducedMotion, NOVA_RAYS, NOVA_STAR } from '../dom.js';
import { S, agentsOf, maestroAgent, canOrder, permissionTickets } from '../state.js';
import { labColor, ticketClass, modelTag, parsePermission } from '../labs.js';
import { agentPill, ticketPill, kindLabel } from '../ui.js';
import { prefs, smoothMotion } from '../prefs.js';
import { novaState, onNova } from '../nova.js';
import { route } from './esquema.js';
import { waitLine } from './ticket.js';
import { campoEstrellas, spriteEstrella, spriteNova, spriteHalo, rng, hexLin, COLORES } from '../espacio/novaia-espacio.js';

const TAU = Math.PI * 2;
const CAM = 1250;                  // how far the eye is from the Maestro, in the units of the scene
const ORBIT = { live: 102, wait: 170, idle: 236, belt: 296 };
const SPEED = { live: 0.05, wait: 0.012, idle: 0.009, belt: 0.004 };      // radians per second
const START = { live: 0.5, wait: 2.3, idle: 4.0, belt: 1.1 };             // where each orbit begins, so a still scene is well spread
const BURST = 2.6;                 // seconds the nova's burst lasts
const FALL_IN = 46;                // the orbit a falling planet tends to, just outside the star's light
const FALL_TAU = 28;               // seconds for it to cover most of the way there: an integration takes minutes
const FALL_W = 0.11;               // its angular speed on the inner working orbit; closer in, faster (Kepler)
const STREAM = 34;                 // points of the stream of matter it sheds
const EDGE = 304;                  // the radius that has to fit on screen
const INK = '#080b10';
const TEXT = '#eaf0f7';
const BRIGHT = '#f4fbff';
const SOFT = '#b6c2d1';
const MUTE = '#8695aa';
const CYAN = '#22d3ee';
const ICE = '#c9f6fd';
// the palette's meanings (style.css), as they are on the dark theme: the space is always night
const VIOLET = '#b49cff';
const AMBER = '#f5b84a';
const GREEN = '#3dd68c';
const RED = '#ff7a7a';
const ORANGE = '#ff9d5c';

// core, body, shadow, glow and size of a planet, by what its ticket is doing; `calls`: it sends out
// rings, because it waits for the person; `cat`: the entry of the key it belongs to
const LOOK = {
  live: { core: '#f4fbff', mid: '#22d3ee', dark: '#07303c', glow: CYAN, ink: CYAN, size: 10, cat: 'live' },
  perm: { core: '#f6f2ff', mid: '#b49cff', dark: '#2a1f5c', glow: VIOLET, ink: VIOLET, size: 10, calls: true, cat: 'perm' },
  ok: { core: '#effff6', mid: '#3dd68c', dark: '#0d3a25', glow: GREEN, ink: GREEN, size: 10, calls: true, cat: 'ok' },
  stuck: { core: '#fff0f0', mid: '#ff7a7a', dark: '#4a1414', glow: RED, ink: RED, size: 10, calls: true, cat: 'bad' },
  fail: { core: '#fbd6d6', mid: '#d45c5c', dark: '#3a1010', glow: RED, ink: RED, size: 9, cat: 'bad' },
  ask: { core: '#fff6e3', mid: '#f5b84a', dark: '#4a3206', glow: AMBER, ink: AMBER, size: 4, cat: 'ask' },
  // integrating: it heats up as it falls into the nova; waiting its turn: amber, tied to the nova by a thread
  merge: { core: '#fff6e8', mid: '#ff9a4a', dark: '#6b1d12', glow: '#ff8a3d', ink: '#ffb066', size: 10, cat: 'merge' },
  mergeq: { core: '#fff3df', mid: '#f2b25a', dark: '#4a2a08', glow: '#f5b84a', ink: '#f5c26b', size: 9, cat: 'merge' },
  quota: { core: '#fff1e6', mid: '#ff9d5c', dark: '#4a2408', glow: null, ink: ORANGE, size: 8, cat: 'idle' },      // held by a quota: queued, in its orange
  idle: { core: '#e3e9f1', mid: '#8695aa', dark: '#1a2331', glow: null, ink: MUTE, size: 8, cat: 'idle' },
  done: { core: '#f4fbff', mid: '#c3cedb', dark: '#3a4658', glow: null, ink: SOFT, size: 4.2, cat: 'idle' },
  gone: { core: '#a9b4c3', mid: '#5d6b7e', dark: '#1a2331', glow: null, ink: MUTE, size: 3.2, cat: 'idle' },
};

// The key, in the order it is shown: what each entry is called and the mark it carries.
const KEY = [['perm', 'Permiso'], ['merge', 'Integrando'], ['live', 'En marcha'], ['ask', 'Preguntas'], ['ok', 'Listos'], ['bad', 'Fallos'], ['idle', 'En cola y cerrados']];
const URGENT = ['perm', 'stuck', 'fail', 'ok', 'mergeq'];      // which look colours an orbit that holds several

const DISPLAY = '"Space Grotesk", "Segoe UI", system-ui, sans-serif';
const BODY = 'Inter, "Segoe UI", system-ui, sans-serif';
const MONO = 'ui-monospace, "SFMono-Regular", Menlo, "Roboto Mono", Consolas, monospace';

const clamp = (x, a, b) => Math.max(a, Math.min(b, x));
const ease = (current, target, dt, rate) => current + (target - current) * (1 - Math.exp(-dt * rate));
const turn = (a) => ((a + Math.PI) % TAU + TAU) % TAU - Math.PI;      // an angle as the short way round
const natural = (a, b) => String(a).localeCompare(String(b), undefined, { numeric: true });

function bandOf(t) {
  if (t.closed) return 'belt';
  const cls = ticketClass(t);
  if (t.needs_human || cls === 'fail' || t.state === 'AWAITING_HUMAN' || t.state === 'ESCALATED') return 'wait';
  return cls === 'live' ? 'live' : 'idle';
}

function lookOf(t, perms) {
  if (t.closed) return t.state === 'DONE' ? 'done' : 'gone';
  if (perms.has(t.id)) return 'perm';      // its agent is stopped until the person answers: that comes first
  if (t.state === 'MERGING') return 'merge';
  if (t.merge_requested) return 'mergeq';
  const cls = ticketClass(t);
  if (cls === 'fail') return 'fail';
  if (t.state === 'AWAITING_HUMAN') return 'ok';
  if (t.needs_human || t.state === 'ESCALATED') return 'stuck';
  if (t.state === 'PAUSED_QUOTA') return 'quota';
  return cls === 'live' ? 'live' : 'idle';
}

/** The same colour, deeper: what the brand's halo is to its cyan, for the colour of another tone. */
function deepen(hex) {
  const n = parseInt(hex.slice(1), 16);
  const rgb = [(n >> 16) & 255, (n >> 8) & 255, n & 255];
  const top = Math.max(...rgb);
  return '#' + rgb.map((c) => Math.round(clamp(top - (top - c) * 1.4, 0, 255) * 0.77).toString(16).padStart(2, '0')).join('');
}

// -- rotations ---------------------------------------------------------------

const mul = (a, b) => [
  a[0] * b[0] + a[1] * b[3] + a[2] * b[6], a[0] * b[1] + a[1] * b[4] + a[2] * b[7], a[0] * b[2] + a[1] * b[5] + a[2] * b[8],
  a[3] * b[0] + a[4] * b[3] + a[5] * b[6], a[3] * b[1] + a[4] * b[4] + a[5] * b[7], a[3] * b[2] + a[4] * b[5] + a[5] * b[8],
  a[6] * b[0] + a[7] * b[3] + a[8] * b[6], a[6] * b[1] + a[7] * b[4] + a[8] * b[7], a[6] * b[2] + a[7] * b[5] + a[8] * b[8],
];
const rotX = (a) => [1, 0, 0, 0, Math.cos(a), -Math.sin(a), 0, Math.sin(a), Math.cos(a)];
const rotY = (a) => [Math.cos(a), 0, Math.sin(a), 0, 1, 0, -Math.sin(a), 0, Math.cos(a)];
const rotZ = (a) => [Math.cos(a), -Math.sin(a), 0, Math.sin(a), Math.cos(a), 0, 0, 0, 1];

/** Back to three unit rows at right angles, after sums that bent them a little. */
function straighten(m) {
  let [a, b, c, d, e, f] = m;
  let n = Math.hypot(a, b, c) || 1;
  a /= n; b /= n; c /= n;
  const dot = a * d + b * e + c * f;
  d -= dot * a; e -= dot * b; f -= dot * c;
  n = Math.hypot(d, e, f) || 1;
  d /= n; e /= n; f /= n;
  return [a, b, c, d, e, f, b * f - c * e, c * d - a * f, a * e - b * d];
}

// -- sprites -----------------------------------------------------------------

const sprites = new Map();

/** A disc of light, as the brand's halo: ice at the heart, the colour around it, nothing at the rim. */
function glow(color) {
  let canvas = sprites.get(color);
  if (canvas) return canvas;
  canvas = document.createElement('canvas');
  canvas.width = canvas.height = 128;
  const g = canvas.getContext('2d');
  const paint = g.createRadialGradient(64, 64, 0, 64, 64, 64);
  paint.addColorStop(0, 'rgba(201, 246, 253, .9)');
  paint.addColorStop(0.18, withAlpha(color, 0.55));
  paint.addColorStop(0.5, withAlpha(color, 0.18));
  paint.addColorStop(1, withAlpha(color, 0));
  g.fillStyle = paint;
  g.fillRect(0, 0, 128, 128);
  sprites.set(color, canvas);
  return canvas;
}

function withAlpha(hex, alpha) {
  const n = parseInt(hex.slice(1), 16);
  return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${alpha})`;
}

// -- the house's light -------------------------------------------------------------

const SKY_FOV = Math.tan((22.5 * Math.PI) / 180) * 2;      // the camera of the Nova IA website: 45 degrees
const SKY_CAM = 24;                                        // ...and where it stands
const SKY_TURN = 0.004;                                    // the whole sky turns, this slowly; nothing twinkles
const pointSprites = new Map();

/** The sprite of a point of light of that colour (linear RGB), one for each colour once rounded. */
function pointSprite(color) {
  const key = color.map((v) => Math.round(v * 8) / 8).join();
  let sprite = pointSprites.get(key);
  if (!sprite) pointSprites.set(key, (sprite = spriteEstrella(32, key.split(',').map(Number))));
  return sprite;
}

let novaLight = null;
const halos = new Map();

/**
 * The wide glow around the nova. Cyan is the brand's own sprite; any other is the same formula
 * (a gaussian 0.55 wide, 0.9 at its heart, soft at the rim) in the colour of what the nova says.
 */
function haloSprite(hex) {
  let sprite = halos.get(hex);
  if (sprite) return sprite;
  if (hex === COLORES.halo) sprite = spriteHalo(256);
  else {
    sprite = document.createElement('canvas');
    sprite.width = sprite.height = 256;
    const g = sprite.getContext('2d');
    const paint = g.createRadialGradient(128, 128, 0, 128, 128, 128);
    for (let i = 0; i <= 16; i++) {
      const r = i / 16;
      const edge = r < 0.75 ? 1 : 1 - ((r - 0.75) / 0.25) ** 2 * (3 - 2 * (r - 0.75) / 0.25);
      paint.addColorStop(r, withAlpha(hex, Math.max(0, Math.exp(-((r / 0.55) ** 2)) * 0.9 * edge)));
    }
    g.fillStyle = paint;
    g.fillRect(0, 0, 256, 256);
  }
  halos.set(hex, sprite);
  return sprite;
}

const RAYS = typeof Path2D === 'function' ? new Path2D(NOVA_RAYS) : null;
const STAR = typeof Path2D === 'function' ? new Path2D(NOVA_STAR) : null;

/** The mark itself, as in the logo: its two stars and its heart, in a box of `size` px. */
function drawNova(g, x, y, size, alpha) {
  if (!STAR) return;
  g.save();
  g.translate(x - size / 2, y - size / 2);
  g.scale(size / 100, size / 100);
  g.save();
  g.globalAlpha = alpha * 0.7;
  g.fillStyle = CYAN;
  g.translate(50, 50);
  g.rotate(Math.PI / 4);
  g.translate(-50, -50);
  g.fill(RAYS);
  g.restore();
  g.globalAlpha = alpha;
  const body = g.createLinearGradient(0, 0, 100, 100);
  body.addColorStop(0, '#ffffff');
  body.addColorStop(0.55, ICE);
  body.addColorStop(1, CYAN);
  g.fillStyle = body;
  g.fill(STAR);
  const heart = g.createRadialGradient(50, 50, 0, 50, 50, 8);
  heart.addColorStop(0, '#ffffff');
  heart.addColorStop(0.45, '#ffffff');
  heart.addColorStop(1, 'rgba(255, 255, 255, 0)');
  g.fillStyle = heart;
  g.beginPath();
  g.arc(50, 50, 8, 0, TAU);
  g.fill();
  g.restore();
}

// -- the screen ----------------------------------------------------------------

export function mount(root, ctx) {
  const canvas = h('canvas', { class: 'space-c', tabIndex: 0, role: 'img', 'aria-label': 'La sesión como un sistema planetario: el Maestro en el centro y los tickets en órbita' });
  const g = canvas.getContext('2d');
  const list = h('ul', { class: 'sr-only' });
  const legend = h('div', { class: 'legend' });
  const peekBox = h('div', { class: 'peek-wrap' });
  const empty = h('div', { class: 'space-empty', hidden: true });
  // What the hands can do depends on what they are: fingers, or a mouse and its wheel.
  const coarse = window.matchMedia('(pointer: coarse)').matches;
  const hint = h('p', { class: 'space-hint', text: coarse
    ? 'Un dedo gira · dos dedos acercan y desplazan · toca un cuerpo'
    : 'Arrastra para girar · la rueda acerca · Mayús y arrastrar desplaza · doble clic centra' });
  const tool = (label, iconName, run) => h('button', { type: 'button', class: 'space-b', 'aria-label': label, title: label, on: { click: run } }, icon(iconName));
  const legendBtn = tool('Leyenda', 'info', toggleLegend);
  const cleanBtn = tool('Vista limpia', 'label', toggleClean);
  const spinBtn = tool('Girar solo', 'orbit', toggleSpin);
  const tools = h('div', { class: 'space-tools' }, tool('Volver a la vista inicial', 'target', recentre), spinBtn, cleanBtn, legendBtn);
  const foot = h('div', { class: 'space-foot' }, hint, peekBox);
  // The heights of what sits over the canvas, kept up to date by an observer: read in every frame, they made the
  // browser lay the page out again each time (half of what a frame cost)
  const over = { foot: 0, tools: 0 };
  const measureOver = () => {
    over.foot = foot.offsetHeight;
    over.tools = tools.offsetHeight;
  };
  const sizeWatch = 'ResizeObserver' in window ? new ResizeObserver(() => { measureOver(); invalidate(); }) : null;
  // a phone (a finger, or the Android app): its smooth pace stops at 60 a second
  const phone = window.matchMedia('(pointer: coarse)').matches || !!window.OrqNative;
  const el = h('div', { class: 'space' }, canvas, empty, tools, legend, foot, list);
  root.append(el);

  const still = reducedMotion();
  let filter = '';                 // the entry of the key that is pressed: its bodies stay lit, the rest dim
  let clean = !!prefs.get('clean');      // the clean view: no names, no hint, and only the buttons it needs
  let spin = !!prefs.get('spin');        // the system turns slowly by itself: only when asked to
  let auto = 0;                    // how far that has turned it, in radians
  let alive = true;
  let W = 0;
  let H = 0;
  let dpr = 1;
  let cx = 0;
  let cy = 0;
  let fit = 1;
  let home = rotX(1);              // the orientation the view starts in and returns to
  let M = home;
  let zoom = 1;
  let panX = 0;
  let panY = 0;
  let returning = false;
  let spinX = 0;                   // what is left of the last drag, in radians per second
  let spinY = 0;
  let T = 0;                       // seconds of scene time
  let phase = 0;                   // where the Maestro's pulse is, in turns
  let flow = novaState().motion === 'off' ? 0 : 1;                    // 1 while the session is live, 0 when nobody is there: the orbits stop
  let raf = 0;
  let last = 0;
  let wait = 0;              // the timer of a slow scene between two frames
  let owed = 0;
  let touched = false;
  let selected = '';
  let toneMix = novaState().tone === 'calm' ? 0 : 1;      // 0 cyan, 1 the colour of what the nova says: the halo turns from one to the other
  let toneHex = deepen(novaState().color);                // ...and that colour, kept while it fades back to cyan
  let burstAt = -1e6;
  // How much the disc and the jets of an integration grow so that they are seen around the nova on any screen:
  // in units of the scene they would hide under its light on a phone. Set at each frame.
  let discScale = 1;
  const fallIn = () => Math.max(FALL_IN, DISC_OUT * discScale * 1.15);
  const pullOf = (body) => clamp((ORBIT.live - body.r) / Math.max(1, ORBIT.live - fallIn()), 0, 1);

  const rot = { live: START.live, wait: START.wait, idle: START.idle, belt: START.belt };
  const bodies = new Map();        // ticket id or decision id -> body
  const pulses = [];
  const lastPulse = new Map();
  const seenAgents = new Set(S.fleet.map((a) => a.id));
  const widths = new Map();
  const sides = new Map();         // where each label sat last, so that it stays there while it can
  let hits = [];                   // what can be tapped, as drawn in the last frame

  // The sky of the Nova IA website: the same stars in the same places (fewer of them on a small screen).
  const small = window.innerWidth * window.innerHeight < 560000;
  const sky = campoEstrellas(small ? 1100 : 1600);
  for (const star of sky) star.sprite = pointSprite(star.color);
  if (!novaLight) novaLight = spriteNova(small ? 384 : 512);

  // The burst of the nova, as on the site: sparks that fly out (most of them in a disc that faces
  // the eye), white, cyan and a few in rose; fewer here, for a phone.
  const sparkRand = rng(99);
  const sparks = Array.from({ length: small ? 240 : 420 }, () => {
    const u = sparkRand() * 2 - 1;
    const th = sparkRand() * TAU;
    const r = Math.sqrt(1 - u * u);
    const z = u * (sparkRand() < 0.55 ? 0.08 : 0.45);
    const n = Math.hypot(r, z) || 1;
    const speed = 5 + Math.pow(sparkRand(), 1.8) * 42;
    const size = 0.12 + Math.pow(sparkRand(), 3) * 0.45;
    const k = sparkRand();
    return { x: Math.cos(th) * r / n, y: Math.sin(th) * r / n, speed, size, sprite: pointSprite(hexLin(k < 0.55 ? COLORES.white : k < 0.9 ? COLORES.accent : COLORES.doubt)) };
  });
  const SHOCKS = [[COLORES.white, 0.018, 1], [COLORES.accent, 0.035, 0.72], [COLORES.doubt, 0.05, 0.5]];

  // The dust of the belt.
  let seed = 7;
  const rand = () => {
    seed = (seed * 16807) % 2147483647;
    return seed / 2147483647;
  };
  const dust = Array.from({ length: 230 }, () => ({ a: rand() * TAU, r: ORBIT.belt + (rand() - 0.5) * (rand() < 0.7 ? 20 : 46), y: (rand() - 0.5) * 9, alpha: 0.16 + rand() * 0.4 }));

  // -- the camera ------------------------------------------------------------

  const P = { x: 0, y: 0, z: 0, k: 1 };

  /** A point of the scene on the screen: `P.x`, `P.y`, its scale `P.k` and how near it is, `P.z`. */
  function project(x, y, z) {
    const px = M[0] * x + M[1] * y + M[2] * z;
    const py = M[3] * x + M[4] * y + M[5] * z;
    const pz = M[6] * x + M[7] * y + M[8] * z;
    const k = fit * zoom * CAM / (CAM - pz);
    P.x = cx + panX + px * k;
    P.y = cy + panY - py * k;
    P.z = pz;
    P.k = k;
    return P;
  }

  function resize() {
    const box = el.getBoundingClientRect();
    if (!box.width || !box.height) return;
    W = box.width;
    H = box.height;
    dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.round(W * dpr);
    canvas.height = Math.round(H * dpr);
    // The system takes the room between the bar on top and the key at the bottom. On a tall screen
    // it is seen standing, a little tilted; on a wide one, lying. Either way its plane leans as much
    // as the room asks, so the orbits use the screen.
    // the key sits under the bar, out of the way of the card a touched body raises at the bottom
    const top = 58 + (legend.hidden ? 0 : legend.offsetHeight + 8);
    const bottom = 26;
    const roomW = W - 12;
    const roomH = Math.max(120, H - top - bottom);
    const tall = roomH > roomW;
    const ratio = tall ? roomW / roomH : roomH / roomW;
    const lean = Math.asin(clamp(ratio * 1.04, 0.42, 0.86));
    const roll = tall ? 1.31 : -0.12;
    const wasHome = M === home;
    home = mul(rotZ(roll), rotX(lean));
    if (wasHome || !touched) M = home;
    // The near side of the belt looks bigger than the far one: measure it as it will be drawn, from
    // home, and put the whole of it in the middle of the room.
    const view = [M, zoom, panX, panY];
    [M, zoom, panX, panY, fit, cx, cy] = [home, 1, 0, 0, 1, 0, 0];
    let [x0, x1, y0, y1] = [0, 0, 0, 0];
    for (let i = 0; i < 72; i++) {
      project(Math.cos(i / 72 * TAU) * EDGE, 0, Math.sin(i / 72 * TAU) * EDGE);
      x0 = Math.min(x0, P.x);
      x1 = Math.max(x1, P.x);
      y0 = Math.min(y0, P.y);
      y1 = Math.max(y1, P.y);
    }
    fit = Math.min(roomW / (x1 - x0), roomH / (y1 - y0));
    cx = W / 2 - (x0 + x1) / 2 * fit;
    cy = top + roomH / 2 - (y0 + y1) / 2 * fit;
    [M, zoom, panX, panY] = view;
    invalidate();
  }

  // -- from the store to the scene -----------------------------------------------

  function sync(first) {
    const groups = { live: [], wait: [], idle: [], belt: [] };
    for (const t of S.tickets) groups[bandOf(t)].push(t);
    const perms = permissionTickets();
    const wanted = new Set();
    for (const band of Object.keys(groups)) {
      const group = groups[band].sort((a, b) => natural(a.id, b.id));
      group.forEach((t, i) => {
        wanted.add(t.id);
        let body = bodies.get(t.id);
        if (!body) {
          body = { key: t.id, type: 'ticket', moons: new Map(), node: rand() * TAU, flash: -1e6, born: first ? -1e6 : T };
          bodies.set(t.id, body);
          body.fresh = true;
        }
        const look = lookOf(t, perms);
        const falling = t.state === 'MERGING';
        if (falling && !body.falling) {
          body.falling = true;
          body.fallT = first ? FALL_TAU * 2 : 0;      // opened while it falls: it is already deep in
          body.fallFrom = null;
        } else if (!falling && body.falling) {
          body.falling = false;
          if (t.closed) {
            // It went in: it shows up in the far belt, grey, as the closed ones are.
            body.r = ORBIT.belt;
            body.ang = rot.belt + (i / group.length) * TAU;
            body.y = 0;
            body.born = T;
          }
        }
        if (!first && body.look && body.look !== 'done' && look === 'done' && !t.merged) body.flash = T;
        // A crowded orbit becomes two, one a little inside the other.
        const lane = group.length > 9 ? (i % 2 ? 13 : -13) : 0;
        Object.assign(body, { ref: t, band, look, slot: (i / group.length) * TAU, wantR: ORBIT[band] + lane, wantY: band === 'wait' ? 16 : 0, wantSize: LOOK[look].size });
        syncMoons(body, first);
      });
    }
    S.decisions.forEach((d, i) => {
      const key = 'D:' + d.id;
      wanted.add(key);
      let body = bodies.get(key);
      if (!body) {
        body = { key, type: 'decision', moons: new Map(), node: 0.9 + i * 2.2, flash: -1e6, born: first ? -1e6 : T, fresh: true };
        bodies.set(key, body);
      }
      Object.assign(body, { ref: d, band: 'comet', look: d.kind === 'permiso' ? 'perm' : 'ask', slot: 0.6 + i * 2.4, wantR: 128 + (i % 3) * 16, wantY: 0, wantSize: 4 });
    });
    for (const key of [...bodies.keys()]) {
      if (!wanted.has(key)) {
        bodies.delete(key);
        if (selected === key || selected.startsWith(key + '/')) select('');
      }
    }
    for (const body of bodies.values()) {
      if (!body.fresh) continue;
      body.fresh = false;
      body.ang = body.type === 'decision' ? body.slot : rot[body.band] + body.slot;
      body.r = first || still ? body.wantR : body.wantR + 60;      // a new one comes in from outside
      body.y = body.wantY;
      body.size = body.wantSize;
    }
    for (const a of S.fleet) seenAgents.add(a.id);
    renderLegend();
    renderList();
    renderEmpty();
    if (selected) renderPeek();
    invalidate();
  }

  // Two orbits of moons at most: the agents working now on the inner one, those that already delivered
  // sharing the outer one, spread around it, the latest MOONS_DONE of them. (One ring per agent made a ticket of many
  // short rounds a pile of grey rings.)
  const MOON_LIVE_R = 15;
  const MOON_DONE_R = 21.5;
  const MOONS_DONE = 8;

  function syncMoons(body, first) {
    const agents = agentsOf(body.ref.id);
    const tops = agents.filter((a) => !a.parent);
    const live = tops.filter((a) => a.live);
    const done = tops.filter((a) => !a.live).slice(-MOONS_DONE);
    const keep = new Set();
    live.forEach((a, i) => {
      keep.add(a.id);
      let moon = body.moons.get(a.id);
      if (!moon) {
        moon = { id: a.id, ang: body.node + (i * TAU) / Math.max(1, live.length), kids: [] };
        body.moons.set(a.id, moon);
        if (!first && !seenAgents.has(a.id)) setTimeout(() => pulse(body.key, 'down', labColor(a.lab), true), 300);
      }
      Object.assign(moon, { ref: a, r: MOON_LIVE_R, kids: agents.filter((k) => k.parent === a.id && k.live) });
    });
    done.forEach((a, i) => {
      keep.add(a.id);
      let moon = body.moons.get(a.id);
      if (!moon) body.moons.set(a.id, (moon = { id: a.id }));
      Object.assign(moon, { ref: a, r: MOON_DONE_R, ang: body.node + 0.7 + (i * TAU) / done.length, kids: [] });
    });
    for (const id of [...body.moons.keys()]) if (!keep.has(id)) body.moons.delete(id);
  }

  // -- lights ----------------------------------------------------------------

  /** A light between the Maestro and a body. `dir`: 'down' (work handed out) or 'up' (work reported). */
  function pulse(key, dir, color, strong) {
    if (!alive || still || document.hidden || !bodies.has(key)) return;
    const now = performance.now();
    if (now - (lastPulse.get(key + dir) || 0) < (strong ? 700 : 400)) return;
    lastPulse.set(key + dir, now);
    if (pulses.length > 14) pulses.shift();
    pulses.push({ key, dir, color, strong, t: 0, dur: strong ? 1.25 : 1.6 });
    invalidate();
  }

  const ambient = setInterval(() => {
    let k = 0;
    for (const body of bodies.values()) {
      if (body.type !== 'ticket') continue;
      const working = [...body.moons.values()].filter((m) => m.ref.live);
      if (!working.length) continue;
      const newest = working.reduce((a, b) => ((b.ref.started || 0) > (a.ref.started || 0) ? b : a));
      setTimeout(() => pulse(body.key, 'up', labColor(newest.ref.lab), false), (k++ % 4) * 430);
    }
  }, 3000);

  function onEvent(ev) {
    if (!ev || ev.agent_id === 'orq') return;
    if (ev.agent_id === 'maestro') {
      if (ev.kind !== 'tool_start') return;
      const text = (ev.summary || '') + ' ' + JSON.stringify((ev.data || {}).input || '').slice(0, 600);
      for (const id of new Set(text.match(/\bT-\d{2,}\b/g) || [])) pulse(id, 'down', S.maestro ? labColor(S.maestro.lab) : CYAN, true);
      return;
    }
    const agent = S.fleet.find((a) => a.id === ev.agent_id);
    if (!agent || !agent.ticket) return;
    if (ev.kind === 'tool_start' || ev.kind === 'text' || ev.kind === 'result' || ev.kind === 'subagent_start' || ev.kind === 'subagent_end') {
      pulse(agent.ticket, 'up', labColor(agent.lab), true);
    }
  }

  // -- time ------------------------------------------------------------------

  function step(dt) {
    const nova = novaState();
    flow = still ? (nova.motion === 'off' ? 0 : 1) : ease(flow, nova.motion === 'off' ? 0 : 1, dt, 2);
    toneMix = still ? (nova.tone === 'calm' ? 0 : 1) : ease(toneMix, nova.tone === 'calm' ? 0 : 1, dt, 2.5);
    if (nova.tone !== 'calm') toneHex = deepen(nova.color);
    // Turning by itself: slowly, about the axis of the system, and not while a hand holds it.
    if (spin && !pointers.size && !returning) auto = turn(auto + dt * flow * 0.045);
    const move = still ? 0 : dt * flow;
    T += still ? 0 : dt;
    phase += still ? 0 : dt * nova.speed / 3.4;
    for (const band of Object.keys(rot)) rot[band] += SPEED[band] * move;
    for (const body of bodies.values()) {
      if (body.falling) {
        // Spiralling in: the orbit shrinks towards FALL_IN and the planet goes round faster the closer it is.
        if (body.fallFrom == null) body.fallFrom = Math.max(fallIn() + 1, body.r || ORBIT.live);
        body.fallT += still ? FALL_TAU * 4 : dt;
        const want = fallIn() + (body.fallFrom - fallIn()) * Math.exp(-body.fallT / FALL_TAU);
        body.r = still ? want : ease(body.r, want, dt, 2.5);
        body.ang += FALL_W * Math.pow(ORBIT.live / Math.max(20, body.r), 1.5) * move;
        body.y = ease(body.y, 0, dt, 1.5);
        body.size = ease(body.size, body.wantSize * 0.85, dt, 3);
        for (const moon of body.moons.values()) if (moon.ref.live) moon.ang += (1.15 - moon.r * 0.012) * move;
        continue;
      }
      if (body.type === 'decision') body.ang += 0.022 * move;
      else body.ang += SPEED[body.band] * move + turn(rot[body.band] + body.slot - body.ang) * (1 - Math.exp(-dt * 1.6));
      body.r = ease(body.r, body.wantR, dt, 1.5);
      body.y = ease(body.y, body.wantY, dt, 1.5);
      body.size = ease(body.size, body.wantSize, dt, 3);
      for (const moon of body.moons.values()) if (moon.ref.live) moon.ang += (1.15 - moon.r * 0.012) * move;
    }
    for (let i = pulses.length - 1; i >= 0; i--) {
      pulses[i].t += dt / pulses[i].dur;
      if (pulses[i].t >= 1) pulses.splice(i, 1);
    }
    // What is left of a drag dies down; a return home runs until it is there.
    if (!pointers.size && (Math.abs(spinX) > 0.02 || Math.abs(spinY) > 0.02)) {
      M = straighten(mul(mul(rotY(spinX * dt), rotX(spinY * dt)), M));
      const drag = Math.exp(-dt * 3.2);
      spinX *= drag;
      spinY *= drag;
    } else if (!pointers.size) {
      spinX = spinY = 0;
    }
    if (returning) {
      const f = still ? 1 : 1 - Math.exp(-dt * 5);
      M = straighten(M.map((v, i) => v + (home[i] - v) * f));
      zoom += (1 - zoom) * f;
      panX += (0 - panX) * f;
      panY += (0 - panY) * f;
      auto += (0 - auto) * f;
      const off = M.reduce((sum, v, i) => sum + Math.abs(v - home[i]), 0) + Math.abs(zoom - 1) + Math.abs(panX) / 100 + Math.abs(panY) / 100 + Math.abs(auto);
      if (off < 0.004) {
        M = home;
        zoom = 1;
        panX = panY = 0;
        auto = 0;
        returning = false;
        touched = false;
      }
    }
  }

  /**
   * How often the scene is worth drawing, in seconds between frames. Smooth (a computer, or a phone on its
   * charger, or whoever asks for it in Sesiones): every refresh of the screen, at most 60 a second on the phone,
   * whose screen may refresh at 120 Hz. Saving (a phone on its battery): a finger on it gets every frame, the
   * rest 30 a second, evenly spaced. Before, it was 10 to 30 everywhere, the computer included, and it
   * looked choppy; with the text set apart a frame costs about half (high-end Android phone: 3.2 ms then, 1.6 to 2 now).
   */
  function pace() {
    if (pointers.size || returning || Math.abs(spinX) > 0.02 || Math.abs(spinY) > 0.02) return 0;
    if (smoothMotion()) return phone ? 1 / 60 : 0;
    return 1 / 30;
  }

  function frame(now) {
    raf = 0;
    if (!alive || document.hidden || !W) return;
    const dt = Math.min(0.1, last ? (now - last) / 1000 : 0.016);
    last = now;
    if (still) {
      step(dt);
      draw();
      if (returning || spin) schedule();      // asked for by hand, even by whoever wants no motion
      return;
    }
    owed += dt;
    const gap = pace();
    if (owed + 0.002 < gap) {
      schedule();
      return;
    }
    step(Math.min(owed, 0.25));
    owed = 0;
    draw();
    // a slow scene sleeps between frames instead of waking at every refresh of the screen only to skip it
    if (gap >= 1 / 12) {
      clearTimeout(wait);
      wait = setTimeout(() => { wait = 0; schedule(); }, Math.max(0, gap * 1000 - 12));
    } else schedule();
  }

  function schedule() {
    if (!raf && !wait && alive) raf = requestAnimationFrame(frame);
  }

  /** Something changed: draw again (with motion the loop is already running). */
  function invalidate() {
    if (still) last = 0;
    if (wait) {
      clearTimeout(wait);
      wait = 0;
    }
    schedule();
  }

  // -- drawing ---------------------------------------------------------------

  function place(body) {
    if (body.type === 'decision') {
      // A tilted circle: half of the way above the plane, half below.
      const tilt = 0.75;
      const u = Math.cos(body.ang) * body.r;
      const v = Math.sin(body.ang) * body.r;
      const c = Math.cos(body.node);
      const s = Math.sin(body.node);
      body.x = u * c - v * Math.cos(tilt) * s;
      body.wy = v * Math.sin(tilt);
      body.z3 = u * s + v * Math.cos(tilt) * c;
    } else {
      body.x = Math.cos(body.ang) * body.r;
      body.wy = body.y;
      body.z3 = Math.sin(body.ang) * body.r;
    }
  }

  function ring(radius, color, alpha, dash) {
    g.beginPath();
    for (let i = 0; i <= 72; i++) {
      const a = (i / 72) * TAU;
      project(Math.cos(a) * radius, 0, Math.sin(a) * radius);
      if (i) g.lineTo(P.x, P.y);
      else g.moveTo(P.x, P.y);
    }
    g.setLineDash(dash || []);
    g.strokeStyle = color;
    g.globalAlpha = alpha;
    g.lineWidth = 1;
    g.stroke();
    g.setLineDash([]);
  }

  function light(x, y, radius, color, alpha) {
    if (alpha <= 0.01 || radius <= 0.5) return;
    g.globalAlpha = Math.min(1, alpha);
    g.drawImage(glow(color), x - radius, y - radius, radius * 2, radius * 2);
  }

  function draw() {
    const nova = novaState();
    // The eye is never quite still: a slow sway of a couple of degrees, enough for near and far to
    // slide past each other and the scene to read as deep before anyone has touched it.
    const held = M;
    if (auto) M = mul(M, rotY(auto));
    if (!still) M = mul(mul(rotY(Math.sin(T * 0.23) * 0.05), rotX(Math.cos(T * 0.17) * 0.035)), M);
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.globalAlpha = 1;
    g.globalCompositeOperation = 'source-over';
    g.fillStyle = INK;
    g.fillRect(0, 0, W, H);

    // The sky, drawn as the site draws it: every star a soft sprite, added to what is under it. It
    // turns with the view, and on its own very slowly.
    g.globalCompositeOperation = 'lighter';
    const focal = H / SKY_FOV;
    const tc = Math.cos(T * SKY_TURN);
    const ts = Math.sin(T * SKY_TURN);
    for (const star of sky) {
      const wx = star.x * tc + star.z * ts;
      const wz = star.z * tc - star.x * ts;
      const depth = SKY_CAM - (M[6] * wx + M[7] * star.y + M[8] * wz);
      if (depth < 0.1) continue;
      const k = focal / depth;
      const d = Math.max(1.5, star.size * k * 1.6);
      const x = W / 2 + (M[0] * wx + M[1] * star.y + M[2] * wz) * k;
      const y = H / 2 - (M[3] * wx + M[4] * star.y + M[5] * wz) * k;
      if (x < -d || x > W + d || y < -d || y > H + d) continue;
      g.globalAlpha = Math.min(1, star.alpha * 2.2);
      g.drawImage(star.sprite, x - d / 2, y - d / 2, d, d);
    }
    g.globalCompositeOperation = 'source-over';

    // The orbits and the dust of the belt.
    const counts = { live: 0, wait: 0, idle: 0 };
    let waitInk = '';      // the orbit of what waits takes the colour of the most urgent body on it
    for (const body of bodies.values()) {
      if (counts[body.band] == null) continue;
      counts[body.band] += 1;
      if (body.band === 'wait' && (!waitInk || URGENT.indexOf(body.look) < URGENT.indexOf(waitInk))) waitInk = body.look;
    }
    ring(ORBIT.live, counts.live ? CYAN : TEXT, counts.live ? 0.2 : 0.07);
    ring(ORBIT.wait, counts.wait ? LOOK[waitInk].ink : TEXT, counts.wait ? 0.22 : 0.07, counts.wait ? [2, 5] : null);
    ring(ORBIT.idle, TEXT, 0.09);
    ring(ORBIT.belt, TEXT, 0.05);
    g.fillStyle = TEXT;
    for (const d of dust) {
      project(Math.cos(d.a + rot.belt) * d.r, d.y, Math.sin(d.a + rot.belt) * d.r);
      g.globalAlpha = d.alpha * clamp(P.k / (fit * zoom), 0.5, 1.4);
      g.fillRect(P.x, P.y, 1.2, 1.2);
    }

    // Everything with a body, far to near.
    const items = [];
    project(0, 0, 0);
    const sun = { x: P.x, y: P.y, k: P.k };
    sun.size = clamp(56 * Math.pow(sun.k, 0.7), 32, 130);
    discScale = Math.max(1, (sun.size * 1.6) / (DISC_OUT * Math.max(0.05, sun.k)));
    items.push({ z: 0, kind: 'sun' });
    for (const body of bodies.values()) {
      place(body);
      project(body.x, body.wy, body.z3);
      body.sx = P.x;
      body.sy = P.y;
      body.sk = P.k;
      body.sz = P.z;
      const min = body.band === 'belt' ? 2.6 : body.type === 'decision' ? 3.4 : 5;
      body.px = Math.max(min, body.size * P.k);
      items.push({ z: P.z, kind: 'body', body });
      let n = 0;
      for (const moon of body.moons.values()) {
        const r = moon.r + body.size;
        const e1x = Math.cos(body.node);
        const e1z = Math.sin(body.node);
        const u = Math.cos(moon.ang) * r;
        const v = Math.sin(moon.ang) * r;
        moon.x = body.x + u * e1x - v * 0.82 * e1z;
        moon.wy = body.wy + v * 0.57;
        moon.z3 = body.z3 + u * e1z + v * 0.82 * e1x;
        project(moon.x, moon.wy, moon.z3);
        moon.sx = P.x;
        moon.sy = P.y;
        moon.sk = P.k;
        moon.px = Math.max(moon.ref.live ? 2.4 : 1.8, (moon.ref.live ? 2.5 : 1.9) * P.k);
        moon.n = n++;
        items.push({ z: P.z, kind: 'moon', body, moon });
      }
    }
    items.sort((a, b) => a.z - b.z);

    hits = [];
    const fallers = [...bodies.values()].filter((b) => b.falling);
    const paint = (item) => {
      if (item.kind === 'sun') {
        if (fallers.length && S.maestro) drawAccretion(sun, fallers);
        drawSun(sun, nova);
      }
      else if (item.kind === 'moon') drawMoon(item.body, item.moon);
      else if (item.body.type === 'decision') drawComet(item.body, sun);
      else drawPlanet(item.body, sun);
    };
    if (filter) {
      // A kind is picked in the key: everything else is drawn first and left in the dark, and the
      // Maestro and the bodies of that kind are drawn on top, as bright as ever.
      const lit = (item) => item.kind === 'sun' || LOOK[item.body.look].cat === filter;
      for (const item of items) if (!lit(item)) paint(item);
      g.globalCompositeOperation = 'source-over';
      g.globalAlpha = 0.66;
      g.fillStyle = INK;
      g.fillRect(0, 0, W, H);
      for (const item of items) if (lit(item)) paint(item);
    } else {
      for (const item of items) paint(item);
    }
    drawPulses(sun);
    drawBurst(sun);
    // Nobody on the other side: the last picture, dimmed and still.
    if (flow < 0.99) {
      g.globalAlpha = 0.42 * (1 - flow);
      g.fillStyle = INK;
      g.fillRect(0, 0, W, H);
    }
    drawLabels(sun);
    g.globalAlpha = 1;
    M = held;
  }

  function drawSun(sun, nova) {
    const size = clamp(56 * Math.pow(sun.k, 0.7), 32, 130);      // the mark itself; its light reaches further
    const beat = still ? 0.5 : 0.5 - 0.5 * Math.cos(phase * TAU);
    const off = nova.motion === 'off';
    if (S.maestro) {
      // The house's nova: its wide halo and its rays, added to the sky, breathing as the brand says
      // (the halo a quarter brighter and a little larger at the peak, the star a little of both). The
      // state is in the halo: how far it reaches, how bright, and its colour.
      g.globalCompositeOperation = 'lighter';
      const power = clamp(nova.hi / 0.85, 0, 1.15);
      const reach = size * 3 * (0.95 + 0.08 * beat) * (0.8 + 0.2 * nova.size);
      for (const [hex, share] of [[COLORES.halo, 1 - toneMix], [toneHex, toneMix]]) {
        if (share * power < 0.01) continue;
        g.globalAlpha = Math.min(1, (0.75 + 0.25 * beat) * power * share);
        g.drawImage(haloSprite(hex), sun.x - reach / 2, sun.y - reach / 2, reach, reach);
      }
      if (!off) {
        const rays = size * 2.4 * (1 + 0.04 * beat);
        g.globalAlpha = Math.min(1, (0.85 + 0.15 * beat) * power);
        g.drawImage(novaLight, sun.x - rays / 2, sun.y - rays / 2, rays, rays);
      }
      // Something waits for the person: the same ring that every nova in the app sends out.
      if (nova.calling) {
        const u = still ? 0.45 : (phase % 1);
        g.globalAlpha = 0.7 * (1 - u) * (1 - u);
        g.strokeStyle = nova.color;
        g.lineWidth = 1.2;
        g.beginPath();
        g.arc(sun.x, sun.y, size * (0.55 + 0.95 * u), 0, TAU);
        g.stroke();
      }
      g.globalCompositeOperation = 'source-over';
      // And on it the mark, as it is in the logo.
      drawNova(g, sun.x, sun.y, size * (1 + (nova.calling ? 0.06 * beat : 0)), off ? 0.4 : 1);
    } else {
      g.globalAlpha = 0.6;
      g.strokeStyle = MUTE;
      g.setLineDash([3, 4]);
      g.lineWidth = 1;
      g.beginPath();
      g.arc(sun.x, sun.y, size * 0.3, 0, TAU);
      g.stroke();
      g.setLineDash([]);
    }
    if (selected === 'M') reticle(sun.x, sun.y, size * 0.62);
    hits.push({ key: 'M', x: sun.x, y: sun.y, r: Math.max(24, size * 0.5), z: 0 });
    sun.size = size;
  }

  /**
   * A ticket came out well: the nova bursts, as it does on the Nova IA website. A flash, three shock waves
   * (white, cyan and rose, each wider than the one before) and sparks flying out, at half the
   * site's scale: here it celebrates one ticket, it does not open the page.
   */
  function drawBurst(sun) {
    const b = (T - burstAt) / BURST;
    if (b <= 0 || b >= 1 || !S.maestro) return;
    const n = 1 - (1 - b) * (1 - b);
    const unit = H / SKY_FOV / SKY_CAM * 0.5;
    g.globalCompositeOperation = 'lighter';
    const flash = (1 - b) ** 3;
    const glare = sun.size * (2.4 + 5 * flash);
    g.globalAlpha = flash;
    g.drawImage(novaLight, sun.x - glare / 2, sun.y - glare / 2, glare, glare);
    const plane = 45 * unit;
    for (const [color, wide, speed] of SHOCKS) {
      const t = Math.min(1, n / speed);
      const alpha = (1 - t * t * (3 - 2 * t)) * 0.9;
      if (alpha < 0.01) continue;
      const radius = (1 - (1 - t) ** 3) * 0.95 * plane;
      g.strokeStyle = color;
      for (const [share, width] of [[0.3, wide * plane * 2.4], [1, Math.max(1, wide * plane * 0.7)]]) {
        g.globalAlpha = alpha * share;
        g.lineWidth = width;
        g.beginPath();
        g.arc(sun.x, sun.y, radius, 0, TAU);
        g.stroke();
      }
    }
    const out = (1 - (1 - n) ** 3) * unit;
    const t = clamp((n - 0.45) / 0.55, 0, 1);
    const fade = 1 - t * t * (3 - 2 * t);
    for (const spark of sparks) {
      const x = sun.x + spark.x * spark.speed * out;
      const y = sun.y - spark.y * spark.speed * out;
      const d = Math.min(40, Math.max(2, spark.size * (1 + (1 - n) * 1.2) * unit * 2.6));
      if (x < -d || x > W + d || y < -d || y > H + d) continue;
      g.globalAlpha = fade * (0.6 + 0.4 * (1 - n));
      g.drawImage(spark.sprite, x - d / 2, y - d / 2, d, d);
    }
    g.globalCompositeOperation = 'source-over';
  }

  // The colours of matter falling in: the planet's own heat, then rose and violet as it winds onto the
  // disc, and the white-blue of the inner disc where it meets the nova.
  const FLOW = ['#ffd58a', '#ff9a4a', '#ff6f7d', '#d77bff', '#8fd2ff', '#eaf7ff'];
  const mix = (a, b, t) => {
    const x = parseInt(a.slice(1), 16);
    const y = parseInt(b.slice(1), 16);
    const c = (sh) => Math.round(((x >> sh) & 255) + (((y >> sh) & 255) - ((x >> sh) & 255)) * t);
    return `rgb(${c(16)}, ${c(8)}, ${c(0)})`;
  };
  const flowAt = (f) => {
    const k = clamp(f, 0, 1) * (FLOW.length - 1);
    const i = Math.min(FLOW.length - 2, Math.floor(k));
    return mix(FLOW[i], FLOW[i + 1], k - i);
  };
  const DISC_IN = FALL_IN * 0.34;
  const DISC_OUT = FALL_IN * 0.92;

  /** The path of the stream, in the scene: from the planet's inner face, ahead along its orbit (inner orbits
   *  are faster) and down onto the disc, which it joins sideways, as matter does. */
  function streamPath(body, n) {
    const pts = [];
    const lead = 1.2 + 0.9 * pullOf(body);
    const from = body.r - body.size * 1.05;
    for (let k = 0; k <= n; k++) {
      const f = k / n;
      const ease = 1 - (1 - f) * (1 - f);             // it leaves slowly and sweeps in fast
      const ang = body.ang + f * lead;
      const rr = from + (DISC_OUT * discScale * 0.82 - from) * ease;
      pts.push([Math.cos(ang) * rr, body.wy * (1 - f), Math.sin(ang) * rr]);
    }
    return pts;
  }

  /**
   * What a falling planet sheds: a ribbon that leaves its inner face, thins as it goes and winds onto the
   * disc, with knots of light running along it. Under the planet, so that it seems to come out of it.
   */
  function drawStream(body) {
    const N = 26;
    const vivid = filter === 'merge' ? 1 : 0.7;
    const pull = pullOf(body);
    const pts = streamPath(body, N).map(([px, py, pz]) => {
      project(px, py, pz);
      return { x: P.x, y: P.y, k: P.k };
    });
    // The neck: the stream is born at the tip of the bulge, measured on the screen (the planet is drawn at
    // least a few pixels wide, more than its size in the scene on a phone), and leaves straight out of it
    // before it bends towards the disc (starting beside the planet, it looked detached from it).
    const x0 = body.sx;
    const y0 = body.sy;
    const aim = pts[Math.min(N, 5)];
    const al = Math.hypot(aim.x - x0, aim.y - y0) || 1;
    const ax = (aim.x - x0) / al;
    const ay = (aim.y - y0) / al;
    const reach = body.px * (1.3 + 0.35 * pull);
    body.neck = { ax, ay, reach };
    // it starts inside the planet, which is drawn over it: no gap between the body and its stream
    const tipX = x0 + ax * reach * 0.45;
    const tipY = y0 + ay * reach * 0.45;
    const lead = 4;
    for (let i = 0; i <= lead; i++) {
      const t = i / lead;
      const sx = tipX + ax * body.px * 0.9 * i;
      const sy = tipY + ay * body.px * 0.9 * i;
      pts[i] = { x: sx + (pts[i].x - sx) * t * t, y: sy + (pts[i].y - sy) * t * t, k: pts[i].k };
    }
    const width = Math.max(2.2, body.px * (0.62 + 0.25 * pull));
    const side = pts.map((p, i) => {
      const a = pts[Math.max(0, i - 1)];
      const b = pts[Math.min(N, i + 1)];
      const tx = b.x - a.x;
      const ty = b.y - a.y;
      const l = Math.hypot(tx, ty) || 1;
      const f = i / N;
      const w = Math.max(0.6, width * Math.min(1, 0.62 + f * 2.4) * Math.pow(1 - f, 0.85));
      return { nx: (-ty / l) * w, ny: (tx / l) * w };
    });
    g.globalCompositeOperation = 'lighter';
    // the ribbon, a piece at a time, each in its colour along the way
    for (let i = 0; i < N; i++) {
      const f = i / N;
      g.globalAlpha = (0.62 - 0.3 * f) * (0.55 + 0.45 * pull) * vivid;
      g.fillStyle = flowAt(f);
      g.beginPath();
      g.moveTo(pts[i].x + side[i].nx, pts[i].y + side[i].ny);
      g.lineTo(pts[i + 1].x + side[i + 1].nx, pts[i + 1].y + side[i + 1].ny);
      g.lineTo(pts[i + 1].x - side[i + 1].nx, pts[i + 1].y - side[i + 1].ny);
      g.lineTo(pts[i].x - side[i].nx, pts[i].y - side[i].ny);
      g.closePath();
      g.fill();
    }
    // its bright thread
    g.globalAlpha = 0.55 * vivid;
    g.lineWidth = 1;
    g.strokeStyle = '#fff3e2';
    g.beginPath();
    pts.forEach((p, i) => (i ? g.lineTo(p.x, p.y) : g.moveTo(p.x, p.y)));
    g.stroke();
    // knots of matter flowing in
    if (!still) {
      for (let j = 0; j < 7; j++) {
        const u = (T * 0.42 + j / 7 + body.node) % 1;
        const at = u * N;
        const i = Math.min(N - 1, Math.floor(at));
        const t = at - i;
        const x = pts[i].x + (pts[i + 1].x - pts[i].x) * t;
        const y = pts[i].y + (pts[i + 1].y - pts[i].y) * t;
        light(x, y, Math.max(2, width * (1.6 - u)), FLOW[Math.min(FLOW.length - 1, Math.round(u * (FLOW.length - 1)))], 0.75 * (1 - u * 0.5));
      }
    }
    g.globalCompositeOperation = 'source-over';
  }

  /** The axis the jets come out of: the pole of the system, wobbling a little (precession). */
  function jetAxis() {
    const a = still ? 0.6 : T * 0.35;
    const tilt = 0.13;
    return [Math.sin(a) * tilt, 1, Math.cos(a) * tilt];
  }

  /**
   * The nova while something falls into it: a disc of matter around it (white-blue inside, then violet,
   * rose and orange at its rim) that turns, and two thin jets out of its poles, with knots running out.
   * Drawn under the nova's own light, which sits on top of the disc's heart.
   */
  function drawAccretion(sun, fallers) {
    // Quiet by default, a veil behind the scene; solid when the person presses «Integrando» in the key.
    const power = Math.min(1, 0.6 + 0.2 * fallers.length) * (filter === 'merge' ? 1.15 : 0.32);
    g.globalCompositeOperation = 'lighter';
    // the disc: rings in the plane of the orbits, each in its colour, with clumps that turn faster inside
    const RINGS = filter === 'merge' ? 10 : 6;
    for (let i = 0; i < RINGS; i++) {
      const f = i / (RINGS - 1);
      const radius = (DISC_IN + (DISC_OUT - DISC_IN) * f) * discScale;
      const color = flowAt(1 - f);
      project(radius, 0, 0);
      const px = P.x;
      const py = P.y;
      project(0, 0, 0);
      const band = Math.max(1.4, (Math.hypot(px - P.x, py - P.y) / Math.max(1, radius)) * (DISC_OUT - DISC_IN) * discScale / RINGS * 1.0);
      g.beginPath();
      for (let k = 0; k <= 64; k++) {
        const t = (k / 64) * TAU;
        project(Math.cos(t) * radius, 0, Math.sin(t) * radius);
        if (k) g.lineTo(P.x, P.y);
        else g.moveTo(P.x, P.y);
      }
      g.lineWidth = band;
      g.strokeStyle = color;
      g.globalAlpha = (0.16 + 0.24 * (1 - f) * (1 - f)) * power;
      g.stroke();
      // clumps on every other ring: the disc turns, faster closer in
      if (i % 2) {
        g.setLineDash([band * 5, band * (7 + 6 * f)]);
        g.lineDashOffset = still ? 0 : -T * (55 - 35 * f);
        g.globalAlpha = (0.14 + 0.18 * (1 - f)) * power;
        g.stroke();
        g.setLineDash([]);
      }
    }
    g.lineDashOffset = 0;
    // the jets
    const [ax, ay, az] = jetAxis();
    const length = Math.max(165, (sun.size * 5.6) / Math.max(0.05, sun.k));
    for (const side of [1, -1]) {
      project(ax * length * side, ay * length * side, az * length * side);
      const tip = { x: P.x, y: P.y };
      const dx = tip.x - sun.x;
      const dy = tip.y - sun.y;
      const d = Math.hypot(dx, dy) || 1;
      const nx = -dy / d;
      const ny = dx / d;
      const base = Math.max(3, sun.size * 0.1) * (still ? 1 : 0.9 + 0.1 * Math.sin(T * 13 + side));
      // a soft sheath, then a thin bright core
      for (const [wide, alpha, colors] of [[base * 3, 0.6, ['#c39bff', '#8f7cff']], [base, 1, ['#ffffff', '#b7f0ff']]]) {
        const paint = g.createLinearGradient(sun.x, sun.y, tip.x, tip.y);
        paint.addColorStop(0, withAlpha(colors[0], alpha * power));
        paint.addColorStop(0.55, withAlpha(colors[1], alpha * 0.7 * power));
        paint.addColorStop(1, withAlpha(colors[1], 0));
        g.globalAlpha = 1;
        g.fillStyle = paint;
        g.beginPath();
        g.moveTo(sun.x + nx * wide, sun.y + ny * wide);
        g.quadraticCurveTo(sun.x + dx * 0.5 + nx * wide * 0.35, sun.y + dy * 0.5 + ny * wide * 0.35, tip.x, tip.y);
        g.quadraticCurveTo(sun.x + dx * 0.5 - nx * wide * 0.35, sun.y + dy * 0.5 - ny * wide * 0.35, sun.x - nx * wide, sun.y - ny * wide);
        g.closePath();
        g.fill();
      }
      // knots running out, spreading a little as they go
      if (!still) {
        for (let k = 0; k < 6; k++) {
          const u = (T * 0.6 + k / 6 + (side > 0 ? 0 : 0.08)) % 1;
          const spread = Math.sin(k * 2.4 + side) * base * 1.4 * u;
          light(sun.x + dx * u + nx * spread, sun.y + dy * u + ny * spread, base * (3 - 1.8 * u), k % 2 ? '#9fe8ff' : '#c9a8ff', (1 - u) * 0.9 * power);
        }
      }
    }
    g.globalCompositeOperation = 'source-over';
  }

  /** A ticket waiting its turn to be integrated: a faint thread to the nova, with a light that creeps along it. */
  function drawTether(body, sun) {
    g.globalCompositeOperation = 'lighter';
    g.globalAlpha = 0.35;
    g.strokeStyle = LOOK.mergeq.glow;
    g.lineWidth = 1;
    g.setLineDash([2, 5]);
    g.lineDashOffset = still ? 0 : -T * 6;
    g.beginPath();
    g.moveTo(body.sx, body.sy);
    g.lineTo(sun.x, sun.y);
    g.stroke();
    g.setLineDash([]);
    g.lineDashOffset = 0;
    if (!still) {
      const u = (T * 0.18 + body.node) % 1;
      light(body.sx + (sun.x - body.sx) * u, body.sy + (sun.y - body.sy) * u, 3, LOOK.mergeq.glow, 0.6 * (1 - u));
    }
    g.globalCompositeOperation = 'source-over';
  }

  function drawPlanet(body, sun) {
    const look = LOOK[body.look];
    const r = body.px;
    const x = body.sx;
    const y = body.sy;
    const fog = clamp(0.72 + 0.28 * (body.sz + EDGE) / (2 * EDGE), 0.55, 1);
    const closed = body.band === 'belt';
    if (body.falling) drawStream(body);
    else if (body.look === 'mergeq') drawTether(body, sun);

    // The pin of a body lifted off the plane, so that the eye sees where it stands.
    if (body.wy > 1) {
      project(body.x, 0, body.z3);
      g.globalAlpha = 0.3 * fog;
      g.strokeStyle = look.ink;
      g.lineWidth = 1;
      g.beginPath();
      g.moveTo(x, y);
      g.lineTo(P.x, P.y);
      g.stroke();
      g.fillStyle = look.ink;
      g.fillRect(P.x - 1, P.y - 1, 2, 2);
    }

    g.globalCompositeOperation = 'lighter';
    if (look.glow) light(x, y, r * (body.look === 'fail' ? 2.6 : 3.6), look.glow, (body.look === 'live' ? 0.55 + 0.12 * Math.sin(T * 2.2 + body.node) : 0.5) * fog);
    const flash = T - body.flash;
    if (flash >= 0 && flash < 1.5) light(x, y, r * (3 + 16 * flash / 1.5), CYAN, (1 - flash / 1.5) * 0.9);
    const born = T - body.born;
    if (born >= 0 && born < 1.2) light(x, y, r * (6 - 3 * born), look.glow || TEXT, (1 - born / 1.2) * 0.5);
    g.globalCompositeOperation = 'source-over';

    // The body, lit from the side the Maestro is on.
    const dx = sun.x - x;
    const dy = sun.y - y;
    const d = Math.hypot(dx, dy) || 1;
    const paint = g.createRadialGradient(x + (dx / d) * r * 0.45, y + (dy / d) * r * 0.45, r * 0.08, x, y, r * 1.05);
    paint.addColorStop(0, look.core);
    paint.addColorStop(0.5, look.mid);
    paint.addColorStop(1, look.dark);
    g.globalAlpha = closed ? 0.85 * fog : fog;
    g.fillStyle = paint;
    g.beginPath();
    g.arc(x, y, r, 0, TAU);
    if (body.falling) {
      // Round, but pulled out where it faces the nova (it fills its Roche lobe): a short bulge, the longer the
      // closer, from whose tip the stream leaves.
      const { ax, ay, reach } = body.neck || { ax: 1, ay: 0, reach: r * 1.3 };
      const open = 0.78;
      const c = Math.cos(open);
      const sn = Math.sin(open);
      g.moveTo(x + (ax * c - ay * sn) * r, y + (ay * c + ax * sn) * r);
      g.quadraticCurveTo(x + ax * r * 1.08, y + ay * r * 1.08, x + ax * reach, y + ay * reach);
      g.quadraticCurveTo(x + ax * r * 1.08, y + ay * r * 1.08, x + (ax * c + ay * sn) * r, y + (ay * c - ax * sn) * r);
    }
    g.fill();
    if (body.falling) {
      // the side that faces the nova glows hotter
      g.globalCompositeOperation = 'lighter';
      const heat = g.createRadialGradient(x + (dx / d) * r * 0.7, y + (dy / d) * r * 0.7, 0, x + (dx / d) * r * 0.7, y + (dy / d) * r * 0.7, r * 1.1);
      heat.addColorStop(0, 'rgba(255, 236, 200, .55)');
      heat.addColorStop(1, 'rgba(255, 140, 70, 0)');
      g.fillStyle = heat;
      g.beginPath();
      g.arc(x, y, r * 1.05, 0, TAU);
      g.fill();
      g.globalCompositeOperation = 'source-over';
    }

    if (body.falling) {
      // nothing more on it: the stream says what is happening
    } else if (body.look === 'live') {
      // A ring in its own plane, turning: work in progress.
      g.globalAlpha = 0.75 * fog;
      g.strokeStyle = ICE;
      g.lineWidth = 1;
      g.setLineDash([r * 0.9, r * 0.55]);
      g.lineDashOffset = -T * 9;
      g.beginPath();
      const rr = body.size * 1.9;
      for (let i = 0; i <= 28; i++) {
        const a = (i / 28) * TAU;
        project(body.x + Math.cos(a) * rr, body.wy, body.z3 + Math.sin(a) * rr);
        if (i) g.lineTo(P.x, P.y);
        else g.moveTo(P.x, P.y);
      }
      g.stroke();
      g.setLineDash([]);
      g.lineDashOffset = 0;
    } else if (look.calls) {
      // It waits for you: rings going out, one after the other.
      for (let i = 0; i < 2; i++) {
        const u = still ? 0.3 + i * 0.4 : ((T / 2.6 + i * 0.5 + body.node) % 1);
        g.globalAlpha = 0.8 * (1 - u) * (1 - u) * fog;
        g.strokeStyle = look.ink;
        g.lineWidth = 1.3;
        g.beginPath();
        g.arc(x, y, r + 3 + 20 * u, 0, TAU);
        g.stroke();
      }
    } else if (body.look === 'fail') {
      // It broke: a ring that does not move, cut in pieces.
      g.globalAlpha = 0.7 * fog;
      g.strokeStyle = look.ink;
      g.lineWidth = 1.2;
      g.setLineDash([3, 4]);
      g.beginPath();
      g.arc(x, y, r + 5, 0, TAU);
      g.stroke();
      g.setLineDash([]);
    } else if (body.look === 'idle') {
      g.globalAlpha = 0.25 * fog;
      g.strokeStyle = TEXT;
      g.lineWidth = 1;
      g.beginPath();
      g.arc(x, y, r + 0.5, 0, TAU);
      g.stroke();
    }

    // The path of its moons.
    if (body.moons.size && !closed && !body.falling) {
      g.globalAlpha = 0.13 * fog;
      g.strokeStyle = TEXT;
      g.lineWidth = 1;
      for (const orbit of new Set([...body.moons.values()].map((m) => m.r))) {
        const rr = orbit + body.size;
        const e1x = Math.cos(body.node);
        const e1z = Math.sin(body.node);
        g.beginPath();
        for (let i = 0; i <= 24; i++) {
          const a = (i / 24) * TAU;
          const u = Math.cos(a) * rr;
          const v = Math.sin(a) * rr;
          project(body.x + u * e1x - v * 0.82 * e1z, body.wy + v * 0.57, body.z3 + u * e1z + v * 0.82 * e1x);
          if (i) g.lineTo(P.x, P.y);
          else g.moveTo(P.x, P.y);
        }
        g.stroke();
      }
    }
    if (selected === body.key) reticle(x, y, r + (look.calls ? 9 : 7));
    hits.push({ key: body.key, x, y, r: Math.max(closed ? 16 : 22, r + 8), z: body.sz });
  }

  function drawMoon(body, moon) {
    const a = moon.ref;
    const color = labColor(a.lab);
    const closed = body.band === 'belt';
    if (closed) return;
    const x = moon.sx;
    const y = moon.sy;
    const r = moon.px;
    if (a.live) {
      // Where it has just been, fading.
      const rr = moon.r + body.size;
      const e1x = Math.cos(body.node);
      const e1z = Math.sin(body.node);
      g.fillStyle = color;
      for (let i = 1; i <= 6; i++) {
        const at = moon.ang - i * 0.13;
        const u = Math.cos(at) * rr;
        const v = Math.sin(at) * rr;
        project(body.x + u * e1x - v * 0.82 * e1z, body.wy + v * 0.57, body.z3 + u * e1z + v * 0.82 * e1x);
        g.globalAlpha = 0.5 * (1 - i / 7);
        g.beginPath();
        g.arc(P.x, P.y, r * (1 - i / 9), 0, TAU);
        g.fill();
      }
      g.globalCompositeOperation = 'lighter';
      light(x, y, r * 4.2, color, 0.75);
      g.globalCompositeOperation = 'source-over';
    }
    g.globalAlpha = a.live ? 1 : 0.6;
    g.fillStyle = color;
    g.beginPath();
    g.arc(x, y, r, 0, TAU);
    g.fill();
    if (a.live) {
      g.globalAlpha = 0.9;
      g.fillStyle = '#fff';
      g.beginPath();
      g.arc(x, y, r * 0.42, 0, TAU);
      g.fill();
      // Its own subagents: sparks around it.
      moon.kids.forEach((kid, i) => {
        const at = T * 3.1 + i * 2.4;
        g.globalAlpha = 0.9;
        g.fillStyle = labColor(kid.lab);
        g.beginPath();
        g.arc(x + Math.cos(at) * (r + 4.5), y + Math.sin(at) * (r + 4.5) * 0.7, 1.3, 0, TAU);
        g.fill();
      });
    }
    const key = body.key + '/' + a.id;
    if (selected === key) reticle(x, y, r + 6);
    hits.push({ key, x, y, r: Math.max(13, r + 7), z: body.sz + 1, small: true });
  }

  function drawComet(body, sun) {
    const look = LOOK[body.look];
    const x = body.sx;
    const y = body.sy;
    const r = body.px;
    const dx = x - sun.x;
    const dy = y - sun.y;
    const d = Math.hypot(dx, dy) || 1;
    const len = (38 + (still ? 0 : 6 * Math.sin(T * 1.7 + body.node))) * clamp(body.sk, 0.7, 1.6);
    // The tail points away from the star, as tails do.
    for (const [spread, wide, alpha] of [[0, 3, 0.8], [0.2, 1.4, 0.42], [-0.2, 1.4, 0.42]]) {
      const ax = (dx / d) * Math.cos(spread) - (dy / d) * Math.sin(spread);
      const ay = (dx / d) * Math.sin(spread) + (dy / d) * Math.cos(spread);
      const paint = g.createLinearGradient(x, y, x + ax * len, y + ay * len);
      paint.addColorStop(0, withAlpha(look.ink, alpha));
      paint.addColorStop(1, withAlpha(look.ink, 0));
      g.globalAlpha = 1;
      g.strokeStyle = paint;
      g.lineWidth = wide;
      g.lineCap = 'round';
      g.beginPath();
      g.moveTo(x, y);
      g.lineTo(x + ax * len * (spread ? 0.75 : 1), y + ay * len * (spread ? 0.75 : 1));
      g.stroke();
    }
    g.lineCap = 'butt';
    g.globalCompositeOperation = 'lighter';
    light(x, y, r * 4.5, look.ink, 0.7);
    g.globalCompositeOperation = 'source-over';
    g.globalAlpha = 1;
    g.fillStyle = look.core;
    g.beginPath();
    g.arc(x, y, r, 0, TAU);
    g.fill();
    if (selected === body.key) reticle(x, y, r + 8);
    hits.push({ key: body.key, x, y, r: Math.max(22, r + 10), z: body.sz });
  }

  function reticle(x, y, r) {
    g.globalAlpha = 0.95;
    g.strokeStyle = BRIGHT;
    g.lineWidth = 1.2;
    for (let i = 0; i < 4; i++) {
      g.beginPath();
      g.arc(x, y, r, i * (TAU / 4) + 0.35, (i + 1) * (TAU / 4) - 0.35);
      g.stroke();
    }
  }

  function drawPulses(sun) {
    g.globalCompositeOperation = 'lighter';
    for (const p of pulses) {
      const body = bodies.get(p.key);
      if (!body || body.sx == null) continue;
      const eased = p.t * p.t * (3 - 2 * p.t);
      for (let i = 0; i < 7; i++) {
        let u = eased - i * 0.035;
        if (u < 0) continue;
        if (p.dir === 'up') u = 1 - u;
        // An arc over the plane, from the Maestro to the body.
        const lift = Math.sin(u * Math.PI) * body.r * 0.22;
        project(body.x * u, body.wy * u + lift, body.z3 * u);
        const fade = (1 - i / 7) * Math.min(1, p.t * 6) * Math.min(1, (1 - p.t) * 5);
        light(P.x, P.y, (p.strong ? 9 : 6) * (1 - i / 10), p.color, fade * (p.strong ? 0.95 : 0.6));
      }
    }
    g.globalCompositeOperation = 'source-over';
  }

  // -- labels ----------------------------------------------------------------

  // Text is set on a canvas outside the page and kept, then laid on the scene as a picture. On the visible canvas
  // every change of font made the browser work out the style of the whole page again whenever something had
  // touched it, and the nova touches it all the time (about 10 ms each time, most of a phone's frame).
  const typeset = document.createElement('canvas').getContext('2d');
  const texts = new Map();

  function width(text, font, spacing = 0) {
    const key = font + '|' + text;
    let w = widths.get(key);
    if (w == null) {
      typeset.font = font;
      w = typeset.measureText(text).width + spacing * text.length;
      widths.set(key, w);
    }
    return w;
  }

  /** A line of text as a picture: set once for each text, font, colour and screen density. */
  function textSprite(text, font, color, spacing = 0) {
    const key = `${font}|${color}|${spacing}|${dpr}|${text}`;
    let sprite = texts.get(key);
    if (sprite) return sprite;
    const w = Math.ceil(width(text, font, spacing)) + 2;
    const hgt = Math.ceil(parseFloat(/([\d.]+)px/.exec(font)[1]) * 1.4) + 2;
    const canvas = document.createElement('canvas');
    canvas.width = Math.max(1, Math.ceil(w * dpr));
    canvas.height = Math.max(1, Math.ceil(hgt * dpr));
    const t = canvas.getContext('2d');
    t.scale(dpr, dpr);
    t.font = font;
    t.fillStyle = color;
    t.textBaseline = 'top';
    if (spacing && 'letterSpacing' in t) {
      t.letterSpacing = spacing + 'px';
      t.fillText(text, 0, 0);
    } else if (spacing) {
      let x = 0;
      for (const ch of text) {
        t.fillText(ch, x, 0);
        x += t.measureText(ch).width + spacing;
      }
    } else t.fillText(text, 0, 0);
    sprite = { canvas, w, h: hgt };
    if (texts.size > 600) texts.clear();
    texts.set(key, sprite);
    return sprite;
  }

  /** Lays a line of text with its top at `y`, starting at `x` (or centred on it). */
  function write(text, font, color, x, y, { spacing = 0, centre = false } = {}) {
    if (!text) return;
    const sprite = textSprite(text, font, color, spacing);
    g.drawImage(sprite.canvas, centre ? x - (sprite.w - 2) / 2 : x, y, sprite.w, sprite.h);
  }

  const F_ID = `500 11px ${MONO}`;
  const F_TAG = `500 8.5px ${DISPLAY}`;
  const F_TITLE = `400 11.5px ${BODY}`;
  const F_NAME = `500 13px ${DISPLAY}`;

  function drawLabels(sun) {
    const want = [];
    const taken = [];
    const pad = 8;
    const top = 60;
    if (!sizeWatch) measureOver();
    const floor = H - 12 - over.foot;

    // The Maestro's own, under the star.
    const m = S.maestro;
    const tag = m ? modelTag(m.model, m.effort) : null;
    const name = m ? tag.name + (tag.effort ? ' · ' + tag.effort : '') : 'Sin Maestro';
    const mw = Math.max(width('MAESTRO', F_TAG, 1.4), width(name, F_NAME) + 12) + 4;
    const my = sun.y + sun.size * 0.5 + 8;
    taken.push({ x: sun.x - sun.size * 0.4, y: sun.y - sun.size * 0.4, w: sun.size * 0.8, h: sun.size * 0.8 });
    taken.push({ x: sun.x - mw / 2, y: my, w: mw, h: 30 });
    taken.push({ x: W - 64, y: 60, w: 64, h: over.tools + 8 });      // the buttons on the right
    g.globalAlpha = 1;
    if (!clean) {
      g.fillStyle = withAlpha(INK, 0.55);
      box(sun.x - mw / 2 - 6, my - 3, mw + 12, 34, 9);
      write('MAESTRO', F_TAG, MUTE, sun.x + 0.7, my, { spacing: 1.4, centre: true });
      write(name, F_NAME, BRIGHT, sun.x + (m ? 5 : 0), my + 12, { centre: true });
    }
    if (m && !clean) {
      // Whose model it is: its lab's colour, as everywhere else.
      g.fillStyle = labColor(m.lab);
      g.beginPath();
      g.arc(sun.x - width(name, F_NAME) / 2 - 3, my + 20, 3, 0, TAU);
      g.fill();
    }

    const rank = { wait: 0, live: 1, comet: 2, idle: 3, belt: 4 };
    let closedCount = 0;
    for (const body of bodies.values()) if (body.band === 'belt') closedCount += 1;
    for (const body of bodies.values()) {
      taken.push({ x: body.sx - body.px, y: body.sy - body.px, w: body.px * 2, h: body.px * 2 });
      for (const moon of body.moons.values()) if (moon.ref.live && body.band !== 'belt') taken.push({ x: moon.sx - 4, y: moon.sy - 4, w: 8, h: 8 });
      const chosen = selected === body.key || selected.startsWith(body.key + '/');
      const picked = !!filter && LOOK[body.look].cat === filter;
      // With a kind picked in the key, only its bodies are named; in the clean view, only those and the chosen one.
      if (!chosen && (filter ? !picked : clean)) continue;
      const recent = body.band === 'belt' && T - body.flash < 30;
      // The closed ones are named while they are few; a full belt keeps quiet until it is looked at closely.
      if (body.band === 'belt' && !chosen && !picked && !recent && zoom < 1.7 && closedCount > 6) continue;
      const t = body.ref;
      const look = LOOK[body.look];
      const id = body.type === 'decision' ? t.id || 'Decisión' : t.id;
      const state = body.type === 'decision' ? (t.kind === 'permiso' ? 'PERMISO' : 'PREGUNTA') : String(t.label || t.state || '').toUpperCase() + (t.round ? ' · R' + t.round : '');
      // A permission says what is asked for (the command, the file), as its card in «Te esperan» does.
      const asked = body.type === 'decision' && t.kind === 'permiso' ? parsePermission(t.question) : null;
      const full = shorten(asked ? asked.what : body.type === 'decision' ? t.question : t.title, 26);
      const detail = chosen || picked || body.band === 'live' || body.band === 'wait' || body.band === 'comet' || zoom > 1.35;
      want.push({ body, id, state, full, detail, look, order: chosen ? -1 : rank[body.band] });
    }
    want.sort((a, b) => a.order - b.order || b.body.sz - a.body.sz);

    const free = (r) => r.x >= pad && r.x + r.w <= W - pad && r.y >= top && r.y + r.h <= floor
      && !taken.some((o) => r.x < o.x + o.w + 3 && r.x + r.w + 3 > o.x && r.y < o.y + o.h + 2 && r.y + r.h + 2 > o.y);

    for (const item of want) {
      const { body } = item;
      const head = width(item.id, F_ID) + 7 + width(item.state, F_TAG, 1.1);
      const sizes = item.detail ? [[Math.max(head, width(item.full, F_TITLE)), 28, true], [head, 12, false]] : [[head, 12, false]];
      if (body.band === 'idle' || body.band === 'belt') sizes.push([width(item.id, F_ID), 12, false, true]);
      const r = body.px + (item.look.calls ? 8 : 6);
      const outward = body.sx >= sun.x ? 1 : -1;
      let placed = null;
      for (const [w, hgt, two, bare] of sizes) {
        const spots = [
          ['o', outward > 0 ? body.sx + r : body.sx - r - w, body.sy - hgt / 2],
          ['i', outward > 0 ? body.sx - r - w : body.sx + r, body.sy - hgt / 2],
          ['b', body.sx - w / 2, body.sy + r],
          ['a', body.sx - w / 2, body.sy - r - hgt],
          ['ob', outward > 0 ? body.sx + r * 0.7 : body.sx - r * 0.7 - w, body.sy + r * 0.7],
          ['oa', outward > 0 ? body.sx + r * 0.7 : body.sx - r * 0.7 - w, body.sy - r * 0.7 - hgt],
          ['ib', outward > 0 ? body.sx - r * 0.7 - w : body.sx + r * 0.7, body.sy + r * 0.7],
          ['ia', outward > 0 ? body.sx - r * 0.7 - w : body.sx + r * 0.7, body.sy - r * 0.7 - hgt],
        ];
        // A comet's tail goes outward: its name goes under it, or over it.
        if (body.type === 'decision') spots.push(...spots.splice(0, 2));
        // The side it was on last time goes first: a label that hops from side to side cannot be read.
        const before = sides.get(body.key);
        spots.sort((a, b) => Number(b[0] === before) - Number(a[0] === before));
        for (const [side, x, y] of spots) {
          const rect = { x, y, w, h: hgt };
          if (free(rect)) {
            placed = { rect, two, bare, side };
            break;
          }
        }
        if (placed) break;
      }
      if (!placed) continue;
      sides.set(body.key, placed.side);
      taken.push(placed.rect);
      const { x, y, w, h: hgt } = placed.rect;
      const fog = body.band === 'belt' ? 0.75 : clamp(0.8 + 0.2 * (body.sz + EDGE) / (2 * EDGE), 0.7, 1);
      g.globalAlpha = 1;
      g.fillStyle = withAlpha(INK, 0.6);
      box(x - 5, y - 4, w + 10, hgt + 7, 7);
      g.globalAlpha = fog;
      write(item.id, F_ID, body.band === 'idle' || body.band === 'belt' ? SOFT : BRIGHT, x, y);
      if (!placed.bare) write(item.state, F_TAG, item.look.ink, x + width(item.id, F_ID) + 7, y + 2, { spacing: 1.1 });
      if (placed.two) write(item.full, F_TITLE, SOFT, x, y + 15);
    }
  }

  function box(x, y, w, hgt, r) {
    g.beginPath();
    if (g.roundRect) g.roundRect(x, y, w, hgt, r);
    else g.rect(x, y, w, hgt);
    g.fill();
  }

  // -- what is around the canvas -----------------------------------------------

  /** The key: what each colour is and how many there are of it. Each entry is a button that filters. */
  function renderLegend() {
    const live = S.fleet.filter((a) => a.live && !a.parent && !a.conversation).length;
    const counts = {};
    for (const body of bodies.values()) counts[LOOK[body.look].cat] = (counts[LOOK[body.look].cat] || 0) + 1;
    // A permission is one thing, though it lights two bodies (its comet and the planet of its ticket):
    // the key counts permissions, as the box of «Te esperan» does.
    counts.perm = S.decisions.filter((d) => d.kind === 'permiso').length;
    const sig = [KEY.map(([cat]) => counts[cat] || 0).join(), live, filter].join('|');
    if (legend.dataset.sig === sig) return;
    legend.dataset.sig = sig;
    const held = legend.contains(document.activeElement) ? document.activeElement.dataset.cat : '';
    legend.classList.toggle('filtering', !!filter);
    add(clear(legend),
      KEY.map(([cat, label]) => h('button', {
        type: 'button', class: 'lg' + (counts[cat] ? '' : ' zero') + (filter === cat ? ' on' : ''), 'aria-pressed': filter === cat ? 'true' : 'false',
        title: filter === cat ? 'Quitar el filtro' : 'Resaltar solo estos', data: { cat }, on: { click: () => pick(cat) },
      }, h('i', { class: 'lg-m ' + cat }), label, h('b', { text: String(counts[cat] || 0) }))),
      h('span', { class: 'lg' + (live ? '' : ' zero') }, h('i', { class: 'lg-m moon' }), 'Agentes', h('b', { text: String(live) })));
    // the key was rebuilt under the finger or the keyboard: the focus goes back to where it was
    const again = held && legend.querySelector(`[data-cat="${held}"]`);
    if (again) again.focus({ preventScroll: true });
  }

  /** Press an entry of the key: its bodies stay lit and named, the rest dim. Pressing it again undoes it. */
  function pick(cat) {
    filter = filter === cat ? '' : cat;
    renderLegend();
    invalidate();
  }

  function toggleLegend() {
    prefs.set('legend', !prefs.get('legend'));
    if (!prefs.get('legend') && filter) pick(filter);      // no filter without the key that shows it
    applyLegend();
    resize();
  }

  function toggleClean() {
    clean = !clean;
    prefs.set('clean', clean);
    applyTools();
    invalidate();
  }

  function toggleSpin() {
    spin = !spin;
    prefs.set('spin', spin);
    applyTools();
    invalidate();
  }

  function applyTools() {
    for (const [btn, on] of [[cleanBtn, clean], [spinBtn, spin]]) {
      btn.classList.toggle('on', on);
      btn.setAttribute('aria-pressed', on ? 'true' : 'false');
    }
    // In the clean view only two buttons are left: the one that centres, and this one, which now undoes it.
    const label = clean ? 'Mostrar nombres y controles' : 'Vista limpia';
    cleanBtn.setAttribute('aria-label', label);
    cleanBtn.title = label;
    spinBtn.hidden = clean;
    legendBtn.hidden = clean;
    el.classList.toggle('is-clean', clean);
    if (clean) hint.classList.add('gone');
  }

  function applyLegend() {
    const on = !!prefs.get('legend');
    // An empty sky needs no key. A touched body's card does not hide it: they live at opposite ends.
    const was = legend.hidden;
    legend.hidden = !on || !empty.hidden;
    if (!empty.hidden) hint.classList.add('gone');
    legendBtn.classList.toggle('on', on);
    legendBtn.setAttribute('aria-pressed', on ? 'true' : 'false');
    if (was !== legend.hidden && W) resize();
  }

  /** The same bodies as links, for whoever does not see or cannot aim at the canvas. */
  function renderList() {
    clear(list);
    list.append(h('li', null, h('a', { href: route('conversacion'), text: 'Maestro: conversación' })));
    for (const d of S.decisions) list.append(h('li', null, h('a', { href: route('esperan'), text: `${d.kind === 'permiso' ? 'Permiso' : 'Pregunta'} ${d.id}: ${d.question}` })));
    for (const t of S.tickets) {
      const holds = waitLine(t);
      list.append(h('li', null, h('a', { href: route('ticket', t.id), text: `${t.id}, ${t.label || t.state}: ${t.title}${holds ? `. ${holds}` : ''}` })));
    }
  }

  function renderEmpty() {
    const none = !S.tickets.length && !S.decisions.length;
    if (empty.hidden === none) {
      empty.hidden = !none;
      applyLegend();
    }
    if (none && !empty.childNodes.length) {
      empty.append(h('p', { text: S.maestro ? 'Todavía no hay nada en órbita. Dile al Maestro lo que necesitas y verás aparecer aquí sus tickets.' : 'Esta sesión no tiene Maestro ni tickets.' }),
        S.maestro ? h('a', { class: 'btn primary small', href: route('conversacion') }, icon('chat'), h('span', { text: 'Hablar con el Maestro' })) : null);
    }
  }

  function select(key) {
    if (selected === key) return;
    selected = key;
    renderPeek();
    applyLegend();
    invalidate();
  }

  /** The card of the body that was tapped, kept up to date. The state of the session comes every couple of
   * seconds: a card rebuilt each time would come in again with its animation, and blink. So it is drawn
   * aside and only put in place when something in it changed, and then without coming in again unless
   * it is the card of another body. */
  let peekKey = '';
  function renderPeek() {
    const next = h('div');
    buildPeek(next);
    const fresh = next.firstChild;
    const now = peekBox.firstChild;
    if (!fresh) {
      clear(peekBox);
      peekKey = '';
      return;
    }
    if (now && peekKey === selected) {
      fresh.classList.add('still');
      if (now.outerHTML === fresh.outerHTML) return;
    }
    peekKey = selected;
    clear(peekBox);
    peekBox.append(fresh);
  }

  /** What that card says: what the body is, and the way in. */
  function buildPeek(peekBox) {
    if (!selected) return;
    const close = h('button', { type: 'button', class: 'peek-x', 'aria-label': 'Cerrar', on: { click: () => select('') } }, icon('close'));
    const card = (st, href, top, title, sub, go, holds = '') => h('div', { class: 'peek-wrap' },
      h('a', { class: 'peek', href, vars: { '--st': st } },
        h('div', { class: 'peek-top' }, top),
        h('div', { class: 'peek-t', text: title }),
        sub ? h('div', { class: 'peek-s', text: sub }) : null,
        holds ? h('div', { class: 'peek-w' }, icon('wait'), h('span', { text: holds })) : null,
        h('span', { class: 'peek-go' }, go, icon('chevron'))),
      close);
    if (selected === 'M') {
      const m = S.maestro;
      if (!m) {
        peekBox.append(card(MUTE, route('conversacion'), h('span', { class: 'eyebrow', text: 'Maestro' }), 'Sin Maestro', 'Elige uno en la conversación.', 'Abrir conversación'));
        return;
      }
      const tag = modelTag(m.model, m.effort);
      const agent = maestroAgent();
      peekBox.append(card(novaState().color, route('conversacion'), [h('span', { class: 'eyebrow', text: 'Maestro' }), agentPill(m.state)],
        tag.name + (tag.effort ? ' ' + tag.effort : '') + (m.lab_name ? ' · ' + m.lab_name : ''),
        m.busy ? (m.activity || novaState().caption) : (S.conversation.title || (agent && agent.activity) || 'Espera tu mensaje.'), 'Abrir conversación'));
      return;
    }
    const slash = selected.indexOf('/');
    const body = bodies.get(slash === -1 ? selected : selected.slice(0, slash));
    if (!body) {
      selected = '';
      applyLegend();
      return;
    }
    if (slash !== -1) {
      const a = S.fleet.find((x) => x.id === selected.slice(slash + 1));
      if (!a) {
        selected = '';
        applyLegend();
        return;
      }
      const tag = modelTag(a.model, a.effort);
      peekBox.append(card(labColor(a.lab), route('agente', a.id), [h('span', { class: 'tk-id', text: body.ref.id }), agentPill(a.state)],
        `${a.role || 'agente'} · ${tag.name}${tag.effort ? ' ' + tag.effort : ''}`, a.error && !a.live ? a.error : a.activity || a.lab_name || '', 'Abrir agente'));
      return;
    }
    if (body.type === 'decision') {
      const d = body.ref;
      const perm = d.kind === 'permiso';
      peekBox.append(card(LOOK[body.look].ink, route('esperan', perm ? 'permisos' : 'preguntas'),
        [h('span', { class: 'tk-id', text: d.id || 'Decisión' }), h('span', { class: 'tag ' + (perm ? 'perm' : 'warn'), text: perm ? 'Permiso' : 'Pregunta del Maestro' })],
        d.question || '', perm ? 'Un agente está parado hasta que contestes.' : d.interim ? 'Mientras no contestes, se sigue con: ' + d.interim : '', canOrder() ? 'Responder' : 'Ver'));
      return;
    }
    const t = body.ref;
    const who = [];
    if (t.author) who.push('escribe ' + modelTag(t.author.model, t.author.effort).name);
    if ((t.reviewers || []).length) who.push('revisa ' + t.reviewers.map((r) => modelTag(r.model, r.effort).name).join(', '));
    const live = [...body.moons.values()].filter((moon) => moon.ref.live).length;
    if (live) who.push(live === 1 ? '1 agente en marcha' : live + ' agentes en marcha');
    peekBox.append(card(LOOK[body.look].ink, route('ticket', t.id), [h('span', { class: 'tk-id', text: t.id }), ticketPill(t)],
      t.title || '', [kindLabel(t.kind), ...who].filter(Boolean).join(' · '), 'Abrir ticket', waitLine(t)));
  }

  // -- hands -----------------------------------------------------------------

  const pointers = new Map();
  let gesture = null;

  function local(event) {
    const box = canvas.getBoundingClientRect();
    return { x: event.clientX - box.left, y: event.clientY - box.top };
  }

  function wake() {
    touched = true;
    returning = false;
    if (!hint.classList.contains('gone')) hint.classList.add('gone');
  }

  function zoomAt(x, y, factor) {
    const next = clamp(zoom * factor, 0.55, 4.5);
    const f = next / zoom;
    panX = (x - cx) - ((x - cx) - panX) * f;
    panY = (y - cy) - ((y - cy) - panY) * f;
    zoom = next;
  }


  function two() {
    const [a, b] = [...pointers.values()];
    return { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2, d: Math.hypot(a.x - b.x, a.y - b.y) || 1, a: Math.atan2(b.y - a.y, b.x - a.x) };
  }

  canvas.addEventListener('pointerdown', (event) => {
    if (event.pointerType === 'mouse' && event.button > 2) return;
    const p = local(event);
    pointers.set(event.pointerId, p);
    try {
      canvas.setPointerCapture(event.pointerId);
    } catch { /* the pointer is already gone */ }
    // With a mouse, Shift or the right or middle button moves the system instead of turning it.
    const pan = event.pointerType === 'mouse' && (event.shiftKey || event.button !== 0);
    if (pan) event.preventDefault();      // no autoscroll on the middle button
    if (pointers.size === 1) gesture = { x: p.x, y: p.y, at: performance.now(), moved: 0, tap: !pan, pan };
    else if (pointers.size === 2) gesture = { ...two(), tap: false };
    spinX = spinY = 0;
    invalidate();
  });

  canvas.addEventListener('pointermove', (event) => {
    if (!pointers.has(event.pointerId) || !gesture) return;
    const p = local(event);
    const was = pointers.get(event.pointerId);
    pointers.set(event.pointerId, p);
    if (pointers.size === 1) {
      const dx = p.x - was.x;
      const dy = p.y - was.y;
      gesture.moved += Math.abs(dx) + Math.abs(dy);
      if (gesture.moved < 8) return;
      gesture.tap = false;
      wake();
      if (gesture.pan) {
        panX += dx;
        panY += dy;
        invalidate();
        return;
      }
      M = straighten(mul(mul(rotY(dx * 0.0065), rotX(dy * 0.0065)), M));
      spinX = ease(spinX, dx * 0.0065 * 60, 0.016, 30);
      spinY = ease(spinY, dy * 0.0065 * 60, 0.016, 30);
    } else if (pointers.size === 2) {
      const now = two();
      wake();
      panX += now.x - gesture.x;
      panY += now.y - gesture.y;
      zoomAt(now.x, now.y, now.d / gesture.d);
      M = straighten(mul(rotZ(-turn(now.a - gesture.a)), M));
      gesture = { ...now, tap: false };
    }
    invalidate();
  });

  function release(event) {
    if (!pointers.has(event.pointerId)) return;
    const p = pointers.get(event.pointerId);
    pointers.delete(event.pointerId);
    if (gesture && gesture.tap && event.type === 'pointerup' && performance.now() - gesture.at < 600) tap(p.x, p.y);
    if (pointers.size === 1) {
      const rest = [...pointers.values()][0];
      gesture = { x: rest.x, y: rest.y, at: 0, moved: 99, tap: false };
    } else if (!pointers.size) {
      gesture = null;
      if (still) spinX = spinY = 0;
    }
    invalidate();
  }
  canvas.addEventListener('pointerup', release);
  canvas.addEventListener('pointercancel', release);

  // The wheel zooms towards the cursor, and never scrolls the page. A line of a wheel that counts in
  // lines is worth some thirty pixels; one notch never jumps more than a third.
  canvas.addEventListener('wheel', (event) => {
    event.preventDefault();
    const p = local(event);
    wake();
    const delta = clamp(event.deltaY * (event.deltaMode === 1 ? 32 : event.deltaMode === 2 ? 400 : 1), -180, 180);
    zoomAt(p.x, p.y, Math.exp(-delta * 0.0016));
    invalidate();
  }, { passive: false });
  canvas.addEventListener('contextmenu', (event) => event.preventDefault());      // the right button moves the system
  // A double click on the empty sky centres the view (on a body, the two taps have already opened it).
  canvas.addEventListener('dblclick', (event) => {
    const p = local(event);
    if (hits.some((hit) => Math.hypot(p.x - hit.x, p.y - hit.y) <= hit.r)) return;
    recentre();
  });

  canvas.addEventListener('keydown', (event) => {
    const step = 0.12;
    const keys = { ArrowLeft: () => rotY(-step), ArrowRight: () => rotY(step), ArrowUp: () => rotX(-step), ArrowDown: () => rotX(step) };
    if (keys[event.key]) M = straighten(mul(keys[event.key](), M));
    else if (event.key === '+' || event.key === '=') zoomAt(cx, cy, 1.2);
    else if (event.key === '-') zoomAt(cx, cy, 1 / 1.2);
    else if (event.key === '0' || event.key === 'Home') {
      recentre();
      return;
    } else if (event.key === 'Escape' && selected) {
      select('');
      return;
    } else return;
    event.preventDefault();
    wake();
    invalidate();
  });

  function tap(x, y) {
    wake();
    let best = null;
    for (const hit of hits) {
      const d = Math.hypot(x - hit.x, y - hit.y);
      if (d > hit.r) continue;
      // The nearest to the finger wins; a moon only when the finger is really on it.
      const score = d / hit.r + (hit.small ? 0.15 : 0) - hit.z * 0.0002;
      if (!best || score < best.score) best = { hit, score };
    }
    if (!best) {
      select('');
      return;
    }
    if (best.hit.key === selected) {
      const link = peekBox.querySelector('a.peek');
      if (link) link.click();
      return;
    }
    select(best.hit.key);
  }

  function recentre() {
    spinX = spinY = 0;
    returning = true;
    invalidate();
  }

  // -- life ------------------------------------------------------------------

  const observer = 'ResizeObserver' in window ? new ResizeObserver(resize) : null;
  if (observer) observer.observe(el);
  else window.addEventListener('resize', resize);
  measureOver();
  if (sizeWatch) {
    sizeWatch.observe(foot);
    sizeWatch.observe(tools);
  }
  const offPrefs = prefs.on((name) => { if (name === 'motion' || name === 'charging') invalidate(); });
  const onVisible = () => {
    last = 0;
    if (!document.hidden) schedule();
  };
  document.addEventListener('visibilitychange', onVisible);
  const offNova = onNova((state, what) => {
    if (what === 'burst') burstAt = T;
    invalidate();
  });
  const hintTimer = setTimeout(() => hint.classList.add('gone'), 7000);
  if (document.fonts && document.fonts.load) {
    Promise.all([document.fonts.load(F_TAG), document.fonts.load(F_NAME), document.fonts.load(F_TITLE)]).then(() => {
      widths.clear();
      texts.clear();
      invalidate();
    }).catch(() => {});
  }

  applyLegend();
  applyTools();
  sync(true);
  resize();

  return {
    update(keys, payload) {
      if (keys.has('ev')) onEvent(payload);
      if (keys.has('tickets') || keys.has('fleet') || keys.has('decisions') || keys.has('snapshot')) sync(false);
      else if (keys.has('maestro') || keys.has('conversation')) {
        if (selected === 'M') renderPeek();
        invalidate();
      }
    },
    unmount() {
      alive = false;
      cancelAnimationFrame(raf);
      clearTimeout(wait);
      clearInterval(ambient);
      clearTimeout(hintTimer);
      offNova();
      if (observer) observer.disconnect();
      else window.removeEventListener('resize', resize);
      if (sizeWatch) sizeWatch.disconnect();
      offPrefs();
      document.removeEventListener('visibilitychange', onVisible);
    },
    /** For the demo and the self-test: fire a light by hand. */
    pulse: (key, dir, color) => pulse(key, dir, color, true),
  };
}
