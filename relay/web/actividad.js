// What goes to the chat and what goes to «Actividad». The chat is only what the person said and what the
// Maestro says to them; everything else the conversation carries (what the Maestro ran, orq's notices to it,
// messages from other sessions, its own log) is kept and read in «Actividad». Nothing here touches the DOM.

/** Same as REGISTRO in src/orq/core/maestro.py: a line of the Maestro's that starts with it is its log. */
export const REGISTRO = '[registro]';
/** How a message from another session starts (core/eventos.py), as core/avisos.py composes it. */
const LETTER = '[mensaje de ';
/** How far from the end of a list still counts as being at its end (px): there, what arrives is followed. */
export const NEAR_END = 80;

const STEPS = new Set(['tool_start', 'tool_end', 'subagent_start', 'subagent_progress', 'subagent_end', 'permission_denied']);
const FENCE = /^(```|~~~)/;

/** A message of the Maestro's in two: `said`, what is for the person, and `log`, its marked lines (without the
 *  mark). A line inside a code block is never a mark. The same rule as maestro.py `split_registro`, and the
 *  same cases (tests/registro_casos.json). */
export function splitRegistro(text) {
  const raw = String(text == null ? '' : text);
  const said = [];
  const log = [];
  let fenced = false;
  for (const line of raw.split('\n')) {
    const bare = line.trimStart();
    if (!fenced && bare.startsWith(REGISTRO)) {
      log.push(bare.slice(REGISTRO.length).trim());
      continue;
    }
    if (FENCE.test(bare)) fenced = !fenced;
    said.push(line);
  }
  if (!log.length) return { said: raw.trim() ? raw : '', log };
  return { said: said.join('\n').replace(/^(\s*\n)+/, '').trimEnd(), log };
}

/** What of a message still being written may show in the chat: the last line may be the mark, half written. */
export function saidSoFar(text) {
  const lines = String(text == null ? '' : text).split('\n');
  const last = lines[lines.length - 1].trimStart();
  if (last && REGISTRO.startsWith(last)) lines.pop();
  return splitRegistro(lines.join('\n')).said;
}

/**
 * A reader of one conversation, fed its events in order: `place(ev)` answers `{chat, act}`, each an item or null.
 * It keeps what an event alone does not say: that the Maestro is writing the hand-over summary orq asked for (for
 * the next Maestro, not for the person), or answering the message that only opens a session («Listo»).
 *
 * chat: `me` | `say` {text} | `artifact` {art} | `bad` {text} | `end`
 * act:  `step` (what the Maestro ran) | `sub` {text} | `notice` {text, letter} | `summary` {text} | `log` {lines}
 *       | `note` {text}
 */
export function createSorter() {
  let summarising = false;
  let opening = false;
  const place = (ev) => {
    const data = (ev && ev.data) || {};
    const kind = ev && ev.kind;
    const chat = (type, more) => ({ chat: { type, ...more }, act: null });
    const act = (type, more) => ({ chat: null, act: { type, ...more } });
    const none = { chat: null, act: null };
    if (STEPS.has(kind)) return act('step');
    if (ev.parent) {
      // a subagent's own words are never what the Maestro said
      return kind === 'text' && data.text ? act('sub', { text: String(data.text) }) : none;
    }
    if (kind === 'user') {
      const text = String(data.text || '');
      if (!data.internal) {
        summarising = false;
        return chat('me', { text });
      }
      if (data.internal === 'relevo') {
        summarising = true;
        return act('note', { text: 'orq pide al Maestro un resumen para el relevo' });
      }
      if (data.internal === 'compactar') return act('note', { text: 'orq pide a la CLI del Maestro que compacte su sesión' });
      if (data.internal === 'apertura') opening = true;
      return act('notice', { text, letter: text.startsWith(LETTER) });
    }
    if (kind === 'text') {
      const text = String(data.text || '');
      if (!text.trim()) return none;
      if (summarising) return act('summary', { text });
      if (opening && /^\s*listo\.?\s*$/i.test(text)) {
        opening = false;
        return act('log', { lines: [text.trim()], ready: true });
      }
      const { said, log } = splitRegistro(text);
      return { chat: said ? { type: 'say', text: said } : null, act: log.length ? { type: 'log', lines: log } : null };
    }
    if (kind === 'status') {
      const art = data.artifact;
      // the Maestro published something for the person to read: it is addressed to them
      if (data.orq && art && typeof art === 'object' && /^A-\d{3,}$/.test(String(art.id || '')) && art.name) return chat('artifact', { art });
      if (data.orq) return act('note', { text: String(ev.summary || '') });
      return data.status === 'compact' ? act('note', { text: 'contexto compactado' }) : none;
    }
    if (kind === 'retry') return act('note', { text: String(ev.summary || 'reintento') });
    // why no answer is coming stays where the person waits for it
    if (kind === 'error') return chat('bad', { text: '! ' + (ev.summary || 'error') });
    if (kind === 'rate_limit') {
      const state = (data.info || {}).status;
      return state && state !== 'allowed' ? act('note', { text: 'cuota: ' + state }) : none;
    }
    if (kind === 'result') {
      summarising = false;
      opening = false;
      return data.ok === false ? chat('bad', { text: '· ' + (ev.summary || data.error || 'el turno terminó con error') }) : chat('end');
    }
    if (kind === 'exit') {
      summarising = false;
      opening = false;
      return data.ok === false
        ? chat('bad', { text: '· ' + (ev.summary || 'el Maestro se cerró') + (data.error ? ': ' + data.error : '') }) : none;
    }
    return none;
  };
  /** Whether what the Maestro is writing now is not for the person. */
  place.aside = () => summarising;
  return place;
}

/** The order each event is left out in when there are too many: 0 what answers orq's own requests (a hand-over
 *  summary, the «Listo» to an opening), 2 what the chat shows, 1 anything else. The computer's `ranks`
 *  (rc/bridge.py), held to the same cases (tests/rango_casos.json). */
export function ranks(events) {
  const place = createSorter();
  return events.map((ev) => {
    const { chat, act } = place(ev);
    return chat && chat.type !== 'end' ? 2 : act && (act.type === 'summary' || act.ready) ? 0 : 1;
  });
}

/** At most `cap` of `events`, as a phone keeps them: what is not the conversation goes first (an answer to orq
 *  before its request), the oldest first, so that hours of orders never push the messages out. The same order as
 *  the computer cuts a picture in (rc/bridge.py `fit_conversation`). */
export function capEvents(events, cap) {
  const extra = events.length - cap;
  if (extra <= 0) return events;
  const rank = ranks(events);
  const drop = new Set(events.map((_, i) => i).sort((a, b) => rank[a] - rank[b] || a - b).slice(0, extra));
  return events.filter((_, i) => !drop.has(i));
}

/** The moments of what «Actividad» holds: one per entry (the end of a tool is part of its start's entry). */
export function activityTimes(events) {
  const place = createSorter();
  const out = [];
  for (const ev of events || []) {
    const { act } = place(ev);
    if (act && ev.kind !== 'tool_end') out.push(Number(ev.ts) || 0);
  }
  return out;
}

// -- what the person has seen of it, per session on this phone ------------------------------------------------
// By the computer's own clock (the last entry's), so that a phone whose clock differs counts the same.

const SEEN_KEY = 'orq.actividad.';

export function seenActivity(sid) {
  try {
    return Number(localStorage.getItem(SEEN_KEY + sid)) || 0;
  } catch {
    return 0;
  }
}

export function markActivity(sid, events) {
  const last = Math.max(0, ...activityTimes(events));
  if (last <= seenActivity(sid)) return;
  try {
    localStorage.setItem(SEEN_KEY + sid, String(last));
  } catch { /* no storage: everything stays «new» */ }
}

export function newActivity(events, sid) {
  const seen = seenActivity(sid);
  return activityTimes(events).filter((ts) => ts > seen).length;
}

export const countLabel = (n) => (n > 99 ? '99+' : String(n));
