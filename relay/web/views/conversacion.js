// Conversación: the person's talk with the Maestro, and nothing else: what the person wrote, what the Maestro
// says to them (and what it publishes for them to read), and why a turn failed. What the Maestro ran, orq's
// notices to it, messages from other sessions and the Maestro's log are in «Actividad» (actividad.js decides).

import { h, icon, clear, setText, fmtClock, shorten, framed } from '../dom.js';
import { S, canOrder } from '../state.js';
import { labColor } from '../labs.js';
import { markdown } from '../md.js';
import { labBadge, modelEl, agentPill, updateAgentPill, toast, emptyState } from '../ui.js';
import { openMaestroMenu, openMaestroPicker } from './maestro.js';
import { fileRoute } from './ticket.js';
import { vLabel } from '../artefactos.js';
import { createSorter, saidSoFar, newActivity, countLabel } from '../actividad.js';
import { atEnd, placeOf, goBackTo, itemKey } from '../lugar.js';

const DRAFT_KEY = 'orq.draft';
const MAX_MESSAGE = 60000;
/** Where the person left each conversation, while the app stays open: `{end, k, off, top, seen}`. */
const places = new Map();

function stamp(ts) {
  return h('time', { class: 'when', text: fmtClock(ts) });
}

export function mount(root, ctx) {
  const scroller = ctx.scroller;
  const head = h('div', { class: 'conv-head' });
  const log = h('div', { class: 'conv-log', role: 'log', 'aria-live': 'off' });
  const status = h('div', { class: 'conv-status', hidden: true });
  const dock = h('div', { class: 'conv-dock' });
  const unread = h('span', { class: 'conv-jump-n', hidden: true });
  const jump = h('button', { type: 'button', class: 'conv-jump', hidden: true, 'aria-label': 'Ir a lo último', on: { click: () => toBottom(true) } }, icon('down'), unread);
  root.append(h('div', { class: 'conv' }, head, log, jump, dock));

  let sort = createSorter();         // what of each event is for the chat
  let live = null;                   // the block the Maestro is writing in
  let liveBody = null;
  const echoes = [];                 // messages sent from here, until the PC echoes them
  let shown = '';                    // the conversation drawn now
  let seen = 0;                      // the last message the person had in front at the end of the chat
  let lastTs = 0;                    // ...and the last one drawn
  let count = 0;

  // -- scrolling ---------------------------------------------------------
  // At the end of the chat what arrives is followed; higher up nothing moves: the arrow says how many are new.

  const unseen = () => [...log.children].filter((e) => e.dataset.m && Number(e.dataset.ts) > seen).length;

  function arrow(show) {
    const n = show ? unseen() : 0;
    jump.hidden = !show;
    unread.hidden = !n;
    setText(unread, countLabel(n));
    jump.setAttribute('aria-label', n ? `Ir a lo último: ${n} ${n === 1 ? 'mensaje nuevo' : 'mensajes nuevos'}` : 'Ir a lo último');
  }

  function caughtUp() {
    seen = lastTs;
    arrow(false);
  }

  function toBottom(smooth) {
    scroller.scrollTo({ top: scroller.scrollHeight, behavior: smooth ? 'smooth' : 'auto' });
    caughtUp();
  }

  function stick(fn) {
    const was = atEnd(scroller);
    fn();
    if (was) toBottom(false);
    else arrow(true);
  }

  const onScroll = () => {
    if (atEnd(scroller)) caughtUp();
  };
  scroller.addEventListener('scroll', onScroll, { passive: true });

  // -- head --------------------------------------------------------------

  function headLine(m) {
    const ctx = m.context || {};
    const used = ctx.tokens && ctx.window ? Math.round((ctx.tokens / ctx.window) * 100) : null;
    return [used != null ? `contexto ${used} %` : '', S.conversation.id || ''].filter(Boolean).join(' · ');
  }

  const fresh = h('span', { class: 'tag conv-new', hidden: true });

  function renderFresh() {
    const n = newActivity(S.conversation.events, S.sid);
    fresh.hidden = !n;
    setText(fresh, countLabel(n));
    fresh.setAttribute('aria-label', `${n} sin ver en Actividad`);
  }

  function renderHead() {
    clear(head);
    renderFresh();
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
          fresh,
          icon('more')));
    } else {
      head.append(h('button', { type: 'button', class: 'conv-who none', on: { click: () => openMaestroPicker(ctx) } },
        h('span', { class: 'conv-who-t' }, h('b', { text: 'Sin Maestro' }), h('span', { class: 'conv-title', text: 'Toca para elegir uno' })), icon('chevron')));
    }
  }

  // -- blocks ------------------------------------------------------------

  /** Append a block; `ev` names it (to find it after a redraw) and `message` makes it count as one. */
  function push(el, ev, message = false) {
    if (ev) {
      el.dataset.k = itemKey(ev);
      el.dataset.ts = String(ev.ts || 0);
      if (message) {
        el.dataset.m = '1';
        lastTs = Math.max(lastTs, Number(ev.ts) || 0);
      }
    }
    // the answer being written and what was just sent stay below what already arrived
    if (live && live.parentNode === log) log.insertBefore(el, live);
    else log.append(el);
    count += 1;
    return el;
  }

  function draw(item, ev) {
    if (item.type === 'me') {
      const at = echoes.findIndex((e) => e.text === item.text);
      if (at !== -1) {
        echoes[at].el.remove();
        echoes.splice(at, 1);
      }
      push(h('div', { class: 'me' }, h('div', { class: 'me-b' }, h('p', { class: 'me-t', text: item.text }), stamp(ev.ts))), ev, true);
    } else if (item.type === 'say') {
      push(h('div', { class: 'say' }, markdown(item.text), stamp(ev.ts)), ev, true);
    } else if (item.type === 'artifact') {
      // the Maestro published something to read: touching it opens it (orq artefacto add)
      const art = item.art;
      push(h('a', { class: 'conv-art', href: fileRoute(String(art.id), String(art.name)) },
        h('span', { class: 'conv-art-i' }, icon('sheets')),
        h('span', { class: 'conv-art-t' }, h('b', { text: String(art.title || art.id) + ' ' + vLabel(art.version) }),
          h('span', { text: 'Artefacto publicado · tócalo para leerlo' })),
        stamp(ev.ts), icon('chevron')), ev, true);
    } else if (item.type === 'bad') {
      push(h('div', { class: 'cline bad' }, h('span', { class: 'cline-t', text: item.text }), ev.ts ? stamp(ev.ts) : null), ev, true);
    } else if (item.type === 'end' && count) {
      push(h('div', { class: 'turn-end', 'aria-hidden': 'true' }));
    }
  }

  function feed(ev) {
    const { chat } = sort(ev);
    if (!ev.parent && (ev.kind === 'text' || ev.kind === 'result' || ev.kind === 'exit')) dropLive();
    if (!chat) return;
    const blank = log.querySelector('.empty');
    if (blank) blank.remove();
    stick(() => draw(chat, ev));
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
    const text = S.stream && !sort.aside() ? saidSoFar(S.stream) : '';
    if (!text) {
      dropLive();
      return;
    }
    stick(() => {
      if (!live) {
        const blank = log.querySelector('.empty');
        if (blank) blank.remove();
        liveBody = h('div', { class: 'say-live' });
        live = h('div', { class: 'say writing' }, liveBody, h('i', { class: 'caret' }));
        log.append(live);
      } else if (live !== log.lastElementChild) {
        log.append(live);
      }
      liveBody.replaceChildren(markdown(text));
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

  const keep = () => {
    if (shown) places.set(shown, { ...placeOf(scroller, log), seen });
  };

  /** Draw the whole conversation again (a new picture from the computer, another conversation) without moving
   *  the person: at the end they stay at the end; higher up, on what they were reading. */
  function rebuild() {
    keep();
    shown = `${S.sid}|${S.conversation.id}`;
    const place = places.get(shown);
    clear(log);
    live = null;
    liveBody = null;
    sort = createSorter();
    count = 0;
    lastTs = 0;
    seen = place ? place.seen : 0;
    for (const ev of S.conversation.events) {
      const { chat } = sort(ev);
      if (chat) draw(chat, ev);
    }
    if (!count && !S.stream && !echoes.length) {
      log.append(emptyState('chat', S.maestro ? 'Empieza la conversación' : 'Sin Maestro',
        S.maestro ? 'Escribe o dicta lo que necesitas. El Maestro planifica, reparte el trabajo en tickets y te avisa cuando algo te espera.'
          : 'Elige un Maestro tocando arriba, o ábrelo en el ordenador.'));
    }
    for (const echo of echoes) log.append(echo.el);
    if (S.stream) paintLive();
    const settle = () => {
      if (!place || place.end) toBottom(false);
      else {
        goBackTo(scroller, log, place);
        arrow(!atEnd(scroller));
      }
    };
    settle();
    requestAnimationFrame(settle);      // once more when the sizes are final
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
          feed(payload);
          renderFresh();
        }
      }
      if (keys.has('maestro')) {
        renderHead();
        renderStatus();
      }
      if (keys.has('maestro') || keys.has('link') || keys.has('sessions') || keys.has('phase')) {
        renderStatus();
        refreshComposer();
      }
      // Whether there is a voice service is only known after the relay's welcome.
      if (keys.has('phase') && (micBtn.dataset.state === 'idle' || micBtn.dataset.state === 'none')) voice.refresh();
    },
    unmount() {
      keep();
      scroller.removeEventListener('scroll', onScroll);
      voice.dispose();
    },
  };
}
