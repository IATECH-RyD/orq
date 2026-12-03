// The one store. The network layer (or the demo) feeds it messages; views subscribe and read.
// Nothing here touches the DOM.

const CONVERSATION_CAP = 400;
const AGENT_LOG_CAP = 120;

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
  // -- derived from live events
  stream: '',        // the Maestro's text as it is being written
  agentLog: new Map(),   // agent id -> its recent live events
  full: new Map(),       // ticket id -> the whole ticket, as last answered by `ticket.get`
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

/**
 * What needs the person, sorted into the four kinds «Te esperan» shows, the most urgent first:
 * permissions (an agent is stopped), questions of the Maestro's, tickets ready for a decision, and
 * the ones that failed or are stuck.
 */
export function waitingBySection() {
  const permisos = S.decisions.filter((d) => d.kind === 'permiso');
  const preguntas = S.decisions.filter((d) => d.kind !== 'permiso');
  // with its integration asked for it waits for its turn or a lock, not for the person
  const listos = S.tickets.filter((t) => t.state === 'AWAITING_HUMAN' && !t.closed && !t.merge_requested);
  // A failed ticket is closed for orq, but only the person can send it back: it is shown too.
  const fallos = S.tickets.filter((t) => t.state !== 'AWAITING_HUMAN' && t.needs_human && (!t.closed || t.state === 'FAILED'));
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
  S.stream = '';
  S.agentLog = new Map();
  S.full = new Map();
}

/** Start looking at another session: everything of the previous one goes. */
export function setSid(sid) {
  if (sid === S.sid) return;
  S.sid = sid;
  resetSession();
  emit(['sid', 'snapshot', 'sessions']);
}

const STATE_KEYS = ['maestro', 'tickets', 'fleet', 'decisions', 'quota', 'spend', 'notice', 'auto'];

function list(value) {
  return Array.isArray(value) ? value : [];
}

function applySnapshot(m) {
  S.has = true;
  S.cached = !!m.cached;
  S.at = Number(m.at) || 0;
  S.project = m.project || null;
  S.maestro = m.maestro || null;
  const c = m.conversation || {};
  S.conversation = { id: c.id || '', title: c.title || '', events: list(c.events).slice(-CONVERSATION_CAP) };
  S.tickets = list(m.tickets);
  S.fleet = list(m.fleet);
  S.decisions = list(m.decisions);
  S.quota = list(m.quota);
  S.auto = m.auto || null;
  S.spend = m.spend || null;
  S.notice = m.notice || '';
  S.stream = '';
  emit(['snapshot', ...STATE_KEYS, 'conversation']);
}

function applyState(m) {
  const keys = [];
  for (const key of STATE_KEYS) {
    if (!(key in m)) continue;
    const value = m[key];
    S[key] = key === 'maestro' || key === 'spend' || key === 'auto' ? (value || null)
      : key === 'notice' ? (value || '') : list(value);
    keys.push(key);
  }
  if (m.at) S.at = Number(m.at) || S.at;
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
      if (events.length > CONVERSATION_CAP) events.splice(0, events.length - CONVERSATION_CAP);
    }
  } else if (who === 'maestro' || who === 'orq') {
    const events = S.conversation.events;
    if (ev.kind === 'text_delta') {
      S.stream += String(ev.data.text || '');
    } else if (ev.kind !== 'thinking' && ev.kind !== 'usage') {
      if (who === 'maestro' && (ev.kind === 'text' || ev.kind === 'result' || ev.kind === 'exit' || ev.kind === 'error')) {
        S.stream = '';
      }
      events.push(ev);
      if (events.length > CONVERSATION_CAP) events.splice(0, events.length - CONVERSATION_CAP);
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
      S.conversation = { id: m.id || '', title: m.title || '', events: list(m.events).slice(-CONVERSATION_CAP) };
      S.stream = '';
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

/** Keep the whole ticket a `ticket.get` answered, so the screen opens at once next time. */
export function keepFull(ticket) {
  if (ticket && ticket.id) {
    S.full.set(ticket.id, { ...ticket, _summary: (ticketById(ticket.id) || {}).updated || ticket.updated || 0 });
    emit('full', ticket.id);
  }
}
