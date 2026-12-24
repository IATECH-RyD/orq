// The one store. The network layer (or the demo) feeds it messages; views subscribe and read.
// Nothing here touches the DOM.

import { capEvents } from './actividad.js';

const CONVERSATION_CAP = 400;
const AGENT_LOG_CAP = 120;
/** The Maestro's events after which what it was writing is no longer being written. */
const ENDS_STREAM = new Set(['text', 'result', 'exit', 'error']);

export const S = {
  demo: false,
  // boot | unpaired | insecure | pair_offer | pairing | pair_failed | door | ready | home_only | unauthorized | version | busy
  phase: 'boot',
  // why, in the relay's words: unauthorized | expired | version | malformed. For `door`: asking | checking |
  // cancelled | refused | closed | unsupported | failed
  phaseCode: '',
  phaseText: '',     // the sentence the relay sent with it, if any
  // idle | connecting | open | waiting (will retry at `retryAt`)
  link: 'idle',
  retryAt: 0,
  dev: '',
  voice: false,
  pushKey: '',
  doorOn: true,      // the relay asks for the fingerprint to get in
  app: null,         // the Android app the relay hands out: {code, name}
  sessions: [],
  wake: false,       // the relay can switch this phone's computer on (Wake-on-LAN)
  sid: '',
  // -- what the attached session looks like
  has: false,        // a snapshot of this session has arrived
  cached: false,     // ...and it is the relay's stored copy, not a fresh one
  at: 0,             // when the PC took it
  project: null,
  maestro: null,
  conversation: { id: '', title: '', events: [] },
  tickets: [],
  fleet: [],
  decisions: [],
  quota: [],
  auto: null,        // {resume, held: [{name, until, tickets, maestro}], pilot}: what orq does by itself (quota, autopilot)
  spend: null,
  notice: '',
  // what an orq before these sends none of (null then, and the phone does not show them):
  pleno: null,       // full power: {active, may_on, max_hours, trail, id, by, start, until, objective}
  todo: null,        // «Te toca»: {rev, updated, note, steps: [{n, text, done, done_by, done_at}]}
  batch: null,       // «Integrar todos»: {candidates, last: {batch, at, text, failed, stopped} | null}
  // -- derived from live events
  stream: '',        // the Maestro's text as it is being written
  streamAt: 0,       // ...and the time of its last piece, by the computer's clock
  agentLog: new Map(),   // agent id -> its recent live events
  full: new Map(),       // ticket id -> the whole ticket, as last answered by `ticket.get`
  // -- artefacts (protocol §5 `artifact.list`)
  artifactsMark: null,   // {count, last}: changes when the index on the PC changes
  index: null,           // {rows, total, capped, mark, at, cached}: the index as last received (or kept on this phone)
};

const listeners = new Set();

/** Subscribe to changes. `fn(keys, payload)`: `keys` is a Set of what changed. Returns the unsubscriber. */
export function on(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

export function emit(keys, payload) {
  const set = keys instanceof Set ? keys : new Set(Array.isArray(keys) ? keys : [keys]);
  for (const fn of [...listeners]) {
    try {
      fn(set, payload);
    } catch (err) {
      console.error('[orq] un oyente falló', err);
    }
  }
}

export function setPhase(phase, code = '', text = '') {
  S.phase = phase;
  S.phaseCode = code;
  S.phaseText = text;
  emit('phase');
}

export function setLink(link, retryAt = 0) {
  S.link = link;
  S.retryAt = retryAt;
  emit('link');
}

// -- selectors -----------------------------------------------------------

export const session = () => S.sessions.find((x) => x.sid === S.sid) || null;
export const online = () => !!(session() && session().online);
/** Orders only make sense with the relay connected and the PC behind it. */
export const canOrder = () => S.phase === 'ready' && S.link === 'open' && online();
export const ticketById = (id) => S.tickets.find((t) => t.id === id) || null;
export const agentById = (id) => S.fleet.find((a) => a.id === id) || null;
export const maestroAgent = () => S.fleet.find((a) => a.conversation) || null;
export const agentsOf = (ticketId) => S.fleet.filter((a) => a.ticket === ticketId);
export const waitingTickets = () => S.tickets.filter((t) => t.needs_human && !t.closed);
export const waitingCount = () => waitingTickets().length + S.decisions.length;

/** Grave findings without a citation orq could verify: nobody approved it, so it is not «listo» (models.waiting_for). */
const unverified = (t) => !!t.waiting_for && t.waiting_for.kind === 'unverified';

/** The name of the «Te esperan» tab for a screen reader: its badge is only drawn. */
export const waitingTabLabel = (count) => (count ? `Te esperan, ${count} ${count === 1 ? 'cosa' : 'cosas'}` : 'Te esperan');

/**
 * What needs the person, sorted into the four kinds «Te esperan» shows, the most urgent first:
 * permissions (an agent is stopped), questions of the Maestro's, tickets ready for a decision, and
 * the ones that failed or are stuck.
 */
export function waitingBySection() {
  const permisos = S.decisions.filter((d) => d.kind === 'permiso');
  const preguntas = S.decisions.filter((d) => d.kind !== 'permiso');
  // with its integration asked for it waits for its turn or a lock, not for the person
  const listos = S.tickets.filter((t) => t.state === 'AWAITING_HUMAN' && !t.closed && !t.merge_requested && !unverified(t));
  // A failed ticket is closed for orq, but only the person can send it back: it is shown too.
  const fallos = S.tickets.filter((t) => (t.state !== 'AWAITING_HUMAN' || (unverified(t) && !t.merge_requested))
    && t.needs_human && (!t.closed || t.state === 'FAILED'));
  return { permisos, preguntas, listos, fallos };
}

/** Tickets whose integration was asked for (waiting for their turn or a lock) or is running: nothing to
 *  decide, but the person wants to see them go in. Running first. */
export function integrating() {
  const rank = (t) => (t.merge && t.merge.phase === 'running' ? 0 : 1);
  return S.tickets.filter((t) => !t.closed && (t.state === 'MERGING' || t.merge_requested))
    .sort((a, b) => rank(a) - rank(b) || String(a.id).localeCompare(String(b.id), undefined, { numeric: true }));
}

/** The step of an integration that runs now, or null. */
export function mergeNow(t) {
  const steps = t && t.merge && Array.isArray(t.merge.steps) ? t.merge.steps : [];
  return steps.find((s) => s && s.state === 'run') || null;
}

/** The tickets an agent is stopped on, waiting for a permission. */
export function permissionTickets() {
  const ids = new Set();
  for (const d of S.decisions) if (d.kind === 'permiso') for (const id of d.tickets || []) ids.add(String(id));
  return ids;
}
export const liveAgents = () => S.fleet.filter((a) => a.live && !a.parent && !a.conversation);

/** Open tickets, and the ones finished a moment ago so that the person sees them land. */
export function shownTickets(now = Date.now() / 1000) {
  return S.tickets.filter((t) => !t.closed || (t.state === 'DONE' && now - (t.updated || 0) < 180));
}

// -- messages ------------------------------------------------------------

function resetSession() {
  S.has = false;
  S.cached = false;
  S.at = 0;
  S.project = null;
  S.maestro = null;
  S.conversation = { id: '', title: '', events: [] };
  S.tickets = [];
  S.fleet = [];
  S.decisions = [];
  S.quota = [];
  S.auto = null;
  S.spend = null;
  S.notice = '';
  S.pleno = null;
  S.todo = null;
  S.batch = null;
  clearStream();
  S.agentLog = new Map();
  S.full = new Map();
  S.artifactsMark = null;
  S.index = null;
}

/** Start looking at another session: everything of the previous one goes. */
export function setSid(sid) {
  if (sid === S.sid) return;
  S.sid = sid;
  resetSession();
  emit(['sid', 'snapshot', 'sessions']);
}

const STATE_KEYS = ['maestro', 'tickets', 'fleet', 'decisions', 'quota', 'spend', 'notice', 'auto', 'pleno', 'todo', 'batch'];
/** The keys that hold one object (or null), not a list. */
const OBJECT_KEYS = new Set(['maestro', 'spend', 'auto', 'pleno', 'todo', 'batch']);
const objectOr = (value) => (value && typeof value === 'object' && !Array.isArray(value) ? value : null);

function list(value) {
  return Array.isArray(value) ? value : [];
}

// A publication reaches the phone twice with two clocks (the note live, and the one saved in the transcript): it
// is one, by its artefact and version.
const eventKey = (e) => {
  const art = e.kind === 'status' && e.data && e.data.artifact;
  if (art) return `artifact|${art.id}|${art.version}`;
  return `${e.ts}|${e.kind}|${e.agent_id}|${e.parent || ''}|${(e.data && e.data.id) || ''}`;
};

/** The events held and those of a new picture, each once, in order. */
function joined(held, fresh) {
  if (!held.length) return fresh;
  if (!fresh.length) return held;        // a picture that brings nothing takes nothing away
  const have = new Set(fresh.map(eventKey));
  const kept = held.filter((e) => !have.has(eventKey(e)));
  // fresh first: what was only seen live (the end of a tool, an exit) stays behind what has its same time
  return kept.length ? [...fresh, ...kept].sort((a, b) => (a.ts || 0) - (b.ts || 0)) : fresh;
}

function clearStream() {
  S.stream = '';
  S.streamAt = 0;
}

/** Whether `fresh` brings the Maestro's text or the end of its turn that came after what is being written: an
 *  event this phone did not have yet, no older than the last piece of it. */
function written(fresh, held) {
  const have = new Set(held.map(eventKey));
  return fresh.some((e) => e.agent_id === 'maestro' && !e.parent && ENDS_STREAM.has(e.kind)
    && (e.ts || 0) >= S.streamAt && !have.has(eventKey(e)));
}

function applySnapshot(m) {
  S.has = true;
  S.cached = !!m.cached;
  S.at = Number(m.at) || 0;
  S.project = m.project || null;
  S.maestro = m.maestro || null;
  const c = m.conversation || {};
  const events = list(c.events);
  // The picture brings the last events of the conversation, and of its saved transcript only: of the same
  // conversation, what this phone already had stays, so that nothing the person is reading goes away.
  const same = !!c.id && c.id === S.conversation.id;
  const held = same ? S.conversation.events : [];
  // What the Maestro is writing stays too, until the picture says it is over or already brings it.
  if (!same || !(S.maestro && S.maestro.busy) || written(events, held)) clearStream();
  S.conversation = { id: c.id || '', title: c.title || '', events: capEvents(joined(held, events), CONVERSATION_CAP) };
  S.tickets = list(m.tickets);
  S.fleet = list(m.fleet);
  S.decisions = list(m.decisions);
  S.quota = list(m.quota);
  S.auto = m.auto || null;
  S.spend = m.spend || null;
  S.notice = m.notice || '';
  S.pleno = objectOr(m.pleno);
  S.todo = objectOr(m.todo);
  S.batch = objectOr(m.batch);
  S.artifactsMark = m.artifacts || null;
  emit(['snapshot', ...STATE_KEYS, 'conversation', 'artifacts']);
}

function applyState(m) {
  const keys = [];
  for (const key of STATE_KEYS) {
    if (!(key in m)) continue;
    const value = m[key];
    S[key] = OBJECT_KEYS.has(key) ? objectOr(value)
      : key === 'notice' ? (value || '') : list(value);
    keys.push(key);
  }
  if (m.at) S.at = Number(m.at) || S.at;
  if ('artifacts' in m) {
    S.artifactsMark = m.artifacts || null;
    keys.push('artifacts');
  }
  if (keys.length) {
    S.cached = false;
    emit(keys);
  }
}

/** What an event says about its agent right now, so cards move before the next `state` arrives. */
function hint(target, ev) {
  if (!target) return false;
  const kind = ev.kind;
  const busy = target.state === 'HERRAMIENTA' || target.state === 'SUBAGENTE';
  if (kind === 'tool_start') {
    target.state = 'HERRAMIENTA';
    target.activity = ev.summary || target.activity;
    if (typeof target.tools === 'number') target.tools += 1;
  } else if (kind === 'tool_end') {
    if (target.state === 'HERRAMIENTA') {
      target.state = 'PENSANDO';
      target.activity = 'revisa el resultado';
    }
  } else if (kind === 'text_delta' || kind === 'thinking') {
    if (busy) return false;
    target.state = 'PENSANDO';
    target.activity = kind === 'thinking' ? 'piensa' : 'escribe';
  } else if (kind === 'user') {
    target.state = 'PENSANDO';
    target.activity = 'leyó el mensaje';
  } else {
    return false;
  }
  if ('live' in target) target.live = true;
  if ('busy' in target) target.busy = true;
  return true;
}

function applyEv(ev) {
  if (!ev || typeof ev !== 'object' || !ev.kind) return;
  if (!ev.data || typeof ev.data !== 'object') ev.data = {};
  const who = ev.agent_id || '';
  const keys = ['ev'];
  // An event with `parent` comes from a CLI's own subagent: it is never its owner's own text.
  const sub = !!ev.parent;
  if ((who === 'maestro' || who === 'orq') && sub) {
    if (ev.kind !== 'text_delta' && ev.kind !== 'thinking' && ev.kind !== 'usage') {
      const events = S.conversation.events;
      events.push(ev);
      if (events.length > CONVERSATION_CAP) S.conversation.events = capEvents(events, CONVERSATION_CAP);
    }
  } else if (who === 'maestro' || who === 'orq') {
    const events = S.conversation.events;
    if (ev.kind === 'text_delta') {
      S.stream += String(ev.data.text || '');
      S.streamAt = Number(ev.ts) || 0;
    } else if (ev.kind !== 'thinking' && ev.kind !== 'usage') {
      if (who === 'maestro' && ENDS_STREAM.has(ev.kind)) clearStream();
      events.push(ev);
      if (events.length > CONVERSATION_CAP) S.conversation.events = capEvents(events, CONVERSATION_CAP);
    }
    if (who === 'maestro') {
      if (hint(S.maestro, ev)) keys.push('maestro');
      hint(maestroAgent(), ev);
    }
  } else if (who) {
    let log = S.agentLog.get(who);
    if (!log) S.agentLog.set(who, (log = []));
    const last = log[log.length - 1];
    if (ev.kind === 'text_delta' && last && last.kind === 'text_delta' && (last.parent || null) === (ev.parent || null)) {
      last.data.text = String(last.data.text || '') + String(ev.data.text || '');
      last.ts = ev.ts;
    } else {
      // The whole text replaces what was shown of it while it was being written.
      if (ev.kind === 'text' && last && last.kind === 'text_delta' && (last.parent || null) === (ev.parent || null)) log.pop();
      log.push(ev.kind === 'text_delta' ? { ...ev, data: { ...ev.data } } : ev);
      if (log.length > AGENT_LOG_CAP) log.splice(0, log.length - AGENT_LOG_CAP);
    }
    if (!sub && hint(agentById(who), ev)) keys.push('fleet');
  }
  emit(keys, ev);
}

/** Apply one message from the PC or the relay. Messages of another session are dropped. */
export function apply(m) {
  if (!m || typeof m !== 'object') return;
  const forThis = !m.sid || m.sid === S.sid;
  switch (m.t) {
    case 'snapshot':
      if (forThis) applySnapshot(m);
      break;
    case 'state':
      if (forThis && S.has) applyState(m);
      break;
    case 'ev':
      if (forThis && S.has) applyEv(m.ev);
      break;
    case 'conversation':
      if (!forThis) break;
      S.conversation = { id: m.id || '', title: m.title || '', events: capEvents(list(m.events), CONVERSATION_CAP) };
      clearStream();
      emit('conversation');
      break;
    case 'presence': {
      const item = S.sessions.find((x) => x.sid === m.sid);
      if (item) {
        item.online = !!m.online;
        if (m.since != null) item.since = m.since;
        if (m.seen != null) item.seen = m.seen;
        emit(['sessions', 'presence']);
      }
      break;
    }
    case 'sessions':
      S.sessions = list(m.sessions);
      emit('sessions');
      break;
    case 'notice':
      emit('notice-msg', m);
      break;
    default:
      break;
  }
}

/** Keep the index of artefacts an `artifact.list` answered (or this phone kept): `index` is told to the views. */
export function keepIndex(index) {
  S.index = index ? { ...index, at: index.at || Date.now() / 1000 } : null;
  emit('index');
}

/** Keep the whole ticket a `ticket.get` answered, so the screen opens at once next time. */
export function keepFull(ticket) {
  if (ticket && ticket.id) {
    S.full.set(ticket.id, { ...ticket, _summary: (ticketById(ticket.id) || {}).updated || ticket.updated || 0 });
    emit('full', ticket.id);
  }
}
