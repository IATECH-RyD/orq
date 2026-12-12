// Conversación: what the Maestro says as it writes it, what the person said, what the Maestro does
// folded into compact lines, orq's own notes, and a live card for every ticket that comes up.

import { h, icon, clear, setText, setClass, fmtClock, fmtMoney, shorten, framed } from '../dom.js';
import { S, canOrder, ticketById } from '../state.js';
import { labColor } from '../labs.js';
import { markdown } from '../md.js';
import { labBadge, modelEl, agentPill, updateAgentPill, ticketPill, whoLine, kindLabel, toast, emptyState } from '../ui.js';
import { openMaestroMenu, openMaestroPicker } from './maestro.js';
import { route } from './esquema.js';
import { fileRoute } from './ticket.js';
import { vLabel } from '../artefactos.js';

const FOLD_OVER = 4;
const DRAFT_KEY = 'orq.draft';
const MAX_MESSAGE = 60000;

const ACT_KINDS = new Set(['tool_start', 'tool_end', 'subagent_start', 'subagent_progress', 'subagent_end', 'permission_denied']);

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
  const head = h('div', { class: 'conv-head' });
  const log = h('div', { class: 'conv-log', role: 'log', 'aria-live': 'off' });
  const status = h('div', { class: 'conv-status', hidden: true });
  const dock = h('div', { class: 'conv-dock' });
  const jump = h('button', { type: 'button', class: 'conv-jump', hidden: true, 'aria-label': 'Ir a lo último', on: { click: () => toBottom(true) } }, icon('down'));
  root.append(h('div', { class: 'conv' }, head, log, jump, dock));

  let group = null;                  // the open group of tool calls
  let live = null;                   // the block the Maestro is writing in
  let liveBody = null;
  const tools = new Map();           // tool call id -> its row
  const tickets = new Map();         // ticket id -> card
  const awaiting = new Map();        // ticket id mentioned before the ticket arrived -> anchor
  const echoes = [];                 // messages sent from here, until the PC echoes them
  let count = 0;

  // -- scrolling ---------------------------------------------------------

  const nearBottom = () => scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 160;

  function toBottom(smooth) {
    scroller.scrollTo({ top: scroller.scrollHeight, behavior: smooth ? 'smooth' : 'auto' });
    jump.hidden = true;
  }

  function stick(fn) {
    const was = nearBottom();
    fn();
    if (was) toBottom(false);
    else jump.hidden = false;
  }

  const onScroll = () => {
    if (nearBottom()) jump.hidden = true;
  };
  scroller.addEventListener('scroll', onScroll, { passive: true });

  // -- head --------------------------------------------------------------

  function headLine(m) {
    const ctx = m.context || {};
    const used = ctx.tokens && ctx.window ? Math.round((ctx.tokens / ctx.window) * 100) : null;
    return [used != null ? `contexto ${used} %` : '', S.conversation.id || ''].filter(Boolean).join(' · ');
  }

  function renderHead() {
    clear(head);
    const m = S.maestro;
    if (m) {
      head.style.setProperty('--lab', labColor(m.lab));
      head.append(
        h('button', { type: 'button', class: 'conv-who', 'aria-label': 'Maestro y conversación', on: { click: () => openMaestroMenu(ctx) } },
          labBadge(m.lab, m.lab_name),
          h('span', { class: 'conv-who-t' },
            modelEl(m.model, m.effort, m.lab),
            // what changes and matters while talking: how full its context is, and which conversation this is
            // (the automatic title, the person's first message, sat here for good and said nothing;
            // the title is still in the menu, with the list of conversations)
            h('span', { class: 'conv-title', text: headLine(m) })),
          icon('more')));
    } else {
      head.append(h('button', { type: 'button', class: 'conv-who none', on: { click: () => openMaestroPicker(ctx) } },
        h('span', { class: 'conv-who-t' }, h('b', { text: 'Sin Maestro' }), h('span', { class: 'conv-title', text: 'Toca para elegir uno' })), icon('chevron')));
    }
  }

  // -- blocks ------------------------------------------------------------

  function push(el) {
    group = null;
    log.append(el);
    count += 1;
    return el;
  }

  function line(cls, text, ts) {
    return push(h('div', { class: 'cline ' + cls }, h('span', { class: 'cline-t', text }), ts ? stamp(ts) : null));
  }

  function ensureGroup() {
    if (group) return group;
    const rows = h('div', { class: 'acts-rows' });
    const more = h('button', {
      type: 'button', class: 'acts-more', hidden: true,
      on: { click: () => { el.classList.toggle('open'); refold(api); } },
    });
    const el = h('div', { class: 'acts' }, more, rows);
    const api = { el, rows, more, n: 0 };
    log.append(el);
    count += 1;
    group = api;
    return api;
  }

  function refold(g) {
    const folded = g.n > FOLD_OVER && !g.el.classList.contains('open');
    setClass(g.el, 'folded', folded);
    g.more.hidden = g.n <= FOLD_OVER;
    if (g.n > FOLD_OVER) {
      clear(g.more).append(icon('tool'), h('span', { text: folded ? `${g.n} acciones · ver todas` : `${g.n} acciones · plegar` }));
    }
  }

  function actRow(ev, cls, text) {
    const g = ensureGroup();
    const body = h('pre', { class: 'act-d', hidden: true });
    const label = h('span', { class: 'act-t', text: shorten(text, 220) });
    const mark = h('i', { class: 'act-m' });
    const row = h('div', { class: 'act ' + cls },
      h('button', { type: 'button', class: 'act-h', on: { click: () => { if (body.textContent) body.hidden = !body.hidden; } } }, mark, label, stamp(ev.ts)),
      body);
    g.rows.append(row);
    g.n += 1;
    refold(g);
    return { row, body, label, mark };
  }

  function addAct(ev) {
    const data = ev.data || {};
    const sub = ev.parent ? ' sub' : '';
    if (ev.kind === 'tool_start') {
      const item = actRow(ev, 'run' + sub, ev.summary || data.name || 'herramienta');
      item.body.textContent = detail(data.input);
      if (data.id) tools.set(data.id, item);
    } else if (ev.kind === 'tool_end') {
      const item = tools.get(data.id);
      if (item) {
        tools.delete(data.id);
        item.row.classList.remove('run');
        item.row.classList.add(data.is_error ? 'bad' : 'ok');
        const out = detail(data.output);
        if (out) item.body.textContent += (item.body.textContent ? '\n\n' : '') + (data.is_error ? '✗ ' : '→ ') + out;
        if (data.is_error) item.body.hidden = false;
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
      el.append(
        h('div', { class: 'ctk-top' }, h('span', { class: 'tk-id', text: t.id }), ticketPill(t), icon('chevron', 'tk-go')),
        h('div', { class: 'ctk-title', text: t.title || '' }),
        h('div', { class: 'ctk-meta' }, h('span', { text: kindLabel(t.kind) }), t.cost >= 0.005 ? h('span', { text: fmtMoney(t.cost) }) : null,
          t.files ? h('span', { text: t.files === 1 ? '1 entrega' : t.files + ' entregas' }) : null),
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

  function add(ev) {
    const data = ev.data || {};
    const kind = ev.kind;
    if (ACT_KINDS.has(kind)) {
      addAct(ev);
      if (kind === 'tool_start' && !ev.parent && group) mention((ev.summary || '') + ' ' + detail(data.input, 600), group.el);
      return;
    }
    if (ev.parent) {
      // A subagent's own words: nested and dim, never as what the Maestro said.
      if (kind === 'text' && data.text) actRow(ev, 'sub ok', 'subagente: ' + shorten(data.text, 200)).body.textContent = detail(data.text);
      return;
    }
    if (kind === 'user') {
      const text = String(data.text || '');
      if (data.internal === 'relevo') {
        line('note', '— orq pide al Maestro un resumen para el relevo', ev.ts);
      } else if (data.internal) {
        const el = push(h('details', { class: 'orq-msg' },
          h('summary', null, h('span', { class: 'orq-msg-l', text: 'orq → Maestro' }), h('span', { class: 'orq-msg-s', text: shorten(text.replace(/^\[aviso de orq\]\s*/, ''), 110) }), stamp(ev.ts)),
          h('p', { class: 'orq-msg-b', text: text.length > 3000 ? text.slice(0, 3000) + '…' : text })));
        mention(text, el);
      } else {
        const at = echoes.findIndex((e) => e.text === text);
        if (at !== -1) {
          echoes[at].el.remove();
          echoes.splice(at, 1);
        }
        push(h('div', { class: 'me' }, h('div', { class: 'me-b' }, h('p', { class: 'me-t', text }), stamp(ev.ts))));
      }
    } else if (kind === 'text') {
      dropLive();
      if (String(data.text || '').trim()) {
        push(h('div', { class: 'say' }, markdown(data.text), stamp(ev.ts)));
      }
    } else if (kind === 'status') {
      const art = data.artifact;
      if (data.orq && art && typeof art === 'object' && /^A-\d{3,}$/.test(String(art.id || '')) && art.name) {
        // the Maestro published something to read: touching it opens it (orq artefacto add)
        push(h('a', { class: 'conv-art', href: fileRoute(String(art.id), String(art.name)) },
          h('span', { class: 'conv-art-i' }, icon('sheets')),
          h('span', { class: 'conv-art-t' }, h('b', { text: String(art.title || art.id) + ' ' + vLabel(art.version) }),
            h('span', { text: 'Artefacto publicado · tócalo para leerlo' })),
          stamp(ev.ts), icon('chevron')));
      } else if (data.orq) mention(ev.summary, line('note', '— ' + (ev.summary || ''), ev.ts));
      else if (data.status === 'compact') line('note', '— contexto compactado', ev.ts);
    } else if (kind === 'error' || kind === 'retry') {
      line('bad', '! ' + (ev.summary || (kind === 'retry' ? 'reintento' : 'error')), ev.ts);
    } else if (kind === 'rate_limit') {
      const state = (data.info || {}).status;
      if (state && state !== 'allowed') line('warn', '! cuota: ' + state, ev.ts);
    } else if (kind === 'result') {
      dropLive();
      settleTools();
      if (data.ok === false) line('bad', '· ' + (ev.summary || data.error || 'el turno terminó con error'), ev.ts);
      else if (count) push(h('div', { class: 'turn-end', 'aria-hidden': 'true' }));
    } else if (kind === 'exit') {
      dropLive();
      settleTools();
      if (data.ok === false) line('bad', '· ' + (ev.summary || 'el Maestro se cerró') + (data.error ? ': ' + data.error : ''), ev.ts);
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

  // -- the text being written --------------------------------------------

  function dropLive() {
    if (live) {
      live.remove();
      live = null;
      liveBody = null;
    }
  }

  const paintLive = framed(() => {
    if (!S.stream) {
      dropLive();
      return;
    }
    stick(() => {
      if (!live) {
        liveBody = h('div', { class: 'say-live' });
        live = h('div', { class: 'say writing' }, liveBody, h('i', { class: 'caret' }));
        log.append(live);
        group = null;
      } else if (live !== log.lastElementChild) {
        log.append(live);
      }
      liveBody.replaceChildren(markdown(S.stream));
    });
  });

  // -- status and composer -----------------------------------------------

  const pill = agentPill('');
  const statusText = h('span', { class: 'conv-status-t' });
  // While the Maestro works, the arrow becomes a stop button (as in Claude's app): one control, no extra bar.
  const stopBtn = h('button', { type: 'button', class: 'round stop', 'aria-label': 'Detener al Maestro', title: 'Detener al Maestro', hidden: true, on: { click: stop } }, icon('stop'));
  status.append(pill, statusText);

  async function stop() {
    stopBtn.disabled = true;
    try {
      await ctx.net.order({ op: 'maestro.stop' });
    } catch (err) {
      toast(err.message, { kind: 'error' });
    }
    stopBtn.disabled = false;
  }

  /** Whether the Maestro is in the middle of a turn. A «LISTO» Maestro is not, whatever an older orq says. */
  const working = () => !!(S.maestro && S.maestro.busy && S.maestro.state !== 'LISTO');

  function renderStatus() {
    const m = S.maestro;
    const busy = working();
    status.hidden = !busy;
    if (busy) {
      updateAgentPill(pill, m.state);
      setText(statusText, shorten(m.activity || '', 90));
    }
    refreshComposer();
  }

  const input = h('textarea', {
    class: 'composer-in', rows: 1, placeholder: 'Escríbele al Maestro…', 'aria-label': 'Mensaje para el Maestro',
    // On a phone the keyboard's key breaks the line and the arrow sends, as in Claude's app: with `send` as
    // the hint, Android's keyboard turned that key into an action that never wrote a line break.
    enterKeyHint: window.matchMedia('(hover: hover) and (pointer: fine)').matches ? 'send' : 'enter', autocomplete: 'off', maxLength: MAX_MESSAGE,
  });
  const sendBtn = h('button', { type: 'submit', class: 'round primary', 'aria-label': 'Enviar' }, icon('send'));
  const micBtn = h('button', { type: 'button', class: 'round mic', 'aria-label': 'Hablar', hidden: true, data: { hears: '1' } }, icon('mic'));
  const hint = h('div', { class: 'composer-hint', hidden: true });
  const form = h('form', { class: 'composer', on: { submit: (e) => { e.preventDefault(); submit(); } } }, micBtn, input, sendBtn, stopBtn);
  dock.append(status, hint, form);

  try {
    input.value = sessionStorage.getItem(DRAFT_KEY) || '';
  } catch { /* no storage */ }

  function grow() {
    input.style.height = 'auto';
    input.style.height = Math.min(input.scrollHeight, 168) + 'px';
  }

  function refreshComposer() {
    const able = canOrder() && !!S.maestro;
    input.disabled = !able;
    input.placeholder = !S.maestro ? 'Esta sesión no tiene Maestro'
      : able ? 'Escríbele al Maestro…' : 'El ordenador no está conectado';
    sendBtn.disabled = !able || !input.value.trim();
    micBtn.disabled = !able;
    // with something written, the arrow sends it (it joins the turn running); with nothing, it stops the turn
    const stopping = working() && able && !input.value.trim();
    stopBtn.hidden = !stopping;
    sendBtn.hidden = stopping;
  }

  input.addEventListener('input', () => {
    grow();
    refreshComposer();
    try {
      sessionStorage.setItem(DRAFT_KEY, input.value);
    } catch { /* no storage */ }
  });
  input.addEventListener('keydown', (e) => {
    // With a keyboard, Enter sends and Shift+Enter breaks the line. On a phone, Enter is a line break.
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && window.matchMedia('(hover: hover) and (pointer: fine)').matches) {
      e.preventDefault();
      submit();
    }
  });

  async function submit() {
    const text = input.value.trim();
    if (!text || !canOrder()) return;
    const el = h('div', { class: 'me pending' }, h('div', { class: 'me-b' }, h('p', { class: 'me-t', text }), h('span', { class: 'when', text: 'enviando…' })));
    const echo = { text, el };
    echoes.push(echo);
    log.append(el);
    group = null;
    input.value = '';
    grow();
    refreshComposer();
    try {
      sessionStorage.removeItem(DRAFT_KEY);
    } catch { /* no storage */ }
    toBottom(true);
    ctx.quiet();
    try {
      const res = await ctx.net.order({ op: 'say', text });
      setText(el.querySelector('.when'), 'enviado');
      // /clear, /compactar: the computer did it itself and says what (bridge._op_say); it was no message
      if (res && typeof res.text === 'string' && res.text) {
        const at = echoes.indexOf(echo);
        if (at !== -1) echoes.splice(at, 1);
        el.remove();
        toast(res.text, { kind: 'ok' });
      }
    } catch (err) {
      const at = echoes.indexOf(echo);
      if (at !== -1) echoes.splice(at, 1);
      el.remove();
      if (!input.value) {
        input.value = text;
        grow();
      }
      refreshComposer();
      toast(err.message, { kind: 'error' });
    }
  }

  // -- voice -------------------------------------------------------------

  const voice = ctx.voice({
    onText(text, final) {
      const base = input.dataset.base || '';
      input.value = (base ? base + ' ' : '') + text;
      if (final) delete input.dataset.base;
      input.dispatchEvent(new Event('input'));
      if (final) input.focus({ preventScroll: true });
    },
    onState(state, info) {
      micBtn.dataset.state = state;
      micBtn.hidden = state === 'none';
      micBtn.setAttribute('aria-label', state === 'recording' ? 'Parar de grabar' : state === 'working' ? 'Transcribiendo' : 'Hablar');
      hint.hidden = state !== 'recording' && state !== 'working';
      setText(hint, state === 'recording' ? `Grabando ${info || ''}. Toca el micrófono otra vez para parar.` : state === 'working' ? 'Pasando la voz a texto…' : '');
    },
  });
  micBtn.addEventListener('click', () => {
    if (micBtn.dataset.state === 'idle') input.dataset.base = input.value.trim();
    voice.toggle();
  });

  // -- render ------------------------------------------------------------

  function rebuild() {
    clear(log);
    group = null;
    live = null;
    liveBody = null;
    tools.clear();
    tickets.clear();
    awaiting.clear();
    count = 0;
    const events = S.conversation.events;
    if (!events.length && !S.stream) {
      log.append(emptyState('chat', S.maestro ? 'Empieza la conversación' : 'Sin Maestro',
        S.maestro ? 'Escribe o dicta lo que necesitas. El Maestro planifica, reparte el trabajo en tickets y te avisa cuando algo te espera.'
          : 'Elige un Maestro tocando arriba, o ábrelo en el ordenador.'));
    }
    for (const ev of events) add(ev);
    for (const echo of echoes) log.append(echo.el);
    if (S.stream) paintLive();
    requestAnimationFrame(() => toBottom(false));
  }

  renderHead();
  rebuild();
  renderStatus();
  grow();
  refreshComposer();

  return {
    update(keys, payload) {
      if (keys.has('conversation') || keys.has('snapshot')) {
        renderHead();
        rebuild();
      } else if (keys.has('ev') && payload && (payload.agent_id === 'maestro' || payload.agent_id === 'orq')) {
        if (payload.kind === 'text_delta') {
          if (!payload.parent) paintLive();
        } else if (payload.kind !== 'thinking' && payload.kind !== 'usage') {
          const blank = log.querySelector('.empty');
          if (blank) blank.remove();
          stick(() => add(payload));
        }
      }
      if (keys.has('maestro')) {
        renderHead();
        renderStatus();
      }
      if (keys.has('tickets')) {
        for (const card of tickets.values()) card.update();
        for (const [id, anchor] of [...awaiting]) if (ticketById(id)) stick(() => placeCard(id, anchor));
      }
      if (keys.has('maestro') || keys.has('link') || keys.has('sessions') || keys.has('phase')) {
        renderStatus();
        refreshComposer();
      }
      // Whether there is a voice service is only known after the relay's welcome.
      if (keys.has('phase') && (micBtn.dataset.state === 'idle' || micBtn.dataset.state === 'none')) voice.refresh();
    },
    unmount() {
      scroller.removeEventListener('scroll', onScroll);
      voice.dispose();
    },
  };
}
