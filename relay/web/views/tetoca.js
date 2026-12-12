// «Te toca» (src/orq/core/pendientes.py): what the Maestro left for the person to do, pinned on top of «Te
// esperan». Each step is a row the size of a thumb with its box: a tap marks it done or takes it back
// (`todo.mark`, with the revision of the list this phone saw: if the Maestro put another list meanwhile, nothing
// is marked and the new one is drawn). Putting or clearing the list is the Maestro's: the phone does not.
// The text of a step is plain text; only the tickets it names (T-012) become links.

import { h, icon } from '../dom.js';
import { S, canOrder, emit } from '../state.js';
import { toast } from '../ui.js';
import { route } from './esquema.js';

/** The list the computer sent, or null (an orq that predates it). */
export function todoOf(state = S) {
  const t = state && state.todo;
  return t && typeof t === 'object' && Array.isArray(t.steps) ? t : null;
}

/** The tickets a step names, once each, in the order it names them (as core/pendientes.py `named_in`). */
export function ticketsIn(text) {
  const seen = [];
  for (const m of String(text || '').matchAll(/(?<![A-Za-z0-9])T-(\d{1,6})(?![A-Za-z0-9])/g)) {
    const id = 'T-' + String(Number(m[1])).padStart(3, '0');
    if (!seen.includes(id)) seen.push(id);
  }
  return seen;
}

/** «2 de 4 hechos», or what is left. */
export function progressText(steps) {
  const done = steps.filter((s) => s.done).length;
  if (!steps.length) return '';
  if (done === steps.length) return steps.length === 1 ? 'Hecho' : `Hechos los ${steps.length}`;
  const left = steps.length - done;
  return (left === 1 ? 'Te queda 1' : `Te quedan ${left}`) + (done ? ` · ${done} de ${steps.length} hechos` : '');
}

/** The list as the computer answered after a mark (or a refusal), kept at once. */
function keep(todo) {
  if (todo && typeof todo === 'object' && Array.isArray(todo.steps)) {
    S.todo = todo;
    emit('todo');
  }
}

/**
 * The card, or null when there is nothing to show (no list, or an orq before it). `marking`: the steps whose
 * order is on its way (a Set of numbers, kept by the view so that a redraw does not forget it).
 */
export function todoCard(ctx, marking = new Set(), redraw = () => {}) {
  const todo = todoOf();
  if (!todo) return null;
  if (todo.note && !todo.steps.length) {
    return h('section', { class: 'todo card', 'aria-label': 'Te toca' },
      h('p', { class: 'inline-warn' }, icon('warn'), h('span', { text: 'La lista «Te toca» del ordenador no se puede leer: ' + todo.note })));
  }
  if (!todo.steps.length) return null;
  const able = canOrder();
  const all = todo.steps.every((s) => s.done);

  async function mark(step, done, box) {
    if (marking.has(step.n)) return;
    marking.add(step.n);
    redraw();
    try {
      const res = await ctx.net.order({ op: 'todo.mark', n: step.n, done, rev: todo.rev });
      keep(res.todo);
      if (done && res.todo && Array.isArray(res.todo.steps) && res.todo.steps.every((s) => s.done)) toast('Hecho todo lo que te tocaba.', { kind: 'ok' });
    } catch (err) {
      box.checked = !done;
      const answer = err && err.code === 'rejected' ? err.result : null;
      if (answer && answer.todo) keep(answer.todo);         // the list changed: the new one is drawn
      toast(answer && answer.changed ? 'La lista cambió mientras la mirabas: no se marcó nada. Mira la nueva.' : err.message, { kind: 'error' });
    }
    marking.delete(step.n);
    redraw();
  }

  const row = (step) => {
    const busy = marking.has(step.n);
    const box = h('input', { type: 'checkbox', class: 'todo-c', disabled: !able || busy, 'aria-label': `Paso ${step.n}: ${step.done ? 'hecho' : 'por hacer'}` });
    box.checked = !!step.done;
    box.addEventListener('change', () => mark(step, box.checked, box));
    const named = ticketsIn(step.text);
    return h('li', { class: 'todo-s' + (step.done ? ' done' : '') + (busy ? ' busy' : '') },
      h('label', { class: 'todo-row' },
        box,
        h('span', { class: 'todo-m', 'aria-hidden': 'true' }, busy ? h('i', { class: 'spin' }) : icon('check')),
        h('span', { class: 'todo-n', text: String(step.n) }),
        h('span', { class: 'todo-t', text: step.text })),
      named.length ? h('div', { class: 'todo-links' }, named.map((id) => h('a', { class: 'chip link', href: route('ticket', id), text: id }))) : null);
  };

  return h('section', { class: 'todo card' + (all ? ' all' : ''), 'aria-label': 'Te toca', data: { section: 'tetoca' } },
    h('div', { class: 'todo-h' },
      h('span', { class: 'todo-i' }, icon(all ? 'check' : 'user')),
      h('div', { class: 'todo-ht' }, h('h2', { tabIndex: -1, text: 'Te toca' }), h('span', { class: 'todo-p', text: progressText(todo.steps) }))),
    h('ol', { class: 'todo-l' }, todo.steps.map(row)),
    todo.note ? h('p', { class: 'todo-note', text: todo.note }) : null);
}

