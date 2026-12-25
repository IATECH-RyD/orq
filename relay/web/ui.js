// Pieces every screen shares: lab badges, model names with their effort, state pills, bars,
// toasts and the bottom sheet used for confirmations.

import { h, add, icon, clear, nova, fmtAge, setText } from './dom.js';
import { micButton } from './voice.js';
import { labColor, labLetter, labName, labLogo, engineLogo, engineName, engineOf, modelTag, EFFORT_LEVEL, agentStateClass, ticketClass, ticketTone, KIND_LABEL } from './labs.js';

// -- labs and models -----------------------------------------------------

/**
 * A brand's logo as an image (or two, for a single-colour mark: the stylesheet shows the white one on
 * the dark theme and the ink one on the light). `files` comes from labLogo / engineLogo.
 */
export function markImg(files, alt = '') {
  const img = (src, cls) => h('img', { class: 'mk' + cls, src, alt, draggable: false, decoding: 'async' });
  if (files.src) return img(files.src, '');
  return [img(files.dark, ' mk-dark'), img(files.light, ' mk-light')];
}

/** The lab's logo, or its letter on its colour when it has none. With `named`, the lab's name follows. */
export function labBadge(lab, name, named = false) {
  const logo = labLogo(lab);
  const title = labName(lab, name);
  // Next to the written name the logo is decoration; alone, it is what says which lab this is.
  const badge = h('span', { class: 'lab' + (logo ? ' has-logo' : ''), vars: { '--lab': labColor(lab) }, title },
    logo ? h('span', { class: 'lab-m' }, markImg(logo, named ? '' : title)) : h('span', { class: 'lab-l', text: labLetter(lab) }));
  if (named) badge.append(h('span', { class: 'lab-n', text: title }));
  return badge;
}

/** The engine a model runs through, as a pill: its logo and the name a person reads (`Claude Code`). */
export function engineEl(engine, { bare = false } = {}) {
  const id = String(engine || '').trim();
  if (!id || id === '-') return null;
  const logo = engineLogo(id);
  return h('span', { class: 'eng' + (bare ? ' bare' : ''), title: 'Motor: ' + engineName(id) },
    logo ? markImg(logo) : null, h('span', { class: 'eng-n', text: engineName(id) }));
}

/** Five bars, lit up to the effort level: low is one, max is all five. */
export function effortMeter(effort) {
  const level = EFFORT_LEVEL[effort] || 0;
  if (!level) return null;
  const meter = h('span', { class: 'effort', role: 'img', 'aria-label': 'esfuerzo ' + effort });
  for (let k = 1; k <= 5; k++) meter.append(h('i', { class: k <= level ? 'on' : '' }));
  return meter;
}

/** Model name in its lab's colour, then the effort as a meter and a word. */
export function modelEl(model, effort, lab, { dim = false, big = false } = {}) {
  const tag = modelTag(model, effort);
  const el = h('span', { class: 'model' + (dim ? ' dim' : '') + (big ? ' big' : ''), vars: { '--lab': labColor(lab) } },
    h('span', { class: 'model-n', text: tag.name }));
  if (tag.effort) add(el, effortMeter(tag.effort), h('span', { class: 'model-e', text: tag.effort }));
  return el;
}

/** `[G] neon high`: who a requested agent is (the `author` and `reviewers` of a ticket). */
export function reqEl(req, opts) {
  if (!req) return null;
  return h('span', { class: 'req' }, labBadge(req.lab, req.lab_name), modelEl(req.model, req.effort, req.lab, opts));
}

/** What the author of a ticket does, by its kind: writes, does (a research) or generates (an asset). */
export const authorVerb = (ticket) => (ticket.kind === 'research' ? 'hace' : ticket.kind === 'asset' ? 'genera' : 'escribe');

/** `escribe [G] neon high · revisa [A] sonnet medium`. */
export function whoLine(ticket) {
  const line = h('div', { class: 'who' });
  if (ticket.author) {
    line.append(h('span', { class: 'who-part' }, h('span', { class: 'who-v', text: authorVerb(ticket) }), reqEl(ticket.author)));
  }
  const reviewers = ticket.reviewers || [];
  if (reviewers.length) {
    line.append(h('span', { class: 'who-part' }, h('span', { class: 'who-v', text: 'revisa' }), reviewers.map((r) => reqEl(r))));
  }
  return line.childNodes.length ? line : null;
}

/** `[G] neon escribe → [O] gpt-5.5 revisa`, each in its pill: who a ticket goes through, read left to right. */
export function whoFlow(ticket) {
  const pill = (req, verb) => h('span', { class: 'flow-p' }, labBadge(req.lab, req.lab_name),
    h('b', { text: modelTag(req.model, req.effort).name }), h('span', { text: verb }));
  const parts = [];
  if (ticket.author) parts.push(pill(ticket.author, authorVerb(ticket)));
  for (const r of ticket.reviewers || []) parts.push(pill(r, 'revisa'));
  if (!parts.length) return null;
  const line = h('div', { class: 'flow' });
  parts.forEach((part, k) => add(line, k ? icon('arrow', 'flow-a') : null, part));
  return line;
}

/** The engine of a requested agent, from its label (`agy:gemini-4-neon@high`). */
export const reqEngine = (req) => (req && engineOf(req.label)) || '';

// -- states --------------------------------------------------------------

export function agentPill(state) {
  const cls = agentStateClass(state);
  return h('span', { class: 'pill as-' + cls }, h('i', { class: 'dot' }), h('span', { class: 'pill-t', text: state || '—' }));
}

export function updateAgentPill(pill, state) {
  const cls = 'pill as-' + agentStateClass(state);
  if (pill.className !== cls) pill.className = cls;
  setText(pill.lastChild, state || '—');
}

export function ticketPill(ticket) {
  const round = ticket.round ? ' · r' + ticket.round : '';
  return h('span', { class: 'pill ts-' + ticketClass(ticket) + ' tone-' + ticketTone(ticket) }, h('i', { class: 'dot' }),
    h('span', { class: 'pill-t', text: (ticket.label || ticket.state || '') + round }));
}

export const kindLabel = (kind) => KIND_LABEL[kind] || kind || '';

// -- what waits ----------------------------------------------------------

/** The four kinds of thing that wait for the person (state.js `waitingBySection`), each with its meaning. */
export const WAIT_KINDS = [
  { key: 'permisos', tone: 'perm', one: 'Permiso', many: 'Permisos' },
  { key: 'preguntas', tone: 'warn', one: 'Pregunta', many: 'Preguntas' },
  { key: 'listos', tone: 'ok', one: 'Listo', many: 'Listos' },
  { key: 'fallos', tone: 'bad', one: 'Fallo', many: 'Fallos' },
];

/**
 * Four boxes with how many of each wait. The four always stand, so that each meaning keeps its place;
 * an empty one is dimmed. `onPick(key)` makes them buttons; `href(key)` makes them links.
 */
export function waitBoxes(groups, { onPick, href, label = 'Lo que te espera' } = {}) {
  return h('nav', { class: 'ws', 'aria-label': label }, WAIT_KINDS.map((kind) => {
    const n = (groups[kind.key] || []).length;
    const kids = [h('b', { text: String(n) }), h('span', { text: n === 1 ? kind.one : kind.many })];
    const cls = 'ws-b tone-' + kind.tone + (n ? '' : ' off');
    if (href) return n ? h('a', { class: cls, href: href(kind.key) }, kids) : h('span', { class: cls }, kids);
    return h('button', { type: 'button', class: cls, disabled: !n, on: { click: () => onPick(kind.key) } }, kids);
  }));
}

/** A horizontal bar filled to `used` (0..1). Green, then amber from 70 %, red from 85 %. */
export function bar(used, extra = '') {
  const value = Math.max(0, Math.min(1, Number(used) || 0));
  const level = value >= 0.85 ? 'hot' : value >= 0.7 ? 'warm' : 'cool';
  const fill = h('i');
  fill.style.width = (value * 100).toFixed(1) + '%';
  return h('span', { class: `bar ${level} ${extra}`.trim(), role: 'img', 'aria-label': Math.round(value * 100) + ' %' }, fill);
}

/** A span whose text is the time since `since` (or the fixed span until `until`); app.js ticks it. */
export function ageEl(since, until) {
  const el = h('span', { class: 'age' });
  if (since) {
    if (until) el.textContent = fmtAge(until - since);
    else {
      el.dataset.since = String(since);
      el.textContent = fmtAge(Date.now() / 1000 - since);
    }
  }
  return el;
}

export function tickAges(root = document) {
  const now = Date.now() / 1000;
  for (const el of root.querySelectorAll('[data-since]')) setText(el, fmtAge(now - Number(el.dataset.since)));
}

/** Nothing to show: the nova, a small icon that says of what, and what to do about it. */
export function emptyState(iconName, title, text, action) {
  return h('div', { class: 'empty' },
    h('div', { class: 'empty-i' }, iconName instanceof Node ? iconName : [nova('lg'), h('span', { class: 'empty-k' }, icon(iconName))]),
    h('h2', { class: 'empty-t', text: title }),
    text ? h('p', { class: 'empty-p', text }) : null,
    action || null);
}

export function button(label, { kind = '', iconName = '', onClick, disabled = false, title = '' } = {}) {
  return h('button', { type: 'button', class: ('btn ' + kind).trim(), disabled, title: title || null, on: { click: onClick } },
    iconName ? icon(iconName) : null, h('span', { text: label }));
}

export function sectionTitle(text, aside) {
  return h('div', { class: 'sec' }, h('h2', { class: 'sec-t', text }), aside ? h('span', { class: 'sec-a' }, aside) : null);
}

// -- an order that takes long ---------------------------------------------

/** An order that outlasted the app's wait (net.js) may still be running: it is not said to have failed.
 *  `where`: whose state will tell how it ends. */
export function orderError(err, where) {
  if (err && err.code === 'timeout') {
    toast(`La orden sigue en curso: el ordenador aún no ha contestado. El resultado llegará por el estado de ${where}.`, { ms: 9000 });
  } else toast(err.message, { kind: 'error' });
}

/** The `late` of such an order (`net.order`): a refusal that arrives afterwards, which no state would tell. */
export function lateRefusal(where) {
  return (err) => toast(`${where}: ${err.message.replace(/\s*Para integrarlo igualmente:.*$/s, '')}`, { kind: 'error', ms: 12000 });
}

// -- toasts --------------------------------------------------------------

/** A short message at the bottom. `kind`: info | ok | error. `action`: {label, run}. */
export function toast(text, { kind = 'info', action = null, ms = 0 } = {}) {
  const root = document.getElementById('toast-root');
  if (!root || !text) return;
  const el = h('div', { class: 'toast ' + kind, role: kind === 'error' ? 'alert' : 'status' },
    h('span', { class: 'toast-t', text: String(text) }));
  let gone = false;
  const close = () => {
    if (gone) return;
    gone = true;
    el.classList.add('out');
    setTimeout(() => el.remove(), 220);
  };
  // A swipe to either side takes it away, with a finger.
  let x0 = null, dx = 0;
  el.addEventListener('pointerdown', (event) => {
    if (event.target.closest('button')) return;
    x0 = event.clientX; dx = 0;
    el.setPointerCapture(event.pointerId);
    el.style.transition = 'none';
  });
  el.addEventListener('pointermove', (event) => {
    if (x0 === null) return;
    dx = event.clientX - x0;
    el.style.transform = `translateX(${dx}px)`;
    el.style.opacity = String(Math.max(0.2, 1 - Math.abs(dx) / 220));
  });
  const release = () => {
    if (x0 === null) return;
    x0 = null;
    el.style.transition = 'transform .2s, opacity .2s';
    if (Math.abs(dx) > 70) {
      gone = true;
      el.style.transform = `translateX(${dx > 0 ? 120 : -120}%)`;
      el.style.opacity = '0';
      setTimeout(() => el.remove(), 200);
    } else {
      el.style.transform = '';
      el.style.opacity = '';
    }
  };
  el.addEventListener('pointerup', release);
  el.addEventListener('pointercancel', release);
  if (action) {
    el.append(h('button', { type: 'button', class: 'toast-a', text: action.label, on: { click: () => { close(); action.run(); } } }));
  }
  el.append(h('button', { type: 'button', class: 'toast-x', 'aria-label': 'Cerrar', on: { click: close } }, icon('close')));
  root.append(el);
  while (root.childNodes.length > 3) root.firstChild.remove();
  setTimeout(close, ms || (kind === 'error' ? 9000 : 4500));
}

// -- bottom sheet --------------------------------------------------------

let openSheet = null;

export function closeSheet() {
  if (openSheet) openSheet.close();
}

/**
 * A sheet that slides up from the bottom, as a modal <dialog>: the browser traps the focus and
 * closes it with Escape or the phone's back button. Returns `{el, body, close}`.
 */
export function sheet({ title, content, onClose } = {}) {
  closeSheet();
  const root = document.getElementById('sheet-root');
  const body = h('div', { class: 'sheet-b' }, content || null);
  const dialog = h('dialog', { class: 'sheet', 'aria-label': title || 'Diálogo' },
    h('div', { class: 'sheet-in' },
      h('div', { class: 'sheet-h' },
        h('h2', { class: 'sheet-t', text: title || '' }),
        h('button', { type: 'button', class: 'icon-btn', 'aria-label': 'Cerrar', on: { click: () => api.close() } }, icon('close'))),
      body));
  let closed = false;
  const api = {
    el: dialog,
    body,
    close() {
      if (closed) return;
      closed = true;
      if (openSheet === api) openSheet = null;
      if (dialog.open) dialog.close();
      dialog.remove();
      if (onClose) onClose();
    },
  };
  // The dialog has no padding of its own: a click whose target is the dialog fell on the backdrop.
  dialog.addEventListener('click', (e) => {
    if (e.target === dialog) api.close();
  });
  dialog.addEventListener('close', () => api.close());
  clear(root).append(dialog);
  dialog.tabIndex = -1;
  if (dialog.showModal) dialog.showModal();
  else dialog.setAttribute('open', '');
  // Start on the sheet itself, or on its text field: no button looks pressed before anyone chose.
  const field = dialog.querySelector('textarea, input');
  (field || dialog).focus({ preventScroll: true });
  openSheet = api;
  return api;
}

/**
 * Ask before doing something. Resolves `{value}` (the text typed, if `input` was asked for) or null.
 * `input`: {label, placeholder, required, value (what is there to start with), single (one line), max,
 * voice (false: no microphone next to the field)}.
 * `danger` paints the confirming button red.
 */
export function confirm({ title, text, detail, confirmLabel = 'Confirmar', danger = false, input = null }) {
  return new Promise((resolve) => {
    let done = false;
    let field = null;
    let mic = null;
    const finish = (result) => {
      if (done) return;
      done = true;
      if (mic) mic.dispose();
      resolve(result);
      box.close();
    };
    const content = h('div', { class: 'confirm' });
    if (text) content.append(h('p', { class: 'confirm-t', text }));
    if (detail) content.append(h('p', { class: 'confirm-d', text: detail }));
    const go = button(confirmLabel, { kind: danger ? 'danger' : 'primary', onClick: () => finish({ value: field ? field.value.trim() : '' }) });
    if (input) {
      field = input.single
        ? h('input', { class: 'field', type: 'text', placeholder: input.placeholder || '', 'aria-label': input.label || '', maxLength: input.max || 200 })
        : h('textarea', { class: 'field', rows: 3, placeholder: input.placeholder || '', 'aria-label': input.label || '', maxLength: input.max || 4000 });
      if (input.value) field.value = String(input.value);
      if (input.voice !== false) mic = micButton(field);
      if (input.single) field.addEventListener('keydown', (event) => { if (event.key === 'Enter' && !go.disabled) go.click(); });
      if (input.required) {
        go.disabled = true;
        field.addEventListener('input', () => { go.disabled = !field.value.trim(); });
      }
      add(content, input.label ? h('label', { class: 'field-l', text: input.label }) : null,
        mic ? h('div', { class: 'field-mic' }, field, mic) : field);
    }
    content.append(h('div', { class: 'confirm-a' }, button('Ahora no', { onClick: () => finish(null) }), go));
    const box = sheet({ title, content, onClose: () => finish(null) });
  });
}

// -- switching the computer on -------------------------------------------

/** «Encender el ordenador», when the relay can (Wake-on-LAN) and the computer is off; else null.
 * After a press it waits a while saying so: a computer takes a minute or two to start and connect. */
export function wakeButton(ctx, S, kind = 'primary') {
  if (!S.wake || !ctx.net || !ctx.net.wake) return null;
  const waking = Date.now() < (wakeButton.until || 0);
  const el = button(waking ? 'Encendiendo…' : 'Encender el ordenador', { kind, iconName: 'power', disabled: waking, onClick: async () => {
    el.disabled = true;
    try {
      await ctx.net.wake();
      wakeButton.until = Date.now() + 90_000;
      setText(el.lastChild, 'Encendiendo…');
      toast('Señal de encendido enviada. El ordenador suele tardar uno o dos minutos en arrancar y abrir orq rc.', { kind: 'ok', ms: 9000 });
      setTimeout(() => {
        if (el.isConnected) {
          el.disabled = false;
          setText(el.lastChild, 'Encender otra vez');
        }
      }, 90_000);
    } catch (err) {
      el.disabled = false;
      toast((err && err.message) || 'No se pudo encender el ordenador.', { kind: 'error' });
    }
  } });
  return el;
}
