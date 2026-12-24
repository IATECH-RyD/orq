// Entry point: decides whether this phone is paired, starts the link to the relay (or the demo),
// draws the header, the banner and the bottom bar, and routes the hash to a view.

import { h, icon, clear, nova, wordmark, setText, fmtAgo, fmtWhen, plainWords } from './dom.js';
import { S, on, emit, setPhase, setSid, session, online, waitingCount, waitingTabLabel, liveAgents } from './state.js';
import * as keys from './keys.js';
import { createNet } from './net.js';
import * as native from './native.js';
import * as doors from './door.js';
import { prefs, applyTheme, noticeSeconds } from './prefs.js';
import { toast, tickAges, closeSheet, wakeButton } from './ui.js';
import { createVoice, speak, hush, useNet } from './voice.js';
import { createPush } from './push.js';
import { labColor } from './labs.js';
import './nova.js';      // the nova's halo follows the store from here on
import { offerGuide } from './guia.js';
import { createTrail } from './historia.js';
import { phaseScreen } from './views/estado.js';
import * as inicio from './views/inicio.js';
import * as conversacion from './views/conversacion.js';
import * as actividad from './views/actividad.js';
import { splitRegistro } from './actividad.js';
import * as ticket from './views/ticket.js';
import * as agente from './views/agente.js';
import * as esperan from './views/esperan.js';
import * as entregas from './views/entregas.js';
import * as artefactos from './views/artefactos.js';
import * as cuotas from './views/cuotas.js';
import * as sesiones from './views/sesiones.js';

const query = new URLSearchParams(location.search);
/** What this session is called: the name the person gave it, or its project's. */
const sessionLabel = () => (S.project && (S.project.title || S.project.name)) || '';

const SID_RE = /^[A-Za-z0-9_-]{8,64}$/;

const VIEWS = {
  esquema: { mount: inicio.mount, tab: 'esquema', title: '' },
  conversacion: { mount: conversacion.mount, tab: 'conversacion', title: 'Conversación', flush: true, keeps: true },
  // `keeps`: the view puts the person back where they were reading by itself
  actividad: { mount: actividad.mount, title: 'Actividad', up: 'conversacion', keeps: true },
  esperan: { mount: esperan.mount, tab: 'esperan', title: 'Te esperan' },
  cuotas: { mount: cuotas.mount, tab: 'cuotas', title: 'Cuotas y coste' },
  sesiones: { mount: sesiones.mount, tab: 'sesiones', title: 'Sesiones' },
  artefactos: { mount: artefactos.mount, tab: 'artefactos', title: 'Artefactos' },
  entregas: { mount: entregas.mount, title: 'Entregas', up: 'artefactos' },
  ticket: { mount: ticket.mount, title: 'Ticket', up: 'esquema' },
  agente: { mount: agente.mount, title: 'Agente', up: 'esquema' },
  archivo: { mount: entregas.mountViewer, title: 'Entrega', up: 'artefactos' },
};

// Six tabs: on a narrow phone each one has about 64 px, and «Conversación» does not fit in that at a readable
// size: there it says «Chat» (the fourth field), and every tab keeps its whole name for screen readers.
const TABS = [
  ['esquema', 'schema', 'Esquema'],
  ['conversacion', 'chat', 'Conversación', 'Chat'],
  ['esperan', 'inbox', 'Te esperan'],
  ['artefactos', 'sheets', 'Artefactos'],
  ['cuotas', 'gauge', 'Cuotas'],
  ['sesiones', 'devices', 'Sesiones'],
];

const el = {
  app: document.getElementById('app'),
  top: document.getElementById('top'),
  topL: document.getElementById('top-l'),
  topT: document.getElementById('top-t'),
  topS: document.getElementById('top-s'),
  topR: document.getElementById('top-r'),
  banner: document.getElementById('banner'),
  view: document.getElementById('view'),
  nav: document.getElementById('nav'),
};

let net = null;
let current = null;          // {name, params, key, api}
let blocked = false;         // a phase screen is up instead of a view
let lastTab = 'esquema';
const trail = createTrail(window.history);      // where the person is in the app's history (historia.js)
let leaving = 0;             // when a step back was asked for that has not arrived yet
let installEvent = null;
let preferSid = '';
const scrolls = new Map();
const tabEls = new Map();
let badge = null;

// -- context handed to the views -------------------------------------------

const ctx = {
  get net() {
    return net;
  },
  scroller: el.view,
  hasDevice: false,
  offer: null,       // a pairing code waiting for the person to say where it goes: {app, door, accept}
  go,
  swap,
  back: goBack,
  /** The view this screen was opened from ('' if it is the first one): a step back leaves there. */
  get under() {
    return trail.under;
  },
  setTitle(title, sub) {
    if (title && title !== 'orq') setText(el.topT, title);
    else if (!el.topT.querySelector('.nova-word')) clear(el.topT).append(...wordmark());
    setText(el.topS, sub || '');
  },
  quiet: hush,
  say: speak,
  voice: (handlers) => createVoice(net, handlers),
  push: null,
  switchSession(sid) {
    if (!net) return;
    net.attach(sid);
    toast('Sesión cambiada.', { kind: 'ok' });
    go('esquema');
  },
  canInstall: () => !!installEvent,
  async install() {
    if (!installEvent) return;
    installEvent.prompt();
    await installEvent.userChoice.catch(() => {});
    installEvent = null;
    emit('install');
  },
  async forget() {
    if (S.demo) {
      toast('En la demostración no hay ninguna clave que olvidar.', { kind: 'info' });
      return;
    }
    try {
      if (ctx.push) await ctx.push.disable();
    } catch { /* best effort */ }
    if (net) {
      await net.forgetLocal();
      net.stop();
    }
    net = null;
    useNet(null);
    await keys.forget();
    try {
      localStorage.removeItem('orq.sid');
      sessionStorage.clear();
    } catch { /* nothing kept */ }
    S.sessions = [];
    setSid('');
    ctx.hasDevice = false;
    setPhase('unpaired');
  },
  /** A pairing failed but this phone already had one: carry on with it. */
  async resume() {
    const device = await keys.load();
    if (!device) {
      setPhase('unpaired');
      return;
    }
    startNet(device, false);
  },
  async reload() {
    try {
      const reg = await navigator.serviceWorker.getRegistration();
      if (reg) await reg.update();
    } catch { /* reload anyway */ }
    location.reload();
  },
};

// -- routing -----------------------------------------------------------------

function parseHash() {
  const raw = location.hash.replace(/^#/, '');
  const out = { sid: '', name: 'esquema', params: [] };
  for (const part of raw.split('&')) {
    const eq = part.indexOf('=');
    const key = eq === -1 ? part : part.slice(0, eq);
    const value = eq === -1 ? '' : part.slice(eq + 1);
    if (key === 'view') {
      const bits = value.split('/');
      out.name = bits[0] || 'esquema';
      out.params = bits.slice(1).map(safeDecode);
    } else if (key === 'ticket') {
      // What a notice opens: #ticket=<sid>/<id>
      const slash = value.indexOf('/');
      out.sid = slash === -1 ? value : value.slice(0, slash);
      const id = slash === -1 ? '' : safeDecode(value.slice(slash + 1));
      out.name = id ? 'ticket' : 'esperan';
      out.params = id ? [id] : [];
      out.rewrite = true;
    } else if (key === 'sid') {
      out.sid = value;
      out.rewrite = true;
    }
  }
  if (!VIEWS[out.name]) out.name = 'esquema';
  if (out.sid && !SID_RE.test(out.sid)) out.sid = '';
  return out;
}

function safeDecode(text) {
  try {
    return decodeURIComponent(text);
  } catch {
    return text;
  }
}

const hashOf = (name, params = []) => '#view=' + [name, ...params.map(encodeURIComponent)].join('/');

function go(name, ...params) {
  const target = hashOf(name, params);
  if (target === location.hash) return;
  location.hash = target;
}

/** Another screen in the place of this one, in the same entry of the history (from an artefact to the next). */
function swap(name, ...params) {
  trail.swap(hashOf(name, params));
  route();
}

/** One step back in the app: what «Volver» does, and the same Android's back button and the browser's do. */
function goBack(fallback) {
  if (trail.at > 0) {
    // the step takes a moment to arrive: a second touch meanwhile must not leave two screens
    if (Date.now() - leaving < 600) return;
    const asked = leaving = Date.now();
    history.back();
    // and if the browser had nothing below after all, the screen above this one is shown in its place
    setTimeout(() => leaving === asked && swap(fallback), 1000);
  } else swap(fallback);
}

/** Draw the screen the address names. `again`: the same one, after a phase screen was in front of it. */
function route({ again = false } = {}) {
  closeSheet();
  leaving = 0;
  const parsed = parseHash();
  if (parsed.sid) {
    // a link only chooses among the sessions this phone already has: it never points it at another one
    if (net && S.phase === 'ready' && S.link === 'open' && S.sessions.some((x) => x.sid === parsed.sid)) net.attach(parsed.sid);
    else preferSid = parsed.sid;
  }
  if (parsed.rewrite) history.replaceState(history.state, '', location.pathname + location.search + hashOf(parsed.name, parsed.params));
  const key = hashOf(parsed.name, parsed.params);
  const how = trail.arrive(parsed.name);
  const up = VIEWS[parsed.name].up;
  if (how === 'first' && trail.at === 0 && up) trail.ground(hashOf(up), up, key);
  if (current && current.key === key && !blocked) return;
  if (current) {
    scrolls.set(current.key, el.view.scrollTop);
    try {
      if (current.api && current.api.unmount) current.api.unmount();
    } catch (err) {
      console.error(err);
    }
  }
  const screen = phaseScreen(ctx);
  // The list of sessions stays reachable with nothing to show: it is how to leave a PC that is off.
  const pass = parsed.name === 'sesiones' && S.phase === 'ready' && S.link === 'open' && S.sessions.length > 0;
  clear(el.view);
  if (screen && !pass) {
    blocked = true;
    current = null;
    el.view.append(screen);
    chrome(null);
    return;
  }
  blocked = false;
  const spec = VIEWS[parsed.name];
  if (spec.tab) lastTab = spec.tab;
  current = { name: parsed.name, params: parsed.params, key, api: null };
  chrome(spec);
  el.view.className = 'view v-' + parsed.name + (spec.flush ? ' flush' : '');
  const holder = h('div', { class: 'page' + (again || how === 'new' || how === 'first' ? ' in' : '') });
  el.view.append(holder);
  try {
    current.api = spec.mount(holder, ctx, parsed.params) || {};
  } catch (err) {
    console.error(err);
    holder.append(h('p', { class: 'inline-warn', text: 'Esta pantalla no se pudo dibujar: ' + (err && err.message) }));
  }
  // a step in the history finds its screen where it was; what is opened starts at its top
  if (!spec.keeps) el.view.scrollTop = how === 'back' || how === 'forward' ? scrolls.get(key) || 0 : 0;
  tickAges();
}

let gated = '';

/** A change of phase or of link may put a screen in front of the views, or take it away. */
function gate() {
  el.app.dataset.phase = S.phase;
  el.app.dataset.link = S.link;
  const parsed = parseHash();
  const s = session();
  const sig = [S.phase, S.phaseCode, S.link, S.has, S.sessions.length, s && s.online, S.wake, parsed.name === 'sesiones'].join('|');
  if (sig === gated && blocked) return;      // the same screen is already up
  gated = sig;
  const pass = parsed.name === 'sesiones' && S.phase === 'ready' && S.link === 'open' && S.sessions.length > 0;
  const screen = pass ? null : phaseScreen(ctx);
  if (screen) {
    if (current) {
      try {
        if (current.api && current.api.unmount) current.api.unmount();
      } catch (err) {
        console.error(err);
      }
      current = null;
    }
    blocked = true;
    clear(el.view).append(screen);
    el.view.className = 'view';
    chrome(null);
  } else if (blocked || !current) {
    blocked = false;
    current = null;
    route({ again: true });
  }
}

// -- header, banner, bottom bar ----------------------------------------------

function buildNav() {
  clear(el.nav);
  for (const [name, iconName, label, short] of TABS) {
    const item = h('a', { class: 'tab', href: hashOf(name), 'aria-label': label }, h('span', { class: 'tab-i' }, icon(iconName)),
      h('span', { class: 'tab-l', 'aria-hidden': 'true' }, short ? [h('span', { class: 'tab-full', text: label }), h('span', { class: 'tab-short', text: short })] : label));
    if (name === 'esperan') {
      badge = h('span', { class: 'tab-badge', hidden: true });
      item.firstChild.append(badge);
    }
    tabEls.set(name, item);
    el.nav.append(item);
  }
}

function chrome(spec) {
  const paired = S.phase === 'ready';
  el.top.hidden = !paired;
  el.nav.hidden = !paired || (!S.has && !(spec && spec.tab === 'sesiones'));
  clear(el.topL);
  if (spec && spec.up) {
    el.topL.append(h('button', { type: 'button', class: 'icon-btn', 'aria-label': 'Volver', on: { click: () => goBack(spec.up) } }, icon('back')));
  } else {
    el.topL.append(h('span', { class: 'mark' }, nova()));
  }
  if (!spec) ctx.setTitle('orq', '');
  else if (spec.tab === 'esquema') ctx.setTitle('orq', sessionLabel());
  else ctx.setTitle(spec.title, spec.tab ? sessionLabel() : '');
  for (const [name, item] of tabEls) {
    const active = spec ? name === lastTab : false;
    item.classList.toggle('on', active);
    if (active) item.setAttribute('aria-current', 'page');
    else item.removeAttribute('aria-current');
  }
  status();
}

function status() {
  const s = session();
  let cls = 'off';
  let text = 'sin sesión';
  if (S.link !== 'open' && S.phase === 'ready') {
    cls = 'down';
    text = S.link === 'connecting' ? 'conectando' : 'sin relé';
  } else if (s && s.online) {
    cls = 'ok';
    text = S.demo ? 'demostración' : 'en línea';
  } else if (s) {
    cls = 'away';
    text = 'sin PC';
  }
  clear(el.topR).append(h('i', { class: 'dot' }), h('span', { text }));
  el.topR.className = 'top-r ' + cls;
  const count = waitingCount();
  const waitTab = tabEls.get('esperan');
  if (waitTab) waitTab.setAttribute('aria-label', waitingTabLabel(count));
  if (badge) {
    badge.hidden = !count;
    setText(badge, count > 9 ? '9+' : String(count));
    badge.classList.toggle('perm', S.decisions.some((d) => d.kind === 'permiso'));
  }
  el.app.classList.toggle('is-live', liveAgents().length > 0 || !!(S.maestro && S.maestro.busy));
  el.app.style.setProperty('--maestro', S.maestro ? labColor(S.maestro.lab) : 'transparent');
  document.title = (count ? `(${count}) ` : '') + 'orq' + (sessionLabel() ? ' · ' + sessionLabel() : '');
}

function banner() {
  let cls = '';
  let parts = null;
  if (S.phase === 'ready' && S.has) {
    const s = session();
    if (S.link !== 'open') {
      const left = Math.max(0, Math.ceil((S.retryAt - Date.now()) / 1000));
      cls = 'down';
      parts = [icon('warn'), h('span', { class: 'banner-t' },
        h('b', { text: 'Sin conexión con el relé.' }),
        ` Ves lo último que llegó${S.at ? ' (' + fmtWhen(S.at) + ')' : ''}. ` + (S.link === 'connecting' ? 'Reintentando…' : left ? `Reintento en ${left} s.` : 'Reintentando…')),
      h('button', { type: 'button', class: 'banner-a', text: 'Reintentar', on: { click: () => net && net.kick() } })];
    } else if (s && !s.online) {
      cls = 'away';
      const seen = s.seen ? `desde ${fmtWhen(s.seen)} (${fmtAgo(s.seen)})` : '';
      parts = [icon('warn'), h('span', { class: 'banner-t' },
        h('b', { text: 'El ordenador no está conectado' }), seen ? ' ' + seen + '.' : '.',
        ` Ves la última foto${S.at ? ', de ' + fmtWhen(S.at) : ''}; no se pueden dar órdenes.`)];
      const power = wakeButton(ctx, S, 'banner-a');
      if (power) parts.push(power);
    }
  }
  const sig = cls + '|' + (parts ? parts.map((p) => p.textContent).join('') : '');
  if (el.banner.dataset.sig === sig) return;
  el.banner.dataset.sig = sig;
  el.banner.hidden = !parts;
  el.banner.className = 'banner ' + cls;
  clear(el.banner);
  if (parts) el.banner.append(...parts);
}

// -- wiring ------------------------------------------------------------------

on((changed, payload) => {
  if (changed.has('toast')) toast(payload, { kind: 'error' });
  if (changed.has('notice-msg')) notice(payload);
  if (changed.has('app')) newApp(payload);
  if (changed.has('phase') || changed.has('link') || changed.has('snapshot') || changed.has('sid') || changed.has('sessions')) gate();
  if (changed.has('phase') || changed.has('link') || changed.has('snapshot') || changed.has('sessions') || changed.has('tickets')
    || changed.has('decisions') || changed.has('fleet') || changed.has('maestro')) {
    status();
    banner();
  }
  if (changed.has('snapshot') && current && VIEWS[current.name].tab) chrome(VIEWS[current.name]);
  if (changed.has('ev') && payload && payload.kind === 'text' && payload.agent_id === 'maestro' && !payload.parent && prefs.get('speak')) {
    const words = plainWords(splitRegistro((payload.data || {}).text).said);      // the Maestro's log is not read aloud
    if (words) speak(words);
  }
  if (current && current.api && current.api.update && !blocked) {
    try {
      current.api.update(changed, payload);
    } catch (err) {
      console.error('[orq] la vista falló al actualizarse', err);
    }
  }
});

/** The relay published an app newer than this one: said once, with the way to get it. */
function newApp(app) {
  const mine = native.present ? native.info() : null;
  if (!app || !mine || !(app.code > Number(mine.code))) return;
  toast(`Hay una versión nueva de la app: la ${app.name} (tienes la ${mine.name}).`,
    { kind: 'info', action: { label: 'Actualizar', run: () => native.open('/app/orq.apk') }, ms: 15000 });
}

/** A notice that arrives with the app open: a toast that leads where the notification would. */
function notice(m) {
  if (!m) return;
  // how long, as the person chose in «Sesiones» (2.5 s by default; 0: not shown)
  const seconds = noticeSeconds();
  if (!(seconds > 0)) return;
  const text = [m.title, m.text].filter(Boolean).join(' · ') || 'Algo te espera.';
  const open = m.artifact && m.name ? () => go('archivo', String(m.artifact), String(m.name))
    : m.ticket ? () => go('ticket', String(m.ticket)) : m.event === 'reply' ? () => go('conversacion') : () => go('esperan');
  toast(text, { kind: 'info', action: { label: 'Abrir', run: open }, ms: seconds * 1000 });
}

window.addEventListener('hashchange', () => route());
// A link to the screen that is already up goes nowhere: the browser would only wipe this entry's mark (historia.js).
document.addEventListener('click', (event) => {
  const link = event.target instanceof Element ? event.target.closest('a[href^="#"]') : null;
  if (link && link.getAttribute('href') === location.hash) event.preventDefault();
});
window.addEventListener('beforeinstallprompt', (event) => {
  event.preventDefault();
  installEvent = event;
  emit('install');
});
window.addEventListener('appinstalled', () => {
  installEvent = null;
  emit('install');
});
window.matchMedia('(prefers-color-scheme: light)').addEventListener('change', applyTheme);

setInterval(() => {
  tickAges();
  if (!el.banner.hidden) banner();
}, 1000);

function startNet(creds, pairing) {
  if (net) net.stop();
  setPhase(pairing ? 'pairing' : 'ready');
  net = createNet({ creds, pairing, preferSid });
  useNet(net);
  ctx.push = createPush(net);
  net.start();
}

async function registerWorker() {
  // inside the Android app the client comes from the APK and the notices are the app's own: no worker
  if (native.present || !('serviceWorker' in navigator)) return;
  try {
    const registration = await navigator.serviceWorker.register('sw.js');
    registration.update().catch(() => {});      // a new version of the app shows on the next opening, not days later
    navigator.serviceWorker.addEventListener('message', (event) => {
      const data = event.data || {};
      if (data.t === 'open' && typeof data.hash === 'string' && data.hash.startsWith('#')) location.hash = data.hash;
    });
  } catch (err) {
    console.warn('[orq] sin service worker', err);
  }
}

async function boot() {
  const forced = query.get('theme');
  if (forced === 'dark' || forced === 'light') document.documentElement.dataset.theme = forced;
  else applyTheme();
  buildNav();

  S.demo = query.has('demo') || location.protocol === 'file:';
  if (S.demo && location.protocol !== 'file:') {
    // on a paired phone a link must not be able to put a made-up session where the real one is expected
    try {
      if (await keys.load()) S.demo = false;
    } catch { /* no storage: nothing is paired here */ }
  }
  if (S.demo) {
    window.addEventListener('error', (event) => toast('Error: ' + event.message, { kind: 'error', ms: 20000 }));
    window.addEventListener('unhandledrejection', (event) => toast('Error: ' + ((event.reason && event.reason.message) || event.reason), { kind: 'error', ms: 20000 }));
    const { createDemo } = await import('./demo.js');
    net = createDemo(query.get('demo') || '');
    useNet(net);
    ctx.push = createPush(net);
    if (query.has('sw')) registerWorker();
    await net.start();
    route();
    if (query.has('selftest')) (await import('./selftest.js')).run();
    return;
  }

  registerWorker();
  if (!window.isSecureContext || !keys.hasCrypto()) {
    setPhase('insecure');
    return;
  }

  // A pairing link: read the secret, take it out of the address bar, and only then talk to anyone.
  let pairing = null;
  let malformed = false;
  if (/^#pair=/.test(location.hash)) {
    try {
      pairing = keys.parsePairing(location.hash);
    } catch {
      malformed = true;
    }
    history.replaceState(null, '', location.pathname + location.search);
  } else {
    const parsed = parseHash();
    if (parsed.sid) preferSid = parsed.sid;
  }

  const device = await keys.load();
  ctx.hasDevice = !!device;
  if (pairing && native.present) {
    // the app already asked the person whether to pair with this relay
    const pending = await keys.savePending(pairing.dev, pairing.secret, await keys.deviceName());
    startNet(pending, true);
  } else if (pairing) {
    // A code is good once: it is never spent without the person touching something. On Android the same
    // code can go to the app instead, which keeps its client inside the signed APK.
    const code = pairing.dev + '.' + keys.bytesToB64url(pairing.secret);
    ctx.offer = {
      app: /Android/i.test(navigator.userAgent || '')
        ? 'intent://' + location.host + '/#Intent;scheme=https;package=tech.novaia.orq;S.pair=' + code + ';end' : '',
      door: await doors.supported(),
      async accept() {
        ctx.offer = null;
        const pending = await keys.savePending(pairing.dev, pairing.secret, await keys.deviceName());
        startNet(pending, true);
      },
    };
    setPhase('pair_offer');
  } else if (malformed) {
    setPhase('pair_failed', 'malformed');
  } else if (device) {
    startNet(device, false);
  } else {
    const pending = await keys.loadPending();
    if (pending && Date.now() - (pending.at || 0) < 15 * 60 * 1000) startNet(pending, true);
    else {
      await keys.dropPending();
      setPhase('unpaired');
    }
  }
  route();
}

boot().then(() => {
  // the first time this phone opens orq, the guide opens by itself (once; «Sesiones» has it after that)
  // (not over a pairing in course: its code expires, and the guide waits for the next opening)
  if (!query.has('selftest') && S.phase !== 'pair_offer' && S.phase !== 'pairing') offerGuide();
}).catch((err) => {
  console.error(err);
  clear(el.view).append(h('div', { class: 'state' }, h('h1', { class: 'state-t', text: 'orq no pudo arrancar' }), h('p', { class: 'state-p', text: String((err && err.message) || err) })));
});
