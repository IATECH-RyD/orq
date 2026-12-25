// «Actividad»: everything the chat leaves out, in the order it happened: what the Maestro ran (the order in
// sight, its result folded), orq's notices to it, messages from other sessions, orq's notes and the Maestro's
// log, with a live card for every ticket that comes up. Opened from the menu of the Maestro's card in the chat.

import { h, icon, clear, fmtClock, fmtMoney, shorten } from '../dom.js';
import { S, ticketById } from '../state.js';
import { ticketPill, whoLine, kindLabel, emptyState } from '../ui.js';
import { route } from './esquema.js';
import { waitLine } from './ticket.js';
import { createSorter, seenActivity, markActivity } from '../actividad.js';
import { atEnd, placeOf, goBackTo, itemKey } from '../lugar.js';

const places = new Map();

function stamp(ts) {
  return h('time', { class: 'when', text: fmtClock(ts) });
}

function detail(value, limit = 2400) {
  if (value == null || value === '') return '';
  let text = typeof value === 'string' ? value : JSON.stringify(value, null, 2);
  if (text.length > limit) text = text.slice(0, limit) + `\n… (${text.length} caracteres)`;
  return text;
}

export function mount(root, ctx) {
  const scroller = ctx.scroller;
  const log = h('div', { class: 'conv-log act-log' });
  root.append(h('div', { class: 'conv actividad' }, log));

  let sort = createSorter();
  let group = null;                  // the open group of orders
  const tools = new Map();           // tool call id -> its row
  const tickets = new Map();         // ticket id -> card
  const awaiting = new Map();        // ticket id mentioned before the ticket arrived -> anchor
  let shown = '';
  let since = 0;                     // the last entry seen before this visit
  let marked = false;                // the «new since your last visit» line is drawn

  function push(el, ev) {
    group = null;
    el.dataset.k = itemKey(ev);
    log.append(el);
    return el;
  }

  /** Before the first entry that is new since the last visit, a line says so. */
  function markNew(ev) {
    if (marked || !since || !(Number(ev.ts) > since)) return;
    marked = true;
    group = null;
    log.append(h('div', { class: 'act-new', role: 'separator' }, h('span', { text: 'Nuevo desde tu última visita' })));
  }

  function line(cls, text, ev, label) {
    return push(h('div', { class: 'cline ' + cls }, label ? h('span', { class: 'orq-msg-l', text: label }) : null,
      h('span', { class: 'cline-t', text }), ev.ts ? stamp(ev.ts) : null), ev);
  }

  function folded(label, short, text, ev) {
    return push(h('details', { class: 'orq-msg' },
      h('summary', null, h('span', { class: 'orq-msg-l', text: label }), h('span', { class: 'orq-msg-s', text: shorten(short, 110) }), stamp(ev.ts)),
      h('p', { class: 'orq-msg-b', text: text.length > 3000 ? text.slice(0, 3000) + '…' : text })), ev);
  }

  // -- orders ------------------------------------------------------------

  function actRow(ev, cls, text) {
    if (!group) {
      const rows = h('div', { class: 'acts-rows' });
      const el = push(h('div', { class: 'acts' }, rows), ev);
      group = { el, rows };
    }
    const body = h('pre', { class: 'act-d', hidden: true });
    const mark = h('i', { class: 'act-m' });
    const row = h('div', { class: 'act ' + cls },
      h('button', { type: 'button', class: 'act-h', on: { click: () => { if (body.textContent) body.hidden = !body.hidden; } } },
        mark, h('span', { class: 'act-t', text: shorten(text, 600) }), stamp(ev.ts)),
      body);
    group.rows.append(row);
    return { row, body };
  }

  function step(ev) {
    const data = ev.data || {};
    const sub = ev.parent ? ' sub' : '';
    if (ev.kind === 'tool_start') {
      const item = actRow(ev, 'run' + sub, ev.summary || data.name || 'herramienta');
      item.body.textContent = detail(data.input);
      if (data.id) tools.set(data.id, item);
      if (!ev.parent) mention((ev.summary || '') + ' ' + detail(data.input, 600), group.el);
    } else if (ev.kind === 'tool_end') {
      const item = tools.get(data.id);
      if (item) {
        tools.delete(data.id);
        item.row.classList.remove('run');
        item.row.classList.add(data.is_error ? 'bad' : 'ok');
        const out = detail(data.output);
        if (out) item.body.textContent += (item.body.textContent ? '\n\n' : '') + (data.is_error ? '✗ ' : '→ ') + out;
      } else if (data.is_error) {
        actRow(ev, 'bad' + sub, shorten(data.output || ev.summary || 'la herramienta falló', 200));
      }
    } else if (ev.kind === 'subagent_start') {
      actRow(ev, 'sub ok', `subagente ${data.role || ''}: ${data.description || ev.summary || ''}`);
    } else if (ev.kind === 'subagent_end') {
      actRow(ev, 'sub ok', `subagente terminado${data.status ? ' (' + data.status + ')' : ''}`);
    } else if (ev.kind === 'permission_denied') {
      actRow(ev, 'warn' + sub, 'denegado: ' + (ev.summary || data.tool || ''));
    }
  }

  // A turn that ended has no tool still running. The saved transcript keeps when a tool started but not
  // when it ended, so without this a conversation opened later would show every tool spinning.
  function settleTools() {
    for (const item of tools.values()) {
      item.row.classList.remove('run');
      item.row.classList.add('ok');
    }
    tools.clear();
  }

  // -- tickets -----------------------------------------------------------

  function ticketCard(id) {
    const el = h('a', { class: 'ctk', href: route('ticket', id) });
    const update = () => {
      const t = ticketById(id);
      clear(el);
      if (!t) {
        el.className = 'ctk gone';
        el.append(h('div', { class: 'ctk-top' }, h('span', { class: 'tk-id', text: id }), h('span', { class: 'dimmer', text: 'ya no está entre los tickets recientes' })));
        return;
      }
      el.className = 'ctk tk-' + (t.needs_human ? 'wait' : t.closed ? (t.state === 'DONE' ? 'done' : 'idle') : t.active ? 'live' : 'idle');
      const holds = waitLine(t);
      el.append(
        h('div', { class: 'ctk-top' }, h('span', { class: 'tk-id', text: t.id }), ticketPill(t), icon('chevron', 'tk-go')),
        h('div', { class: 'ctk-title', text: t.title || '' }),
        h('div', { class: 'ctk-meta' }, h('span', { text: kindLabel(t.kind) }), t.cost >= 0.005 ? h('span', { text: fmtMoney(t.cost) }) : null,
          t.files ? h('span', { text: t.files === 1 ? '1 entrega' : t.files + ' entregas' }) : null),
        holds ? h('div', { class: 'ctk-wait' }, icon('wait'), h('span', { text: holds })) : '',
        whoLine(t) || '');
    };
    update();
    return { el, update };
  }

  /** The first time a ticket comes up, its card goes right after what named it. */
  function mention(text, anchor) {
    for (const id of new Set(String(text).match(/\bT-\d{2,}\b/g) || [])) {
      if (tickets.has(id) || awaiting.has(id)) continue;
      if (ticketById(id)) placeCard(id, anchor);
      else awaiting.set(id, anchor);
    }
  }

  function placeCard(id, anchor) {
    const card = ticketCard(id);
    tickets.set(id, card);
    awaiting.delete(id);
    if (anchor && anchor.isConnected) anchor.after(card.el);
    else log.append(card.el);
    if (group && group.el === anchor) group = null;
  }

  // -- one event ---------------------------------------------------------

  function add(ev) {
    const { act } = sort(ev);
    if (ev.kind === 'result' || ev.kind === 'exit') settleTools();
    if (!act) return false;
    if (ev.kind !== 'tool_end') markNew(ev);
    const blank = log.querySelector('.empty');
    if (blank) blank.remove();
    if (act.type === 'step') step(ev);
    else if (act.type === 'sub') actRow(ev, 'sub ok', 'subagente: ' + shorten(act.text, 200)).body.textContent = detail(act.text);
    else if (act.type === 'notice') {
      const text = act.text;
      const el = folded(act.letter ? 'Otra sesión → Maestro' : 'orq → Maestro', text.replace(/^\[aviso de orq\]\s*/, ''), text, ev);
      mention(text, el);
    } else if (act.type === 'summary') folded('Resumen para el relevo', act.text, act.text, ev);
    else if (act.type === 'log') for (const text of act.lines) line('note', text, ev, 'registro');
    else mention(act.text, line('note', '— ' + act.text, ev));
    return true;
  }

  // -- render ------------------------------------------------------------

  const keep = () => {
    if (shown) places.set(shown, placeOf(scroller, log));
  };

  function rebuild() {
    keep();
    shown = `${S.sid}|${S.conversation.id}`;
    const place = places.get(shown);
    clear(log);
    sort = createSorter();
    group = null;
    marked = false;
    tools.clear();
    tickets.clear();
    awaiting.clear();
    let entries = 0;
    for (const ev of S.conversation.events) if (add(ev)) entries += 1;
    if (!entries) {
      log.append(emptyState('toc', 'Sin actividad todavía', 'Aquí quedan las órdenes que ejecuta el Maestro, los avisos de orq y su registro. La conversación se queda en el chat.'));
    }
    const first = log.querySelector('.act-new');
    const settle = () => {
      if (place && !place.end && !first) goBackTo(scroller, log, place);
      else if (first) first.scrollIntoView({ block: 'start' });
      else scroller.scrollTop = scroller.scrollHeight;
    };
    settle();
    requestAnimationFrame(settle);
    markActivity(S.sid, S.conversation.events);
  }

  since = seenActivity(S.sid);
  rebuild();

  return {
    update(keys, payload) {
      if (keys.has('conversation') || keys.has('snapshot')) {
        rebuild();
      } else if (keys.has('ev') && payload && (payload.agent_id === 'maestro' || payload.agent_id === 'orq')) {
        if (payload.kind !== 'text_delta' && payload.kind !== 'thinking' && payload.kind !== 'usage') {
          // at the end, what arrives is followed; higher up, nothing moves
          const was = atEnd(scroller);
          if (add(payload)) {
            if (was) scroller.scrollTop = scroller.scrollHeight;
            markActivity(S.sid, S.conversation.events);
          }
        }
      }
      if (keys.has('tickets')) {
        for (const card of tickets.values()) card.update();
        for (const [id, anchor] of [...awaiting]) if (ticketById(id)) placeCard(id, anchor);
      }
    },
    unmount: keep,
  };
}
