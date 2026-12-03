// The living nova. The brand's mark is never reshaped or recoloured; what changes is its halo: how
// fast it breathes, how far and how bright the glow reaches, its colour, a ring that calls, and the
// sparks that circle it, one for every agent at work. This module reads the store and writes that as
// custom properties on the root, so every nova on screen says the same thing; the space view reads it
// with `novaState()`.
//
//   motion (what is going on)            tone (the most important thing it has to say; the first that holds)
//   off    still, no glow                perm   violet, a quicker beat and a ring: an agent waits for a permission
//   seek   slow and faint                fail   red, two sharp flashes: something just broke
//   idle   the brand's breath, 3.4 s     stuck  red and a ring: something failed a while ago and still waits
//   fleet  2.8 s, sparks circling        quota  orange: the Maestro or a ticket is held by a quota
//   think  2.2 s                         ask    amber and a ring: a question waits
//   tool   1.6 s (the brand's "working")  ready  green and a ring: a ticket is ready for the person
//   write  1.2 s, the widest glow        calm   cyan: at work; a quieter cyan at rest
//   rec    no pulse: the glow follows the microphone
//
// The colours are the palette's (style.css): the same meaning has the same colour everywhere.

import { S, on, session, waitingCount, liveAgents } from './state.js';
import { agentStateClass } from './labs.js';
import { reducedMotion } from './dom.js';

const CYAN = '#22d3ee';
const CYAN_REST = '#1fa8c2';     // the same cyan, quieter: nothing is going on
// what each tone looks like: its colour, whether its ring calls, and how it reads in words
const TONE = {
  perm: { color: '#b49cff', calls: true },
  fail: { color: '#ff7a7a', calls: false },
  stuck: { color: '#ff7a7a', calls: true },
  quota: { color: '#ff9d5c', calls: false },
  ask: { color: '#f5b84a', calls: true },
  ready: { color: '#3dd68c', calls: true },
  calm: { color: CYAN, calls: false },
};
const PERM_SPEED = 3.4 / 1.4;     // a permission beats quicker than anything but the Maestro writing
const PERIOD = 3400;          // the brand's pulse, in ms; `speed` multiplies it
const FRESH = 120;            // seconds a failure keeps the nova in `fail` before it is one more thing waiting
const DWELL = 380;            // ms a motion has to last before the nova takes it up

// speed (x the brand's), size and alpha of the glow at rest and at its peak, turns of the sparks.
const MOTION = {
  off: { speed: 0, size: 0.6, lo: 0, hi: 0, spin: 0 },
  seek: { speed: 0.7, size: 0.8, lo: 0.12, hi: 0.5, spin: 0 },
  idle: { speed: 1, size: 1, lo: 0.35, hi: 0.85, spin: 0 },            // the brand's breath, untouched
  fleet: { speed: 3.4 / 2.8, size: 1.1, lo: 0.38, hi: 0.88, spin: 1 },
  think: { speed: 3.4 / 2.2, size: 1.25, lo: 0.42, hi: 0.92, spin: 1 },
  tool: { speed: 3.4 / 1.6, size: 1.3, lo: 0.45, hi: 0.95, spin: 2.2 },
  write: { speed: 3.4 / 1.2, size: 1.5, lo: 0.5, hi: 1, spin: 1.4 },
  rec: { speed: 0, size: 1, lo: 0.8, hi: 0.8, spin: 0 },
};

const CAPTION = {
  off: 'Sin conexión', seek: 'Conectando', idle: 'En espera', fleet: 'Agentes en marcha',
  think: 'El Maestro piensa', tool: 'El Maestro trabaja', write: 'El Maestro escribe', rec: 'Te escucha',
};

const written = new Map();     // the custom properties last written on the root
let tunedAt = '';             // the pace the running animations were last set to
const state = { motion: 'seek', tone: 'calm', calling: false, color: CYAN, agents: 0, asks: 0, level: 0, ...MOTION.seek, caption: CAPTION.seek };
const listeners = new Set();
const root = document.documentElement;
const done = new Set();       // tickets already seen finished
let seeded = false;
let wanted = 'seek';         // the motion the store asks for
let shown = 'seek';          // the one the nova has taken up
let dwell = 0;
let recheck = 0;
let listening = false;

/** What the nova is saying now: `{motion, tone, calling, color, speed, size, lo, hi, spin, agents, asks, level, caption}`. */
export const novaState = () => state;

/** Be told when it changes. Returns the unsubscriber. */
export function onNova(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

// -- reading the store -----------------------------------------------------

function readMotion() {
  if (listening) return 'rec';
  if (S.phase === 'boot' || S.phase === 'pairing') return S.link === 'waiting' ? 'off' : 'seek';
  if (S.phase === 'unpaired') return 'idle';
  // At the door: it waits for the person's hand, searches while the relay checks, goes dark on a refusal.
  if (S.phase === 'door') return S.phaseCode === 'checking' ? 'seek' : ['refused', 'failed', 'unsupported', 'closed'].includes(S.phaseCode) ? 'off' : 'idle';
  if (S.phase !== 'ready') return 'off';
  if (S.link === 'connecting') return 'seek';
  if (S.link !== 'open') return 'off';
  const s = session();
  if (!s || !s.online) return 'off';
  if (!S.has) return 'seek';
  const m = S.maestro;
  if (m && m.busy) {
    if (S.stream.trim()) return 'write';
    const cls = agentStateClass(m.state);
    return cls === 'tool' || cls === 'sub' || cls === 'proc' ? 'tool' : 'think';
  }
  return liveAgents().length ? 'fleet' : 'idle';
}

/** `[tone, seconds a fresh failure still has, how many things that tone counts]`: the first of the scale that holds. */
function readTone(now) {
  if (S.phase !== 'ready' || !S.has) return ['calm', 0, 0];
  const m = S.maestro;
  const mood = m ? agentStateClass(m.state) : '';
  let fresh = 0;
  if (mood === 'fail' || mood === 'silent') fresh = Infinity;
  for (const t of S.tickets) {
    if (t.closed || !['FAILED', 'ESCALATED', 'INTERRUPTED'].includes(t.state)) continue;
    const left = FRESH - (now - (t.updated || 0));
    if (left > 0) fresh = Math.max(fresh, left);
  }
  const perms = S.decisions.filter((d) => d.kind === 'permiso').length;
  if (perms) return ['perm', fresh, perms];      // `fresh` goes along so that the failure is looked at again when it ages
  if (fresh > 0) return ['fail', fresh, 0];
  const open = S.tickets.filter((t) => !t.closed);
  const stuck = open.filter((t) => t.needs_human && t.state !== 'AWAITING_HUMAN' && t.state !== 'PAUSED_QUOTA').length;
  if (stuck) return ['stuck', 0, stuck];
  const held = S.auto && Array.isArray(S.auto.held) ? S.auto.held.length : 0;
  if (mood === 'quota' || held || open.some((t) => t.state === 'PAUSED_QUOTA')) return ['quota', 0, 0];
  const asks = S.decisions.length - perms;
  if (asks) return ['ask', 0, asks];
  const ready = open.filter((t) => t.state === 'AWAITING_HUMAN').length;
  if (ready) return ['ready', 0, ready];
  return ['calm', 0, 0];
}

/** A tone in words. Null: what the Maestro is doing says more (`CAPTION`). */
function toneCaption(tone, n, quiet) {
  if (tone === 'perm') return n === 1 ? 'Un agente espera tu permiso' : `${n} agentes esperan tu permiso`;
  if (tone === 'fail') return 'Algo falló';
  if (tone === 'quota') return 'Sin cuota: en pausa';
  if (!quiet) return null;      // while the Maestro works, what follows can wait for it to finish
  if (tone === 'stuck') return n === 1 ? 'Un ticket atascado te espera' : `${n} tickets atascados te esperan`;
  if (tone === 'ask') return n === 1 ? 'Te espera una pregunta' : `Te esperan ${n} preguntas`;
  if (tone === 'ready') return n === 1 ? 'Listo para integrar' : `${n} listos para integrar`;
  return null;
}

/** A ticket that has just come out well: the nova bursts, once. */
function finished() {
  if (!S.has) {
    done.clear();
    seeded = false;
    return false;
  }
  let burstNow = false;
  for (const t of S.tickets) {
    if (t.state !== 'DONE' || done.has(t.id)) continue;
    done.add(t.id);
    if (seeded) burstNow = true;
  }
  seeded = true;
  return burstNow;
}

// -- writing it ------------------------------------------------------------

function paint() {
  const now = Date.now() / 1000;
  const motion = shown;
  // Dark, or listening to the person, it asks for nothing.
  const [tone, fresh, count] = motion === 'off' || motion === 'rec' ? ['calm', 0, 0] : readTone(now);
  clearTimeout(recheck);
  if (fresh > 0 && fresh < Infinity) recheck = setTimeout(paint, fresh * 1000 + 200);
  const base = MOTION[motion];
  const agents = motion === 'off' ? 0 : Math.min(8, liveAgents().length);
  const asks = motion === 'off' ? 0 : waitingCount();
  const calling = TONE[tone].calls;
  const quiet = motion === 'idle' || motion === 'fleet';
  Object.assign(state, base, {
    motion, tone, calling, agents, asks,
    color: tone === 'calm' ? (motion === 'idle' ? CYAN_REST : CYAN) : TONE[tone].color,
    speed: tone === 'perm' && base.speed ? Math.max(base.speed, PERM_SPEED) : base.speed,
    size: base.size + (motion === 'off' || motion === 'rec' ? 0 : Math.min(0.4, agents * 0.07)) + (calling ? 0.15 : 0),
    caption: toneCaption(tone, count, quiet) || CAPTION[motion],
  });
  // Only what changed is written: every write to the root makes the browser look at the style of the whole page
  // again, and a canvas that sets its font has to wait for that.
  const mark = (name, value) => { if (root.dataset[name] !== value) root.dataset[name] = value; };
  mark('nova', motion);
  // The stylesheet moves the nova by these three: a ring that calls, the two flashes of a failure, or neither.
  mark('novaTone', tone === 'fail' ? 'fail' : calling ? 'ask' : 'calm');
  mark('novaSays', tone);
  mark('novaAgents', String(agents));
  const set = (name, value) => {
    if (written.get(name) === String(value)) return;
    written.set(name, String(value));
    root.style.setProperty(name, String(value));
  };
  set('--halo', state.color);
  set('--halo-size', state.size.toFixed(3));
  set('--halo-lo', state.lo);
  set('--halo-hi', state.hi);
  set('--halo-beat', calling ? 0.06 : 0);
  set('--halo-ring', calling ? 1 : 0);
  set('--halo-sparks', agents ? 1 : 0);
  // One spark for every agent at work, evenly spread on a circle whose length is 96.
  if (agents) set('--halo-dash', `0.01 ${(96 / agents).toFixed(3)}`);
  // only when the pace changed: a nova that appears is tuned when its animation starts (below), and asking every
  // animation on the page at each update of the session was a cost of its own
  const pace = `${state.motion}|${state.speed}|${state.spin}`;
  if (pace !== tunedAt) {
    tunedAt = pace;
    tuneAll();
  }
  for (const fn of [...listeners]) fn(state);
}

/**
 * The speed is set on the running animations themselves, so a change of pace never makes the
 * pulse jump: it carries on from where it was, faster or slower.
 */
function tune(el) {
  if (!el || !el.getAnimations) return;
  for (const a of el.getAnimations({ subtree: true })) {
    const name = a.animationName;
    try {
      if (name === 'nova-live') {
        if (state.motion === 'rec') a.currentTime = PERIOD / 2;      // held at the peak: the level does the rest
        a.updatePlaybackRate(state.speed);
      } else if (name === 'nova-sparks') {
        a.updatePlaybackRate(state.spin);
      }
    } catch { /* an old browser: the brand's own pace */ }
  }
}

function tuneAll() {
  for (const el of document.querySelectorAll('svg.nova.live')) tune(el);
}

function read() {
  const next = readMotion();
  if (finished()) burst();
  if (next !== wanted) {
    wanted = next;
    clearTimeout(dwell);
    // Going quiet, starting to listen and the first reading are taken at once; the rest waits a
    // moment, so that a Maestro hopping between thinking and tools does not make the nova stutter.
    if (next === 'rec' || next === 'off' || shown === 'rec' || shown === 'seek') shown = next;
    else dwell = setTimeout(() => {
      shown = wanted;
      paint();
    }, DWELL);
  }
  paint();      // the tone and the count of agents never wait
}

/** A burst of light around every nova on screen: it is a nova, after all. */
export function burst() {
  for (const fn of [...listeners]) fn(state, 'burst');
  if (reducedMotion() || document.hidden) return;
  for (const el of document.querySelectorAll('svg.nova.live')) {
    const ring = el.querySelector('.nova-ring');
    if (!ring || !ring.animate) continue;
    ring.animate([
      { transform: 'scale(.5)', opacity: 0.95, strokeWidth: '3px', stroke: '#c9f6fd' },
      { transform: 'scale(2.6)', opacity: 0, strokeWidth: '.5px', stroke: '#22d3ee' },
    ], { duration: 1100, easing: 'cubic-bezier(.1,.7,.2,1)' });
    el.animate([{ scale: '1' }, { scale: '1.28', offset: 0.18 }, { scale: '1' }], { duration: 900, easing: 'ease-out', composite: 'replace' });
  }
}

/**
 * The microphone: `level` 0..1 while it records, null when it stops. The glow of every nova, and
 * anything marked `data-hears`, follows the voice.
 */
export function hear(level) {
  const now = level != null;
  if (now !== listening) {
    listening = now;
    if (!now) for (const el of document.querySelectorAll('svg.nova.live, [data-hears]')) el.style.removeProperty(el.matches('svg') ? '--halo-size' : '--level');
    read();
  }
  if (!now) return;
  state.level = Math.max(0, Math.min(1, level));
  const size = (0.7 + state.level * 2.1).toFixed(2);
  for (const el of document.querySelectorAll('svg.nova.live')) el.style.setProperty('--halo-size', size);
  for (const el of document.querySelectorAll('[data-hears]')) el.style.setProperty('--level', state.level.toFixed(2));
}

// A nova that enters the page starts its animation at the brand's pace: give it the current one.
document.addEventListener('animationstart', (event) => {
  if ((event.animationName === 'nova-live' || event.animationName === 'nova-sparks') && event.target instanceof Element) tune(event.target.closest('svg.nova'));
}, true);

let writing = false;

on((keys) => {
  if (keys.has('phase') || keys.has('link') || keys.has('snapshot') || keys.has('sid') || keys.has('sessions') || keys.has('presence')
    || keys.has('maestro') || keys.has('fleet') || keys.has('tickets') || keys.has('decisions') || keys.has('auto') || keys.has('conversation')
    || (keys.has('ev') && writing !== !!S.stream.trim())) {
    writing = !!S.stream.trim();
    read();
  }
});

read();
