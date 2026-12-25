// The link to the relay (protocol §4 to §10): one WebSocket for everything live, and a cookie session
// for files, voice and notices. Orders are closed and signed here with the device's keys and answered
// by a promise that the matching `result` settles. What the PC says arrives in sealed envelopes and is
// opened here: nothing about the session is believed unless it opened with the house key.

import { S, apply, emit, on, setPhase, setLink, setSid, online } from './state.js';
import { capEvents } from './actividad.js';
import * as keys from './keys.js';
import * as seal from './seal.js';
import * as doors from './door.js';
import * as native from './native.js';

const PING_MS = 25000;
const SILENCE_MS = 70000;
/** With the page out of sight this long, the socket closes: the notices (the app's own service, or the
 *  browser's push) cover what happens meanwhile, and the phone stops receiving and opening every event.
 *  Short enough to save the battery, long enough that glancing at another app does not reconnect. */
const REST_MS = 30000;
const ORDER_TIMEOUT_MS = 30000;
const FILE_TIMEOUT_MS = 240000;
const SID_RE = /^[A-Za-z0-9_-]{8,64}$/;
const KEY_RE = /^[0-9a-f]{64}$/;
const VERSION = 2;
/** What a delivery may be shown as (protocol §6). Anything else is only offered to save. */
const MIMES = new Set(['text/plain; charset=utf-8', 'image/png', 'image/jpeg', 'image/gif', 'image/webp', 'video/mp4',
  'video/webm', 'audio/mpeg', 'audio/wav', 'audio/ogg', 'application/pdf']);
/** Opened deliveries kept in memory, so going back to one does not download it again (a document opens the
 *  images it shows from the same artefact too): this many, and while they add up to less than OPEN_BYTES. */
const OPEN_FILES = 12;
const OPEN_BYTES = 200 * 1024 * 1024;
/** An origin of files (protocol §5 `file.get`): a ticket, or an artefact the Maestro published. */
const ARTIFACT_RE = /^A-\d{3,}$/;
const INDEX_PAGES = 12;

export class OrderError extends Error {
  constructor(message, code = '', result = null) {
    super(message);
    this.name = 'OrderError';
    this.code = code;
    this.result = result;      // the PC's whole answer, when it was the PC that said no
  }
}

/** The gateway in front of the relay answers these while it restarts or limits: try again, nothing is broken. */
const passing = (status) => status === 502 || status === 503 || status === 504;
const LATER = 'El relé está ocupado o reiniciándose. Prueba en un momento.';

/** `text`, `image`, `video`, `audio`, `pdf` or `other`, whether the PC sent that or a media type. */
export function fileKind(type, name = '') {
  const t = String(type || '').toLowerCase();
  if (['text', 'image', 'video', 'audio', 'pdf', 'other'].includes(t)) return t;
  if (t.startsWith('text/')) return 'text';
  if (t.startsWith('image/')) return 'image';
  if (t.startsWith('video/')) return 'video';
  if (t.startsWith('audio/')) return 'audio';
  if (t === 'application/pdf') return 'pdf';
  if (!t && /\.(md|txt|json|diff|patch|log|csv|ya?ml|toml|cs|py|js|ts|html|svg|xml)$/i.test(name)) return 'text';
  return 'other';
}

function readLocal(key) {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

function writeLocal(key, value) {
  try {
    if (value == null) localStorage.removeItem(key);
    else localStorage.setItem(key, value);
  } catch { /* private mode: it only costs convenience */ }
}

export function createNet({ creds, pairing = false, preferSid = '' }) {
  let ws = null;
  // A pairing that the relay refuses may be one it already completed (the page was closed before the
  // welcome was kept): one plain hello with the same credentials settles it.
  let fallback = false;
  let stopped = false;
  let welcomed = false;      // this connection got its `welcome`
  let refused = false;       // this connection got an `error` frame
  let attempts = 0;
  let retryTimer = 0;
  let pingTimer = 0;
  let helloTimer = 0;
  let restTimer = 0;
  let resting = false;       // closed on purpose while the page is out of sight
  let lastSeen = 0;
  let lastN = Number(readLocal('orq.n')) || 0;
  let sessionReady = null;   // promise of the cookie session
  let saveTimer = 0;
  const pending = new Map(); // n -> {resolve, reject, timer}
  const overdue = new Map(); // n -> late: orders no longer waited for, whose "no" is still to be said
  let house = null;         // what opens with the house key (seal.house), once the relay handed its wrap
  let pass = '';             // having gone through the door, for as long as the relay said
  let doorFrame = null;      // the relay's challenge, while it waits for the proof
  // the relay's name and this device's door keys, as the last challenge listed them: the fingerprint asked again
  // before a delicate order (`presence`) uses the same key. Kept here: a pass still good brings no challenge.
  let doorInfo = (() => {
    try {
      const kept = JSON.parse(readLocal('orq.door') || 'null');
      return kept && typeof kept.rp === 'string' && Array.isArray(kept.registered) ? kept : null;
    } catch {
      return null;
    }
  })();
  const keepDoor = (rp, registered) => {
    doorInfo = { rp: String(rp || ''), registered: registered.filter((r) => r && typeof r.id === 'string' && typeof r.kind === 'string')
      .map((r) => ({ id: r.id, kind: r.kind })).slice(0, 8) };
    writeLocal('orq.door', JSON.stringify(doorInfo));
  };
  let proving = false;
  let held = false;          // the door is waiting for the person: no reconnecting behind their back
  let frames = Promise.resolve();   // frames are handled one at a time, in the order they came
  const counters = new Map();       // sid + k -> the last envelope counter opened
  const opened = new Map();         // delivery key -> {parts, url, mime}

  const bearer = () => 'Bearer ' + creds.dev + '.' + creds.auth + (pass ? '.' + pass : '');

  // -- socket ------------------------------------------------------------

  function wsUrl() {
    return (location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ws';
  }

  function send(frame) {
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify(frame));
      return true;
    }
    return false;
  }

  function connect() {
    if (stopped) return;
    clearTimeout(retryTimer);
    welcomed = false;
    refused = false;
    setLink('connecting');
    let socket;
    try {
      socket = new WebSocket(wsUrl());
    } catch {
      retry();
      return;
    }
    ws = socket;
    socket.onopen = () => {
      const hello = { t: 'hello', v: VERSION, dev: creds.dev, auth: creds.auth };
      if (pass) hello.pass = pass;
      if (pairing) {
        hello.pair = true;
        hello.name = creds.name || 'Teléfono';
      }
      socket.send(JSON.stringify(hello));
      helloTimer = setTimeout(() => socket.close(), 12000);
    };
    socket.onmessage = (event) => {
      if (socket !== ws || typeof event.data !== 'string') return;
      lastSeen = Date.now();
      let m;
      try {
        m = JSON.parse(event.data);
      } catch {
        return;
      }
      // opening an envelope takes a moment: without the queue a later frame could overtake an earlier one
      frames = frames.then(() => (socket === ws ? handle(m) : undefined)).catch((err) => console.error('[orq] trama', err));
    };
    socket.onclose = (event) => {
      if (socket !== ws) return;
      ws = null;
      doorFrame = null;
      clearTimeout(helloTimer);
      clearInterval(pingTimer);
      failPending('Se cortó la conexión con el relé.');
      if (stopped) return;
      if (refused) return;                 // the relay said why; `handle` already decided what to do
      if (held) {                          // the door waits for the person: `enter()` connects again
        setLink('idle');
        return;
      }
      if (event && event.code === 4001) {  // the house key changed: come back at once for the new one
        attempts = 0;
        retry(300);
        return;
      }
      if (event && event.code === 4002) {  // the pass ran out: back to the door, without waiting
        pass = '';
        keys.dropPass();
        sessionReady = null;
        attempts = 0;
        retry(300);
        return;
      }
      if (!welcomed) probe();
      retry();
    };
    socket.onerror = () => { /* `onclose` follows */ };
  }

  function retry(fixed) {
    if (stopped) return;
    clearTimeout(retryTimer);
    if (hiddenNow()) {                     // nobody is looking: no reconnecting until the page is back
      resting = true;
      setLink('idle');
      return;
    }
    const delay = fixed || Math.min(30000, 1000 * 2 ** Math.min(attempts, 5)) + Math.floor(Math.random() * 400);
    attempts += 1;
    setLink('waiting', Date.now() + delay);
    retryTimer = setTimeout(connect, delay);
  }

  /** Try again now: the person asked, the page came back to the front or the network returned. */
  function kick() {
    if (stopped) return;
    if (resting) {
      if (hiddenNow()) return;
      resting = false;
      attempts = 0;
      connect();
      return;
    }
    if (S.link !== 'waiting') return;
    attempts = 0;
    connect();
  }

  function hiddenNow() {
    return typeof document !== 'undefined' && document.visibilityState === 'hidden';
  }

  /** The page has been out of sight for a while: close the socket until it comes back (battery). */
  function rest() {
    restTimer = 0;
    if (stopped || pairing || held || !hiddenNow()) return;
    resting = true;
    clearTimeout(retryTimer);
    clearInterval(pingTimer);
    clearTimeout(helloTimer);
    const socket = ws;
    ws = null;
    doorFrame = null;
    failPending('La app pasó a segundo plano.');
    setLink('idle');
    if (socket) {
      try {
        socket.close(1000);
      } catch { /* already closing */ }
    }
  }

  /** The socket never opened: an HTTP request tells apart "only from home", "unknown device" and "no relay". */
  async function probe() {
    try {
      const res = await fetch('/session', {
        method: 'POST', headers: { Authorization: bearer() }, credentials: 'same-origin', cache: 'no-store',
      });
      if (stopped || welcomed) return;
      const body = res.status === 403 || res.status === 401 ? await res.json().catch(() => ({})) : {};
      if (res.status === 403) {
        if (body && body.error === 'home_only') setPhase('home_only');
      } else if (res.status === 401 && body && body.error === 'door') {
        /* known, but not through the door: the socket's own answer says what to do */
      } else if (res.status === 401 && !pairing && !fallback) {
        fatal('unauthorized', 'unauthorized', '');
      } else if (res.status === 429) {
        emit('toast', 'El relé recibió demasiados intentos seguidos. Espera un minuto.');
      } else if (res.ok && S.phase === 'home_only') {
        setPhase('ready');
      }
      // 502, 503 and 504 come from the gateway while the relay restarts: the retry already under way is the answer.
    } catch { /* no relay at all: the link state already says so */ }
  }

  function fatal(phase, code, text) {
    stopped = true;
    clearTimeout(retryTimer);
    if (ws) {
      try {
        ws.close();
      } catch { /* closing */ }
    }
    setLink('idle');
    setPhase(phase, code, text);
  }

  // -- the door ----------------------------------------------------------

  /** Answer the relay's challenge with the fingerprint. A refusal leaves the door waiting for `enter()`. */
  async function prove() {
    const frame = doorFrame;
    const socket = ws;
    if (!frame || !socket || proving) return;
    proving = true;
    held = false;
    setPhase('door', 'asking', '');
    try {
      const reply = await doors.prove(frame, creds.dev);
      if (socket === ws && doorFrame === frame) {
        doorFrame = null;                  // a challenge is good once
        if (reply.register) keepDoor(frame.rp, [...(Array.isArray(frame.registered) ? frame.registered : []), reply.register]);
        send(reply);
        setPhase('door', 'checking', '');
      }
    } catch (err) {
      held = true;
      setPhase('door', (err && err.code) || 'failed', (err && err.message) || 'No se pudo usar la huella.');
    } finally {
      proving = false;
    }
  }

  /** The person asks to come in (again): with the challenge at hand if there is one, or a new one. */
  function enter() {
    if (stopped) return;
    if (ws && ws.readyState === WebSocket.OPEN && doorFrame) {
      prove();
      return;
    }
    held = false;
    attempts = 0;
    if (ws) {
      try {
        ws.close();
      } catch { /* closing */ }
    }
    connect();
  }

  /** The relay no longer takes the pass (it expired): go through the door again. */
  function reenter() {
    pass = '';
    keys.dropPass();
    sessionReady = null;
    if (ws) {
      try {
        ws.close();                        // `onclose` reconnects, and the hello without a pass brings the door
      } catch { /* closing */ }
    }
  }

  // -- what arrives ----------------------------------------------------------

  /** The sessions as the views know them: their sealed cards opened into `name` and `project`. */
  async function readSessions(list) {
    const out = [];
    for (const item of Array.isArray(list) ? list : []) {
      if (!item || !SID_RE.test(String(item.sid || ''))) continue;
      let card = { name: '', project: '' };
      if (house && item.kid === house.kid && typeof item.card === 'string') {
        card = await house.card(item.sid, item.card).catch(() => card);
      }
      out.push({ sid: item.sid, pc: item.pc, online: !!item.online, since: item.since, seen: item.seen,
        name: card.name || 'Ordenador', project: card.project || '', home: card.home === true,
        title: typeof card.title === 'string' ? card.title.slice(0, 60) : '' });
    }
    return out;
  }

  /** Open one of the PC's envelopes and handle what is inside. One that does not open is dropped. */
  async function envelope(m) {
    const sid = String(m.sid || '');
    if (!house || !SID_RE.test(sid)) return;
    let got;
    try {
      got = await house.envelope(sid, m);
    } catch {
      return;                              // of an older house key, or not from this PC at all
    }
    const mark = sid + '|' + got.k;
    if (m.cached !== true) {
      // within one start of the PC the counter only grows: an envelope seen before is a replay
      if (got.counter <= (counters.get(mark) || 0)) return;
      counters.set(mark, got.counter);
      if (counters.size > 64) counters.delete(counters.keys().next().value);
    }
    const inner = got.message;
    // only a stored photo may come without a fresh counter: anything else marked so is a replay
    if (m.cached === true && inner.t !== 'snapshot') return;
    inner.sid = sid;
    if (m.cached === true) inner.cached = true;
    else delete inner.cached;
    await handle(inner, true);
  }

  async function handle(m, sealed = false) {
    // From the relay itself, in the clear, only what keeps the link going is taken. The state of the
    // session, and a "yes" to an order, count only out of an envelope that opened with the house key.
    if (!sealed) {
      if (m.t === 'x') return envelope(m);
      const plain = m.t === 'welcome' || m.t === 'door' || m.t === 'error' || m.t === 'ping' || m.t === 'presence'
        || m.t === 'sessions' || m.t === 'woke' || m.t === 'forgot' || m.t === 'app' || (m.t === 'result' && m.ok === false);
      if (!plain) return undefined;
    } else if (m.t === 'welcome' || m.t === 'door' || m.t === 'error' || m.t === 'sessions' || m.t === 'presence' || m.t === 'woke' || m.t === 'forgot' || m.t === 'app' || m.t === 'x') {
      return undefined;                    // those are the relay's to say, not the PC's
    }
    switch (m.t) {
      case 'door': {
        clearTimeout(helloTimer);          // the relay now waits for the proof, up to two minutes
        doorFrame = m;
        if (typeof m.rp === 'string' && Array.isArray(m.registered)) keepDoor(m.rp, m.registered);
        await prove();
        break;
      }
      case 'welcome': {
        clearTimeout(helloTimer);
        if (m.v !== VERSION) {
          fatal('version', 'version', '');
          break;
        }
        welcomed = true;
        held = false;
        attempts = 0;
        if (pairing || fallback) {
          pairing = false;
          fallback = false;
          creds = (await keys.confirmPending()) || creds;
        }
        if (typeof m.pass === 'string' && m.pass) {
          pass = m.pass;
          keys.savePass(pass, Number(m.pass_until) || 0);
          if (native.present) native.keepPass(pass, Number(m.pass_until) || 0); // for the notices' buttons
        } else if (m.door === 'off') {
          pass = '';
          if (native.present) native.keepPass('', 0);
        }
        S.doorOn = m.door !== 'off';
        S.app = m.app && Number.isFinite(Number(m.app.code)) ? { code: Number(m.app.code), name: String(m.app.name || '') } : null;
        try {
          const fresh = await seal.openWrap(creds.seal, creds.dev, m.key || {});
          if (!house || house.kid !== fresh.kid) {
            house = seal.house(fresh);
            counters.clear();
            keys.saveHouse(fresh);
          }
        } catch {
          // the relay knows this phone but did not hand it a house key it can open: nothing would be readable
          fatal('unauthorized', 'unauthorized', 'Este teléfono no tiene la clave de la casa. Emparéjalo de nuevo: orq rc pair.');
          break;
        }
        S.dev = m.dev || creds.dev;
        S.voice = !!m.voice;
        S.pushKey = m.push || '';
        S.sessions = await readSessions(m.sessions);
        S.wake = m.wake === true;
        setPhase('ready');
        setLink('open');
        emit('sessions');
        clearInterval(pingTimer);
        pingTimer = setInterval(() => {
          if (Date.now() - lastSeen > SILENCE_MS && ws) ws.close();
          else send({ t: 'ping' });
        }, PING_MS);
        pickSession();
        sessionReady = null;
        ensureSession().catch(() => {});
        break;
      }
      case 'error': {
        refused = true;
        clearTimeout(helloTimer);
        const text = typeof m.text === 'string' ? m.text : '';
        if (m.code === 'busy') {
          refused = false;                 // nothing wrong with this device: keep trying
        } else if (m.code === 'door') {
          // the proof was not good, or the door is shut for a while: the person decides when to try again
          refused = false;
          held = true;
          pass = '';
          keys.dropPass();
          setPhase('door', 'refused', text || 'El relé no aceptó la huella.');
        } else if (pairing && m.code === 'unauthorized' && !fallback) {
          pairing = false;
          fallback = true;
          refused = false;
          attempts = 0;
        } else if (fallback) {
          await keys.dropPending();
          fatal('pair_failed', 'unauthorized', text);
        } else if (pairing) {
          await keys.dropPending();
          fatal('pair_failed', m.code === 'expired' || m.code === 'version' ? m.code : 'unauthorized', text);
        } else if (m.code === 'version') {
          fatal('version', 'version', text);
        } else if (m.code === 'unauthorized') {
          fatal('unauthorized', 'unauthorized', text);      // the only answer that means "no longer paired"
        } else {
          refused = false;                 // a code this client does not know: keep trying
        }
        break;
      }
      case 'ping':
        break;
      case 'result': {
        const waiting = pending.get(m.n);
        if (!waiting) {
          // no longer waited for: a "yes" shows in the state of the session, a "no" is only here
          const late = overdue.get(m.n);
          if (!late) break;
          overdue.delete(m.n);
          if (!m.ok) late(refusal(m, sealed));
          break;
        }
        pending.delete(m.n);
        clearTimeout(waiting.timer);
        if (m.ok) waiting.resolve(m);
        else waiting.reject(refusal(m, sealed));
        break;
      }
      case 'woke': {
        // the relay's own answer to `wake`: it is the one that acts, the computer is off
        const waiting = pending.get(m.n);
        if (!waiting) break;
        pending.delete(m.n);
        clearTimeout(waiting.timer);
        if (m.ok === true) waiting.resolve(m);
        else waiting.reject(new OrderError(typeof m.error === 'string' && m.error ? m.error.slice(0, 300) : 'El relé no pudo encender el ordenador.', 'relay'));
        break;
      }
      case 'forgot': {
        // the relay's answer to `forget`: it keeps the list of sessions, not the computer
        const waiting = pending.get(m.n);
        if (!waiting) break;
        pending.delete(m.n);
        clearTimeout(waiting.timer);
        if (m.ok === true) waiting.resolve(m);
        else waiting.reject(new OrderError(typeof m.error === 'string' && m.error ? m.error.slice(0, 300) : 'El relé no la quitó.', 'relay'));
        break;
      }
      case 'app':
        // a new app published while this phone is connected (the relay says so at once)
        if (m.app && Number.isFinite(Number(m.app.code))) {
          S.app = { code: Number(m.app.code), name: String(m.app.name || '') };
          emit('app', S.app);
        }
        break;
      case 'sessions':
        S.wake = m.wake === true;
        apply({ t: 'sessions', sessions: await readSessions(m.sessions) });
        if (!S.sessions.some((x) => x.sid === S.sid)) pickSession();
        break;
      default:
        apply(m);
        if (m.t === 'snapshot' || m.t === 'state' || m.t === 'presence') saveSoon();
    }
    return undefined;
  }

  function pickSession() {
    const has = (sid) => sid && S.sessions.some((x) => x.sid === sid);
    const remembered = readLocal('orq.sid');
    const sid = has(preferSid) ? preferSid
      : has(S.sid) ? S.sid
        : has(remembered) ? remembered
          : (S.sessions.find((x) => x.online) || S.sessions[0] || { sid: '' }).sid;
    preferSid = '';
    attach(sid, true);
  }

  /** Look at a session. The relay answers with its stored snapshot and asks the PC for a fresh one. */
  function attach(sid, force = false) {
    if (!sid || !SID_RE.test(sid)) {
      setSid('');
      return;
    }
    const changed = sid !== S.sid;
    if (changed) setSid(sid);
    writeLocal('orq.sid', sid);
    if (changed || force) send({ t: 'attach', sid });
  }

  function failPending(text) {
    for (const [n, waiting] of pending) {
      clearTimeout(waiting.timer);
      waiting.reject(new OrderError(text, 'link'));
      pending.delete(n);
    }
  }

  // -- orders ------------------------------------------------------------

  /** What a `result` that says no rejects with. */
  function refusal(m, sealed) {
    if (sealed) return new OrderError(typeof m.error === 'string' && m.error ? m.error : 'El ordenador rechazó la orden.', 'rejected', m);
    // a "no" in the clear is the relay's (the computer is not there): its words never offer a second, stronger order
    return new OrderError(typeof m.error === 'string' && m.error ? m.error.slice(0, 300) : 'La orden no llegó al ordenador.', 'relay');
  }

  /**
   * Send a signed order. Resolves with the PC's `result`; rejects with its `error` text. One that outlasts `timeout`
   * rejects with code `timeout` and may still be running: `late` is then told if it ends up refused.
   */
  async function order(body, { timeout = ORDER_TIMEOUT_MS, late = null } = {}) {
    if (S.link !== 'open' || !ws) throw new OrderError('Sin conexión con el relé.', 'link');
    if (!online()) throw new OrderError('El ordenador no está conectado.', 'offline');
    const sid = S.sid;
    const n = Math.max(Date.now(), lastN + 1);
    lastN = n;
    writeLocal('orq.n', String(n));
    // closed with this phone's own key, then signed as it travels: the relay can neither read it nor change it
    const text = await seal.closeOrder(creds.seal, sid, creds.dev, n, JSON.stringify(body));
    const sig = await keys.sign(creds.key, sid, creds.dev, n, text);
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        pending.delete(n);
        if (late) overdue.set(n, late);
        reject(new OrderError('El ordenador no contestó a tiempo.', 'timeout'));
      }, timeout);
      pending.set(n, { resolve, reject, timer });
      if (!send({ t: 'order', sid, n, body: text, sig })) {
        clearTimeout(timer);
        pending.delete(n);
        reject(new OrderError('Sin conexión con el relé.', 'link'));
      }
    });
  }

  /** Ask the relay to switch the computer on (Wake-on-LAN). Resolves when the signal left. */
  function wake() {
    if (S.link !== 'open' || !ws) return Promise.reject(new OrderError('Sin conexión con el relé.', 'link'));
    const n = Math.max(Date.now(), lastN + 1);
    lastN = n;
    writeLocal('orq.n', String(n));
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        pending.delete(n);
        reject(new OrderError('El relé no contestó a tiempo.', 'timeout'));
      }, 15_000);
      pending.set(n, { resolve, reject, timer });
      if (!send({ t: 'wake', n })) {
        clearTimeout(timer);
        pending.delete(n);
        reject(new OrderError('Sin conexión con el relé.', 'link'));
      }
    });
  }

  /** Ask the relay to take an offline session out of the list. Resolves when it did. */
  function forget(sid) {
    if (S.link !== 'open' || !ws) return Promise.reject(new OrderError('Sin conexión con el relé.', 'link'));
    const n = Math.max(Date.now(), lastN + 1);
    lastN = n;
    writeLocal('orq.n', String(n));
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        pending.delete(n);
        reject(new OrderError('El relé no contestó a tiempo.', 'timeout'));
      }, 15_000);
      pending.set(n, { resolve, reject, timer });
      if (!send({ t: 'forget', sid, n })) {
        clearTimeout(timer);
        pending.delete(n);
        reject(new OrderError('Sin conexión con el relé.', 'link'));
      }
    });
  }

  // -- HTTP with the cookie ---------------------------------------------

  /** `POST /session` once: after it, files, voice and notices go with the cookie. */
  function ensureSession() {
    if (!sessionReady) {
      sessionReady = fetch('/session', {
        method: 'POST', headers: { Authorization: bearer() }, credentials: 'same-origin', cache: 'no-store',
      }).then(async (res) => {
        if (res.status === 401) {
          const why = await res.json().catch(() => ({}));
          if (why && why.error === 'door') {
            reenter();
            throw new OrderError('Hay que volver a entrar con la huella.', 'door');
          }
        }
        if (res.status === 401 && !pairing && !fallback) {
          fatal('unauthorized', 'unauthorized', '');
          throw new OrderError('Este teléfono ya no está emparejado.', 'unauthorized');
        }
        if (passing(res.status)) throw new OrderError(LATER, 'later');
        if (!res.ok) throw new OrderError(res.status === 403 ? 'Solo desde casa o la VPN.' : 'El relé no abrió la sesión.', 'session');
        return true;
      }).catch((err) => {
        sessionReady = null;
        throw err instanceof OrderError ? err : new OrderError('No se pudo llegar al relé.', 'link');
      });
    }
    return sessionReady;
  }

  async function withSession(request) {
    await ensureSession();
    let res = await request();
    if (res.status === 401) {       // the cookie was lost: one more try with a new one
      sessionReady = null;
      await ensureSession();
      res = await request();
    }
    return res;
  }

  // Deliveries already opened: the relay keeps the file, the phone keeps its key, so they open with the PC off.
  function seenFiles() {
    try {
      return JSON.parse(readLocal('orq.files') || '{}') || {};
    } catch {
      return {};
    }
  }

  function rememberFile(id, info) {
    const seen = seenFiles();
    delete seen[id];
    seen[id] = { key: info.key, name: info.name, type: info.type, mime: info.mime, bytes: info.bytes };
    const ids = Object.keys(seen);
    for (const old of ids.slice(0, Math.max(0, ids.length - 150))) delete seen[old];
    writeLocal('orq.files', JSON.stringify(seen));
  }

  /** Download a sealed delivery and open it with the house key. Kept in memory for the last few. */
  async function openFile(sid, key, mime) {
    const had = opened.get(key);
    if (had) {
      opened.delete(key);
      opened.set(key, had);                // most recently used last
      return had;
    }
    if (!house) throw new OrderError('Falta la clave de la casa.', 'file');
    const got = await withSession(() => fetch('/f/' + sid + '/' + key, { credentials: 'same-origin' }));
    if (passing(got.status)) throw new OrderError(LATER, 'later');
    if (!got.ok || !got.body) throw new OrderError('El relé no tiene ese archivo ahora.', 'file');
    if (Number(got.headers.get('Content-Length')) > seal.FILE_LIMIT + 4096 * 1024) {
      got.body.cancel().catch(() => {});
      throw new OrderError('Es demasiado grande para abrirlo en el teléfono: míralo en el ordenador.', 'file');
    }
    let parts;
    try {
      parts = await house.file(got.body);
    } catch (err) {
      throw new OrderError(err instanceof seal.SealError ? err.message : 'No se pudo abrir el archivo.', 'file');
    }
    const entry = { parts, mime, url: URL.createObjectURL(new Blob(parts, { type: mime })), bytes: parts.reduce((n, p) => n + (p.byteLength || p.size || 0), 0) };
    opened.set(key, entry);
    const held = () => [...opened.values()].reduce((n, e) => n + (e.bytes || 0), 0);
    while (opened.size > OPEN_FILES || (opened.size > 1 && held() > OPEN_BYTES)) {
      const [oldKey, old] = opened.entries().next().value;
      opened.delete(oldKey);
      URL.revokeObjectURL(old.url);
    }
    return entry;
  }

  /**
   * Ask the PC for a delivery, download it from the relay and open it (protocol §6). Returns the file
   * ready to show: `url` is a `blob:` address of the opened bytes, which never leave the phone.
   */
  async function file(origin, name) {
    const sid = S.sid;
    const id = sid + '|' + origin + '|' + name;
    let info;
    try {
      // a ticket's delivery or an artefact of the Maestro's: the PC picks it from that origin's own list
      const from = ARTIFACT_RE.test(origin) ? { artifact: origin } : { ticket: origin };
      info = (await order({ op: 'file.get', ...from, name }, { timeout: FILE_TIMEOUT_MS })).file || {};
    } catch (err) {
      info = (err.code === 'offline' || err.code === 'link' || err.code === 'timeout') ? seenFiles()[id] : null;
      if (!info) throw err;
    }
    if (!KEY_RE.test(String(info.key || '')) || !SID_RE.test(sid)) throw new OrderError('El ordenador no dio una entrega válida.', 'file');
    rememberFile(id, info);
    const shown = String(info.name || name);
    const mime = MIMES.has(info.mime) ? info.mime : 'application/octet-stream';
    const entry = await openFile(sid, info.key, mime);
    return {
      name: shown,
      kind: mime === 'application/octet-stream' ? 'other' : fileKind(info.type, shown),
      bytes: Number(info.bytes) || 0,
      mime,
      url: entry.url,
      text: () => new Blob(entry.parts).text(),
      /** Keep it outside the app: the browser's own download, or the phone's downloads folder inside the app. */
      save: () => (native.present ? native.save(shown.split('/').pop() || 'archivo', mime, entry.parts) : null),
    };
  }

  /**
   * The index of everything left for the person (protocol §5 `artifact.list`), every page. Returns
   * `{rows, total, capped, mark}`; the caller keeps it for when the PC is off (`keepIndex`).
   */
  async function artifacts() {
    const rows = [];
    let offset = 0;
    let last = null;
    for (let page = 0; page < INDEX_PAGES && offset != null; page++) {
      last = await order({ op: 'artifact.list', offset });
      for (const row of Array.isArray(last.artifacts) ? last.artifacts : []) if (row && typeof row.name === 'string' && row.origin) rows.push(row);
      offset = Number.isInteger(last.next) && last.next > offset ? last.next : null;
    }
    return { rows, total: Number(last && last.total) || rows.length, capped: !!(last && last.capped), mark: (last && last.mark) || null };
  }

  /** Recorded audio to text (protocol §8). Rejects with code `voice` when there is no voice service. */
  async function voice(blob) {
    const type = String(blob.type || 'audio/webm').split(';')[0];
    const res = await withSession(() => fetch('/voice', {
      method: 'POST', body: blob, headers: { 'Content-Type': type }, credentials: 'same-origin',
    }));
    const body = await res.json().catch(() => null);
    // The relay's own 503 says, in JSON, that there is no voice service. Any other 502/503/504 is the gateway.
    if (res.status === 503 && body && body.ok === false) throw new OrderError(body.error || 'La voz no está disponible ahora.', 'voice');
    if (passing(res.status)) throw new OrderError(LATER, 'later');
    if (!res.ok || !body || !body.ok) throw new OrderError((body && body.error) || 'No se pudo transcribir el audio.', 'voice-error');
    return String(body.text || '');
  }

  async function postJson(path, data) {
    const res = await withSession(() => fetch(path, {
      method: 'POST', body: JSON.stringify(data), headers: { 'Content-Type': 'application/json' }, credentials: 'same-origin',
    }));
    if (passing(res.status)) throw new OrderError(LATER, 'later');
    if (!res.ok) throw new OrderError('El relé no aceptó la petición.', 'http');
    return true;
  }

  async function pushKey() {
    if (S.pushKey) return S.pushKey;
    const res = await withSession(() => fetch('/push/key', { credentials: 'same-origin' }));
    const body = await res.json().catch(() => ({}));
    return String(body.key || '');
  }

  // -- the last picture, kept on the phone --------------------------------

  function saveSoon() {
    if (saveTimer || !S.has) return;
    saveTimer = setTimeout(save, 8000);
  }

  function save() {
    clearTimeout(saveTimer);
    saveTimer = 0;
    if (!S.has || !S.sid) return;
    const snapshot = {
      t: 'snapshot', v: VERSION, sid: S.sid, at: S.at, project: S.project, maestro: S.maestro,
      // as a picture of the computer: the last 120 and the messages before them (with no relay, this is all there is)
      conversation: { ...S.conversation, events: capEvents(S.conversation.events, 180) },
      tickets: S.tickets, fleet: S.fleet, decisions: S.decisions, quota: S.quota, auto: S.auto, spend: S.spend, notice: S.notice, artifacts: S.artifactsMark,
    };
    keys.idbSet('last', { sid: S.sid, sessions: S.sessions, snapshot }).catch(() => {});
  }

  /** Show what the phone last saw while the relay is being reached. */
  async function restore() {
    try {
      const last = await keys.idbGet('last');
      if (!last || !last.sid || S.has) return;
      S.sessions = (last.sessions || []).map((x) => ({ ...x, online: false }));
      setSid(last.sid);
      apply({ ...last.snapshot, cached: true });
      emit('sessions');
    } catch { /* nothing kept */ }
  }

  const offStore = on((changed) => {
    if (changed.has('conversation') || changed.has('ev')) saveSoon();
  });
  const onHide = () => {
    if (document.visibilityState === 'hidden') {
      save();
      clearTimeout(restTimer);
      restTimer = setTimeout(rest, REST_MS);
    } else {
      clearTimeout(restTimer);
      restTimer = 0;
      kick();
    }
  };
  document.addEventListener('visibilitychange', onHide);
  window.addEventListener('online', kick);

  return {
    demo: false,
    async start() {
      stopped = false;
      const door = await keys.loadPassUntil();
      pass = door.pass;
      // the notices' buttons need it too, also when the app opens with a pass that is still good (handing
      // it over only after a fresh fingerprint left the buttons without one)
      if (pass && native.present) native.keepPass(pass, door.until);
      const kept = await keys.loadHouse();
      if (kept) house = seal.house(kept);
      if (!pairing) await restore();
      connect();
    },
    stop() {
      stopped = true;
      clearTimeout(retryTimer);
      clearTimeout(restTimer);
      clearInterval(pingTimer);
      offStore();
      document.removeEventListener('visibilitychange', onHide);
      window.removeEventListener('online', kick);
      failPending('Se cerró la conexión.');
      if (ws) {
        try {
          ws.close();
        } catch { /* closing */ }
      }
      setLink('idle');
    },
    kick,
    enter,
    attach,
    order,
    /** The fingerprint again before a delicate order (door.js `presence`): checked on this phone only. */
    presence: () => doors.presence(doorInfo),
    wake,
    forget,
    file,
    artifacts,
    voice,
    ensureSession,
    pushKey,
    pushSubscribe: (subscription) => postJson('/push/subscribe', subscription),
    pushUnsubscribe: (subscription) => postJson('/push/unsubscribe', subscription),
    forgetLocal: () => {
      writeLocal('orq.files', null);
      writeLocal('orq.door', null);
      doorInfo = null;
      for (const entry of opened.values()) URL.revokeObjectURL(entry.url);
      opened.clear();
      return keys.idbDel('last').catch(() => {});
    },
  };
}
