// Esquema: the Maestro on top and, hanging from a rail below it, the tickets in groups (at work,
// waiting for the person, queued, closed), each with its agents: a line for one that has finished, a
// card for the one at work.
// Along the rail runs a light in the lab's colour: down when the Maestro hands work out, up when
// an agent reports back. It is the terminal's schema view, laid out for a tall, narrow screen.

import { h, s, add, clear, icon, nova, setText, setClass, fmtTokens, fmtMoney, fmtPct, fmtRemaining, shorten, plainWords, framed, reducedMotion } from '../dom.js';
import { S, shownTickets, agentsOf, maestroAgent, waitingBySection } from '../state.js';
import { splitRegistro } from '../actividad.js';
import { labColor, labOfPool, ticketClass, ticketTone } from '../labs.js';
import { labBadge, engineEl, modelEl, reqEl, whoLine, agentPill, updateAgentPill, ticketPill, kindLabel, bar, ageEl, button, waitBoxes } from '../ui.js';
import { mergeSteps, waitOf, sinceText } from './ticket.js';

const TRUNK_X = 13;
const BRANCH_Y = 31;
const CARD_X = 30;
const DONE = new Set(['ENTREGO', 'FALLO', 'DETENIDO']);
const WAITING_AUTHOR = new Set(['DRAFT', 'QUEUED', 'PREPARING', 'WAITING_LOCK', 'PAUSED_QUOTA']);
const WAITING_REVIEW = new Set([...WAITING_AUTHOR, 'AUTHORING', 'GATE', 'REWORK']);

export const route = (name, id) => '#view=' + name + (id != null ? '/' + encodeURIComponent(id) : '');

// The groups the tickets are shown in, in this order, and which one a ticket belongs to.
const GROUPS = [['live', 'En marcha'], ['wait', 'Te esperan'], ['queue', 'En cola'], ['closed', 'Cerrados']];
const groupOf = (t) => (t.closed ? 'closed' : t.needs_human ? 'wait' : t.active || ticketClass(t) === 'live' ? 'live' : 'queue');

// -- the Maestro ---------------------------------------------------------

function maestroCard() {
  const el = h('a', { class: 'maestro', href: route('conversacion') });
  let shape = '';

  function build(m) {
    clear(el);
    if (!m) {
      el.classList.add('none');
      el.append(
        h('div', { class: 'm-top' }, h('span', { class: 'eyebrow', text: 'Maestro' })),
        h('div', { class: 'm-none', text: 'Sin Maestro' }),
        h('p', { class: 'm-hint', text: 'Esta sesión no tiene Maestro. Elige uno en la conversación, o crea tickets en el ordenador con orq ticket new.' }),
        h('i', { class: 'm-node' }));
      return {};
    }
    el.classList.remove('none');
    el.style.setProperty('--lab', labColor(m.lab));
    const parts = {
      pill: agentPill(m.state),
      age: h('span', { class: 'age' }),
      nowLabel: h('span', { class: 'm-now-l' }),
      nowText: h('span', { class: 'm-now-t' }),
      now: h('div', { class: 'm-now' }),
      ctx: h('div', { class: 'm-ctx' }),
      facts: h('div', { class: 'm-facts' }),
      title: h('span', { class: 'm-conv' }),
    };
    parts.now.append(parts.nowLabel, parts.nowText);
    // The Maestro is the nova of this session: its mark goes on its card.
    el.append(
      h('div', { class: 'm-top' },
        nova('md'),
        h('div', { class: 'm-who' },
          h('div', { class: 'm-tag' }, h('span', { class: 'eyebrow', text: 'Maestro' }), labBadge(m.lab, m.lab_name, true)),
          h('div', { class: 'm-name' },
            modelEl(m.model, m.effort, m.lab, { big: true }),
            engineEl(m.engine)))),
      h('div', { class: 'm-state' }, parts.pill, parts.age, parts.title),
      parts.now, parts.ctx, parts.facts,
      h('span', { class: 'm-open' }, 'Conversación', icon('chevron')),
      h('i', { class: 'm-node' }));
    return parts;
  }

  let parts = {};
  function update() {
    const m = S.maestro;
    const next = m ? [m.label, m.lab, m.engine, m.model, m.effort].join('|') : 'none';
    if (next !== shape) {
      shape = next;
      parts = build(m);
    }
    if (!m) return;
    const agent = maestroAgent();
    updateAgentPill(parts.pill, m.state);
    setClass(el, 'busy', !!m.busy);
    setText(parts.title, S.conversation.title ? '· ' + S.conversation.title : '');
    const since = agent && agent.started;
    if (m.busy && since) parts.age.dataset.since = String(since);
    else {
      delete parts.age.dataset.since;
      setText(parts.age, '');
    }

    // What the Maestro is at: its words as they come, what it is doing, or the last thing it said.
    const last = lastText();
    if (S.stream.trim() && m.busy) {
      setText(parts.nowLabel, 'escribe');
      setText(parts.nowText, tail(plainWords(S.stream), 150));
      parts.now.className = 'm-now writing';
    } else if (m.busy && m.activity) {
      setText(parts.nowLabel, 'ahora');
      setText(parts.nowText, shorten(m.activity, 150));
      parts.now.className = 'm-now';
    } else if (last) {
      setText(parts.nowLabel, 'dijo');
      setText(parts.nowText, shorten(plainWords(last), 170));
      parts.now.className = 'm-now said';
    } else {
      setText(parts.nowLabel, '');
      setText(parts.nowText, m.busy ? '' : 'Espera tu mensaje.');
      parts.now.className = 'm-now said';
    }

    const context = m.context || {};
    const key = (context.tokens || 0) + '/' + (context.window || 0);
    if (parts.ctx.dataset.key !== key) {
      parts.ctx.dataset.key = key;
      clear(parts.ctx);
      if (context.tokens && context.window) {
        const share = Math.min(1, context.tokens / context.window);
        parts.ctx.append(h('span', { class: 'm-ctx-l', text: 'contexto' }), bar(share),
          h('span', { class: 'm-ctx-v', text: `${fmtTokens(context.tokens)} de ${fmtTokens(context.window)} · ${fmtPct(share)}` }));
      } else if (context.tokens) {
        parts.ctx.append(h('span', { class: 'm-ctx-l', text: 'contexto' }), h('span', { class: 'm-ctx-v', text: fmtTokens(context.tokens) }));
      }
    }
    const facts = [];
    if (agent) {
      if (agent.tokens_in || agent.tokens_out) facts.push(`${fmtTokens(agent.tokens_in)}/${fmtTokens(agent.tokens_out)} tok`);
      if (agent.cost) facts.push(fmtMoney(agent.cost));
      if (agent.turns) facts.push(agent.turns + ' turnos');
    }
    setText(parts.facts, facts.join(' · '));
  }

  return { el, update, ping: () => retrigger(el, 'ping') };
}

function lastText() {
  const events = S.conversation.events;
  for (let i = events.length - 1; i >= 0; i--) {
    if (events[i].kind !== 'text' || events[i].agent_id !== 'maestro') continue;
    // the last thing said to the person: the Maestro's log stays in «Actividad»
    const { said } = splitRegistro((events[i].data || {}).text);
    if (said) return said;
  }
  return '';
}

function tail(text, limit) {
  return text.length <= limit ? text : '…' + text.slice(text.length - limit + 1);
}

function retrigger(el, cls) {
  el.classList.remove(cls);
  void el.offsetWidth;      // restart the animation
  el.classList.add(cls);
}

// -- agents --------------------------------------------------------------

function agentCard(agent) {
  const el = h('a', { class: 'ag', href: route('agente', agent.id), vars: { '--lab': labColor(agent.lab) } });
  const pill = agentPill(agent.state);
  const age = h('span', { class: 'age' });
  const act = h('div', { class: 'ag-act' });
  const facts = h('div', { class: 'ag-facts' });
  const kids = h('div', { class: 'ag-kids' });
  add(el,
    h('div', { class: 'ag-top' },
      h('span', { class: 'ag-num', text: agent.number || '·' }),
      h('span', { class: 'ag-role', text: agent.role || 'agente' }),
      h('span', { class: 'ag-state' }, pill, age)),
    agent.engine && agent.engine !== '-'
      ? h('div', { class: 'ag-model' }, labBadge(agent.lab, agent.lab_name), modelEl(agent.model, agent.effort, agent.lab),
        engineEl(agent.engine))
      : null,
    act, facts, kids, h('i', { class: 'ag-ring' }));

  function update(a, children) {
    const done = DONE.has(a.state) || (!a.live && !!a.ended);
    updateAgentPill(pill, a.state);
    setClass(el, 'live', !!a.live);
    setClass(el, 'done', done);
    if (done) {
      delete age.dataset.since;
      setText(age, a.ended && a.started ? fmtRun(a.ended - a.started) : '');
    } else if (a.started) {
      age.dataset.since = String(a.started);
    }
    setText(act, a.error && !a.live ? shorten(a.error, 120) : shorten(a.activity || '', done ? 70 : 120));
    setClass(act, 'err', !!(a.error && !a.live));
    const parts = [];
    if (a.tokens_in || a.tokens_out) parts.push(`${fmtTokens(a.tokens_in)}/${fmtTokens(a.tokens_out)} tok`);
    if (a.context != null && a.context > 0) parts.push('ctx ' + fmtPct(a.context));
    if (a.tools && a.engine !== '-') parts.push(a.tools + ' herr.');
    if (a.cost) parts.push(fmtMoney(a.cost));
    setText(facts, parts.join(' · '));
    const sig = children.map((c) => [c.id, c.state, c.activity].join('~')).join('|');
    if (kids.dataset.sig !== sig) {
      kids.dataset.sig = sig;
      clear(kids);
      for (const child of children) {
        kids.append(h('div', { class: 'ag-kid' },
          h('span', { class: 'ag-kid-n', text: `${child.number || ''} ${shorten(child.role || 'subagente', 16)}` }),
          agentPill(child.state),
          h('span', { class: 'ag-kid-a', text: shorten(child.activity || '', 60) })));
      }
    }
  }

  return { el, update, ping: () => retrigger(el, 'ping') };
}

function fmtRun(seconds) {
  const t = Math.max(0, Math.round(seconds));
  if (t < 60) return t + ' s';
  if (t < 3600) return Math.floor(t / 60) + ' min';
  return `${Math.floor(t / 3600)} h ${Math.floor((t % 3600) / 60)} min`;
}

// -- tickets -------------------------------------------------------------

function pendingReqs(ticket, agents) {
  if (ticket.closed || ticket.needs_human) return [];
  const tops = agents.filter((a) => !a.parent);
  const out = [];
  const ran = (req, prefix) => tops.some((a) => (a.role || '').startsWith(prefix) && (!req.model || a.model === req.model));
  if (ticket.author && WAITING_AUTHOR.has(ticket.state) && !ran(ticket.author, 'autor') && !tops.some((a) => a.live)) {
    out.push(['autor', ticket.author]);
  }
  if (WAITING_REVIEW.has(ticket.state)) {
    for (const req of ticket.reviewers || []) if (!ran(req, 'revis')) out.push(['revisor', req]);
  }
  return out;
}

function ticketCard(ticket) {
  const el = h('article', { class: 'tk', data: { id: ticket.id } });
  const head = h('a', { class: 'tk-head', href: route('ticket', ticket.id) });
  const pillBox = h('span', { class: 'tk-pill' });
  const title = h('h3', { class: 'tk-title' });
  const meta = h('div', { class: 'tk-meta' });
  const whoBox = h('div', { class: 'tk-who' });
  const agentsBox = h('div', { class: 'tk-agents' });
  const todo = h('div', { class: 'tk-todo' });
  const mergeBox = h('div', { class: 'tk-merge' });
  const foot = h('div', { class: 'tk-foot' });
  head.append(h('div', { class: 'tk-top' }, h('span', { class: 'tk-id', text: ticket.id }), pillBox, icon('chevron', 'tk-go')), title, meta);
  el.append(head, mergeBox, whoBox, agentsBox, todo, foot);
  let mergeSig = '';
  const cards = new Map();
  let whoSig = '';
  let cls = '';

  function update(t) {
    const next = 'tk tk-' + ticketClass(t) + ' tone-' + ticketTone(t);
    if (next !== cls) {
      cls = next;
      el.className = next;
    }
    const pillSig = [t.state, t.label, t.round].join('|');
    if (pillBox.dataset.sig !== pillSig) {
      pillBox.dataset.sig = pillSig;
      clear(pillBox).append(ticketPill(t));
    }
    setText(title, t.title || '');
    // what it is, what it has delivered and what it has cost, in one line
    setText(meta, [kindLabel(t.kind), t.files ? (t.files === 1 ? '1 entrega' : t.files + ' entregas') : '', t.cost >= 0.005 ? fmtMoney(t.cost) : '',
      t.merged ? 'integrado ' + String(t.merged).slice(0, 8) : t.merge_requested ? 'integración pedida' : ''].filter(Boolean).join(' · '));

    // its integration, step by step, while it is asked for or running («En marcha» alone said nothing more)
    const nextMerge = t.merge ? JSON.stringify(t.merge) : '';
    if (nextMerge !== mergeSig) {
      mergeSig = nextMerge;
      clear(mergeBox);
      if (t.merge) mergeBox.append(mergeSteps(t, t.merge, { compact: true }) || '');
    }

    const agents = agentsOf(t.id);
    const tops = agents.filter((a) => !a.parent);
    // Who is asked to do it is said once: by the cards when there are any, by this line when not.
    const sig = tops.length ? '' : JSON.stringify([t.author, t.reviewers, t.kind]);
    if (sig !== whoSig) {
      whoSig = sig;
      clear(whoBox);
      if (sig) whoBox.append(whoLine(t) || '');
    }
    const fresh = [];
    for (const agent of tops) {
      let card = cards.get(agent.id);
      if (!card) {
        card = agentCard(agent);
        cards.set(agent.id, card);
        agentsBox.append(card.el);
        fresh.push(agent);
      }
      card.update(agent, agents.filter((a) => a.parent === agent.id));
    }
    for (const [id, card] of cards) {
      if (!tops.some((a) => a.id === id)) {
        card.el.remove();
        cards.delete(id);
      }
    }

    const waiting = pendingReqs(t, agents);
    const todoSig = JSON.stringify(waiting);
    if (todo.dataset.sig !== todoSig) {
      todo.dataset.sig = todoSig;
      clear(todo);
      for (const [role, req] of waiting) {
        todo.append(h('div', { class: 'tk-pend' }, h('i', { class: 'ring' }), h('span', { class: 'tk-pend-r', text: role }),
          reqEl(req, { dim: true }), h('span', { class: 'tk-pend-t', text: 'espera su turno' })));
      }
    }

    // Why it is where it is (a verdict, a failure, what it waits for), in one line; the whole of it is in the ticket.
    // What holds it goes whole and with its hour, also while it counts as at work (its reviewer has no seat).
    const holds = waitOf(t);
    const why = holds ? [holds.text, sinceText(holds.since)].filter(Boolean).join(' · ')
      : (t.waiting_for || {}).kind === 'unverified' ? String(t.waiting_for.label) : t.note && !t.active ? String(t.note) : '';
    if (foot.dataset.sig !== why) {
      foot.dataset.sig = why;
      clear(foot);
      if (why) foot.append(h('p', { class: holds ? 'tk-held' : 'tk-note', title: why, text: holds ? why : shorten(why, 150) }));
    }
    return fresh;
  }

  return { el, update, cards, newest: () => [...cards.values()].pop() };
}

// -- the screen ----------------------------------------------------------

export function mount(root, ctx) {
  const maestro = maestroCard();
  const base = s('g', { class: 'rail-base' });
  const lights = s('g', { class: 'rail-lights' });
  const svg = s('svg', { class: 'rail', 'aria-hidden': 'true', focusable: 'false' }, base, lights);
  const list = h('div', { class: 'tks' });
  const boxes = h('div', { class: 'tk-boxes' });
  const groups = new Map(GROUPS.map(([key, title]) => {
    const count = h('span', { class: 'sec-a' });
    const inner = h('div', { class: 'tkg-l' });
    const el = h('section', { class: 'tkg', hidden: true, data: { group: key } }, h('div', { class: 'sec tkg-h' }, h('h2', { class: 'sec-t', text: title }), count), inner);
    list.append(el);
    return [key, { el, count, list: inner }];
  }));
  const wrap = h('div', { class: 'rail-wrap' }, svg, h('div', { class: 'tks-col' }, boxes, list));
  const empty = h('div', { class: 'schema-empty' });
  const tailBox = h('div', { class: 'schema-tail' });
  root.append(h('div', { class: 'schema' }, maestro.el, wrap, empty, tailBox));

  const cards = new Map();      // ticket id -> card
  const routes = new Map();     // ticket id -> {d, len}
  const seenAgents = new Set(S.fleet.map((a) => a.id));
  const lastPulse = new Map();
  let first = true;
  let alive = true;

  // -- rail --------------------------------------------------------------

  function drawRail() {
    if (!alive) return;
    clear(base);
    routes.clear();
    const items = [...cards.entries()].filter(([, card]) => card.el.isConnected);
    if (!items.length) return;
    if (items.some(([, card]) => card.el.offsetLeft > 4)) {
      // On a wide screen the tickets stand in columns: the trunk goes down the side, a line runs above
      // each row, and a drop falls into each card from it.
      let lastRow = 0;
      for (const [id, card] of items) {
        const top = list.offsetTop + card.el.offsetTop;
        const x = list.offsetLeft + card.el.offsetLeft + 26;
        const row = top - 13;
        lastRow = Math.max(lastRow, row);
        const turn = `V${row - 8} Q${TRUNK_X} ${row} ${TRUNK_X + 8} ${row} H${x - 8} Q${x} ${row} ${x} ${row + 8} V${top}`;
        const kind = card.el.className.replace('tk ', '');
        base.append(s('path', { d: `M${TRUNK_X} ${row - 8} ${turn.slice(turn.indexOf('Q'))}`, class: 'rail-b ' + kind }),
          s('circle', { cx: String(x), cy: String(top), r: '3', class: 'rail-n ' + kind }));
        routes.set(id, { d: `M${TRUNK_X} -12 ${turn}`, len: 12 + row + (x - TRUNK_X) + 13 });
      }
      base.prepend(s('path', { d: `M${TRUNK_X} -12 V${lastRow - 8}`, class: 'rail-t' }));
      return;
    }
    let lastY = 0;
    for (const [id, card] of items) {
      const y = list.offsetTop + card.el.offsetTop + BRANCH_Y;
      lastY = Math.max(lastY, y);      // cards are kept by arrival, not by where they sit
      const turn = `V${y - 10} Q${TRUNK_X} ${y} ${TRUNK_X + 10} ${y} H${CARD_X}`;
      const branch = s('path', { d: `M${TRUNK_X} ${y - 10} Q${TRUNK_X} ${y} ${TRUNK_X + 10} ${y} H${CARD_X}`, class: 'rail-b ' + card.el.className.replace('tk ', '') });
      base.append(branch, s('circle', { cx: String(CARD_X), cy: String(y), r: '3', class: 'rail-n ' + card.el.className.replace('tk ', '') }));
      routes.set(id, { d: `M${TRUNK_X} -12 ${turn}`, len: 12 + (y - 10) + 16 + (CARD_X - TRUNK_X - 10) });
    }
    base.prepend(s('path', { d: `M${TRUNK_X} -12 V${lastY - 10}`, class: 'rail-t' }));
  }
  const redraw = framed(drawRail);
  const observer = 'ResizeObserver' in window ? new ResizeObserver(redraw) : null;
  if (observer) observer.observe(wrap);

  /** A light along the rail. `dir`: 'down' (Maestro -> ticket) or 'up' (agent -> Maestro). */
  function pulse(ticketId, dir, color, strong) {
    const way = routes.get(ticketId);
    const card = cards.get(ticketId);
    if (!alive || !way || !card || document.hidden) return;
    const arrive = () => {
      if (dir === 'up') maestro.ping();
      else {
        const target = card.newest();
        if (target) target.ping();
      }
    };
    if (reducedMotion()) {
      if (strong) arrive();
      return;
    }
    const len = way.len;
    const tailLen = strong ? 54 : 34;
    const path = s('path', { d: way.d, class: 'light' + (strong ? ' strong' : ''), stroke: color, 'stroke-dasharray': `${tailLen} ${len + tailLen + 40}` });
    while (lights.childNodes.length >= 10) lights.firstChild.remove();
    lights.append(path);
    const from = dir === 'down' ? tailLen : -len;
    const to = dir === 'down' ? -len : tailLen;
    const duration = Math.min(2200, 620 + len * 2.4);
    let done = false;
    const finish = () => {
      if (done) return;
      done = true;
      path.remove();
      if (strong && alive) arrive();
    };
    const run = path.animate(
      [{ strokeDashoffset: from, opacity: 0 }, { opacity: 1, offset: 0.15 }, { opacity: 1, offset: 0.8 }, { strokeDashoffset: to, opacity: 0 }],
      { duration, easing: 'cubic-bezier(.45,0,.25,1)' });
    run.onfinish = finish;
    run.oncancel = finish;
    setTimeout(finish, duration + 250);      // a tab in the background may never report the end
  }

  function pulseOnce(ticketId, dir, color) {
    const now = performance.now();
    if (now - (lastPulse.get(ticketId + dir) || 0) < 700) return;
    lastPulse.set(ticketId + dir, now);
    pulse(ticketId, dir, color, true);
  }

  // Every ticket with someone at work keeps a quiet light going, as the terminal does: down while
  // the work has just been handed out, up from then on.
  const ambient = setInterval(() => {
    const now = Date.now() / 1000;
    let k = 0;
    for (const [id] of cards) {
      const working = agentsOf(id).filter((a) => a.live && !a.parent);
      if (!working.length) continue;
      const newest = working.reduce((a, b) => ((b.started || 0) > (a.started || 0) ? b : a));
      const dir = now - (newest.started || 0) < 6 ? 'down' : 'up';
      setTimeout(() => pulse(id, dir, labColor(newest.lab), false), (k++ % 4) * 420);
    }
  }, 2800);

  // -- content -----------------------------------------------------------

  /** What waits for the person, as the four boxes of «Te esperan»: each leads to its section there. */
  function syncBoxes() {
    const waiting = waitingBySection();
    const sig = Object.values(waiting).map((items) => items.length).join('|');
    if (boxes.dataset.sig === sig) return;
    boxes.dataset.sig = sig;
    clear(boxes);
    if (Object.values(waiting).some((items) => items.length)) boxes.append(waitBoxes(waiting, { href: (key) => route('esperan', key) }));
  }

  function syncTickets() {
    const shown = shownTickets();
    const wanted = new Set(shown.map((t) => t.id));
    for (const [id, card] of cards) {
      if (!wanted.has(id)) {
        card.el.remove();
        cards.delete(id);
      }
    }
    // Each ticket in its group, in the order orq gives them; a ticket that changes group moves with its card.
    for (const [key, group] of groups) {
      const mine = shown.filter((t) => groupOf(t) === key);
      group.el.hidden = !mine.length;
      setText(group.count, String(mine.length));
      let previous = null;
      for (const ticket of mine) {
        let card = cards.get(ticket.id);
        const isNew = !card;
        if (isNew) {
          card = ticketCard(ticket);
          cards.set(ticket.id, card);
          if (!first) card.el.classList.add('enter');
        }
        const expected = previous ? previous.nextSibling : group.list.firstChild;
        if (card.el !== expected) group.list.insertBefore(card.el, expected);
        previous = card.el;
        const fresh = card.update(ticket);
        if (!first) {
          // Someone new on a ticket: the Maestro's work travelling down to it.
          for (const agent of fresh) {
            if (!seenAgents.has(agent.id) && agent.live) setTimeout(() => pulseOnce(ticket.id, 'down', labColor(agent.lab)), isNew ? 420 : 60);
          }
        }
      }
    }
    for (const agent of S.fleet) seenAgents.add(agent.id);
    wrap.hidden = !shown.length;
    empty.hidden = !!shown.length;
    if (!shown.length && !empty.childNodes.length) {
      empty.append(
        h('div', { class: 'schema-star' }, nova('big')),
        h('h2', { class: 'empty-t', text: 'No hay tickets abiertos' }),
        h('p', { class: 'empty-p', text: 'Dile al Maestro lo que necesitas y él reparte el trabajo en tickets. Aquí verás quién hace qué, con qué modelo y cuánto lleva.' }),
        h('a', { class: 'btn primary', href: route('conversacion') }, icon('chat'), h('span', { text: 'Hablar con el Maestro' })));
    }
    redraw();
  }

  function syncTail() {
    clear(tailBox);
    // What waits is said on top, by the four boxes; down here, only that nothing does.
    if (S.has && !Object.values(waitingBySection()).some((items) => items.length)) {
      tailBox.append(h('div', { class: 'calm' }, icon('check'), h('span', { text: 'Nada te espera' })));
    }

    const pools = S.quota.filter((p) => p && p.name);
    if (pools.length || S.spend) {
      const now = Date.now() / 1000;
      const rows = pools.map((pool) => {
        const live = (pool.windows || []).filter((w) => !w.resets_at || w.resets_at > now);
        const worst = live.reduce((a, b) => (!a || (b.used || 0) > (a.used || 0) ? b : a), null);
        const lab = labOfPool(pool.name);
        return h('div', { class: 'q-row' },
          h('span', { class: 'q-name' }, lab ? labBadge(lab) : h('span', { class: 'lab none' }, h('span', { class: 'lab-l', text: '·' })), h('span', { text: pool.name })),
          worst ? bar(worst.used) : h('span', { class: 'q-free', text: /local/i.test(pool.name) ? 'sin límite' : 'sin datos' }),
          worst ? h('span', { class: 'q-val' }, h('b', { text: fmtPct(worst.used) }),
            h('span', { text: ` ${worst.key}` + (worst.resets_at ? ` · ${fmtRemaining(worst.resets_at - now)}` : '') })) : null);
      });
      const spend = S.spend;
      tailBox.append(h('a', { class: 'q-card', href: route('cuotas') },
        h('div', { class: 'q-h' }, h('span', { class: 'eyebrow', text: 'Cuotas' }), icon('chevron')),
        rows,
        spend && (spend.project || spend.all)
          ? h('div', { class: 'q-spend' }, `7 días: ${fmtMoney(spend.project)} aquí` + (spend.all > spend.project ? ` · ${fmtMoney(spend.all)} en todo` : ''),
            h('span', { class: 'dimmer', text: ' (equiv. API)' }))
          : null));
    }

    const withFiles = S.tickets.filter((t) => t.files > 0);
    if (withFiles.length) {
      const total = withFiles.reduce((n, t) => n + t.files, 0);
      tailBox.append(h('a', { class: 'row-link', href: route('artefactos') }, icon('sheets'),
        h('span', { class: 'row-t', text: 'Artefactos' }),
        h('span', { class: 'row-s', text: `${total} ${total === 1 ? 'archivo' : 'archivos'} en ${withFiles.length} ${withFiles.length === 1 ? 'ticket' : 'tickets'}` }),
        icon('chevron')));
    }
    if (S.notice) tailBox.append(h('p', { class: 'last-note', text: S.notice }));
  }

  function render(keys) {
    if (!S.has) {
      wrap.hidden = true;
      return;
    }
    if (!keys || keys.has('maestro') || keys.has('fleet') || keys.has('conversation') || keys.has('snapshot') || keys.has('ev')) maestro.update();
    if (!keys || keys.has('tickets') || keys.has('fleet') || keys.has('snapshot')) syncTickets();
    if (!keys || keys.has('tickets') || keys.has('decisions') || keys.has('snapshot')) syncBoxes();
    if (!keys || keys.has('tickets') || keys.has('decisions') || keys.has('quota') || keys.has('spend') || keys.has('notice') || keys.has('snapshot')) syncTail();
    first = false;
  }

  function onEvent(ev) {
    if (!ev || ev.agent_id === 'orq') return;
    if (ev.agent_id === 'maestro') {
      // The Maestro naming a ticket in a tool call: work going down to it.
      if (ev.kind !== 'tool_start') return;
      const text = (ev.summary || '') + ' ' + JSON.stringify((ev.data || {}).input || '').slice(0, 600);
      for (const id of new Set(text.match(/\bT-\d{2,}\b/g) || [])) {
        if (cards.has(id)) pulseOnce(id, 'down', S.maestro ? labColor(S.maestro.lab) : '#d0d0d0');
      }
      return;
    }
    const agent = S.fleet.find((a) => a.id === ev.agent_id);
    if (!agent || !agent.ticket || !cards.has(agent.ticket)) return;
    if (ev.kind === 'tool_start' || ev.kind === 'text' || ev.kind === 'result' || ev.kind === 'subagent_start' || ev.kind === 'subagent_end') {
      pulseOnce(agent.ticket, 'up', labColor(agent.lab));
    }
  }

  render(null);
  setTimeout(redraw, 60);

  return {
    update(keys, payload) {
      if (keys.has('ev')) onEvent(payload);
      render(keys);
    },
    unmount() {
      alive = false;
      clearInterval(ambient);
      if (observer) observer.disconnect();
    },
    /** For the demo and the self-test: fire a light by hand. */
    pulse: pulseOnce,
  };
}

export { button };
