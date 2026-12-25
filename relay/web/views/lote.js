// «Integrar todos» (src/orq/core/lote.py) on the phone. With two or more tickets that could go in, «Te esperan»
// offers the button; it asks the computer for the plan (`batch.plan`: the order, why each one goes where it
// goes, the ones left out and why) and shows it before anything is asked. On a yes, the batch is asked for only
// if the plan is still the one shown (`batch.run` sends back the tickets and commits the person saw); if it
// changed, nothing is asked and the new plan is shown instead. While the batch runs, each ticket says whether it
// is going in or waits its turn; if the batch stops, a card says where and why (the summary lote writes).

import { h, icon, clear, setText, fmtAgo } from '../dom.js';
import { S, canOrder } from '../state.js';
import { button, sheet, toast, orderError, lateRefusal } from '../ui.js';
import { route } from './esquema.js';

const SEEN_KEY = 'orq.lote.visto';

/** What the computer sent about batches, or null (an orq that predates «Integrar todos» on the phone). */
export function batchOf(state = S) {
  const b = state && state.batch;
  return b && typeof b === 'object' && typeof b.candidates === 'number' ? b : null;
}

/** Whether «Integrar todos» is offered: an orq that knows it, and two or more that could go in. */
export function offersAll(state = S) {
  const b = batchOf(state);
  return !!b && b.candidates >= 2;
}

/** What `batch.run` sends back: the tickets and commits of the plan shown, in its order. */
export const shownOf = (plan) => (plan && Array.isArray(plan.places) ? plan.places.map((p) => ({ id: String(p.id), commit: String(p.commit || '') })) : []);

/** A ticket's place in its batch, in words: «2 de 3 · espera su turno: antes va T-012». */
export function batchText(t) {
  const b = t && t.batch;
  if (!b || typeof b !== 'object') return '';
  const where = `Lote · ${b.pos} de ${b.total}`;
  if (b.running || t.state === 'MERGING') return `${where} · se integra ahora`;
  return `${where} · ` + (b.wait ? `espera su turno: ${b.wait}` : 'le toca ahora');
}

/** The line a ticket of a batch carries on its card, or null. */
export function batchLine(t) {
  const said = batchText(t);
  if (!said) return null;
  const now = !!(t.batch.running || t.state === 'MERGING');
  return h('p', { class: 'lt-pos' + (now ? ' now' : '') }, now ? h('i', { class: 'spin' }) : icon('wait'), h('span', { text: said }));
}

const seenBatch = () => {
  try {
    return localStorage.getItem(SEEN_KEY) || '';
  } catch {
    return '';
  }
};

/** How the last batch ended, while the person has not said «Entendido» (kept on this phone), or null. */
export function batchEndCard(onSeen = () => {}) {
  const b = batchOf();
  const last = b && b.last && typeof b.last === 'object' ? b.last : null;
  if (!last || !last.text || seenBatch() === last.batch) return null;
  const stopped = !!last.stopped;
  const head = String(last.text).split('. ')[0];
  const rest = String(last.text).slice(head.length + 2);
  const seen = () => {
    try {
      localStorage.setItem(SEEN_KEY, String(last.batch));
    } catch { /* it comes back with the next drawing: nothing is lost */ }
    onSeen();
  };
  return h('section', { class: 'lt-end card tone-' + (stopped ? 'bad' : 'ok'), 'aria-label': head, data: { section: 'lote' } },
    h('div', { class: 'lt-end-h' },
      h('span', { class: 'lt-end-i' }, icon(stopped ? 'warn' : 'merge')),
      h('div', { class: 'lt-end-t' }, h('b', { text: head }), h('span', { text: (last.batch ? last.batch + ' · ' : '') + (last.at ? fmtAgo(last.at) : '') }))),
    rest ? h('p', { class: 'lt-end-x', text: rest }) : null,
    h('div', { class: 'lt-end-a' },
      stopped && last.failed ? h('a', { class: 'btn small', href: route('ticket', last.failed) }, h('span', { text: `Ver ${last.failed}` }), icon('chevron')) : null,
      button('Entendido', { kind: 'small', onClick: seen })));
}

/** The plan as it reads before saying yes: the order with its reasons, what is left out and why. */
export function planView(plan, { changed = false } = {}) {
  const out = h('div', { class: 'lt-plan' });
  if (changed) out.append(h('p', { class: 'inline-warn' }, icon('warn'), h('span', { text: 'El plan cambió mientras lo mirabas: no se pidió nada. Este es el de ahora.' })));
  if (!plan || plan.problem) {
    out.append(h('p', { class: 'inline-warn' }, icon('warn'), h('span', { text: 'No hay plan: ' + ((plan && plan.problem) || 'el ordenador no lo dio.') })));
    return out;
  }
  if (Array.isArray(plan.ahead) && plan.ahead.length) {
    out.append(h('p', { class: 'lt-ahead', text: `Ya pedido antes, va primero: ${plan.ahead.join(', ')}.` }));
  }
  const places = Array.isArray(plan.places) ? plan.places : [];
  if (places.length) {
    out.append(h('h3', { class: 'lt-h', text: `Orden para integrar en ${plan.target} (${places.length})` }),
      h('ol', { class: 'lt-order' }, places.map((p, i) => h('li', { class: 'lt-p' },
        h('span', { class: 'lt-n', text: String(i + 1) }),
        h('div', { class: 'lt-pt' },
          h('div', { class: 'lt-pid' }, h('span', { class: 'tk-id', text: p.id }), h('span', { class: 'lt-title', text: p.title || '' })),
          p.reason ? h('p', { class: 'lt-why', text: p.reason }) : null)))));
  } else {
    out.append(h('p', { class: 'quiet', text: `No hay nada que integrar en ${plan.target} de una vez.` }));
  }
  const left = Array.isArray(plan.left) ? plan.left : [];
  if (left.length) {
    const total = Math.max(left.length, Number(plan.left_total) || 0);
    out.append(h('h3', { class: 'lt-h out', text: `Quedan fuera (${total})` }),
      h('ul', { class: 'lt-left' }, left.map((l) => h('li', { class: 'lt-l' },
        h('div', { class: 'lt-pid' }, h('span', { class: 'tk-id', text: l.id }), h('span', { class: 'lt-title', text: l.title || '' })),
        h('p', { class: 'lt-why', text: l.reason || '' }),
        Array.isArray(l.files) && l.files.length ? h('div', { class: 'lt-files' }, l.files.map((f) => h('code', { text: f }))) : null))));
  }
  if (plan.rehearsed === false) {
    out.append(h('p', { class: 'inline-warn' }, icon('info'), h('span', { text: 'Sin ensayo: el git del ordenador no lo permite, así que el orden va por dependencias y llegada; si una choca, el lote se para ahí.' })));
  }
  return out;
}

/** What happens on a yes, as the terminal says it: whether the branch is published after each one (`publishes`,
 *  `[integrate] push` of the profile). An orq that does not send it is read as not publishing, as before. */
export function ruleText(plan) {
  return 'Cada uno, un commit con sus compuertas, de uno en uno y en este orden. Si uno no se integra, los que quedan no se intentan y te llega un aviso. '
    + (plan && plan.publishes === true ? 'Después de cada uno se publica la rama (nunca forzado).' : 'orq nunca hace push.');
}

let open = null;      // the sheet of «Integrar todos» on screen: a second tap brings nothing new (B7 of T-049)

/** «Integrar todos»: the plan in a sheet, and the batch on a yes. A second tap while it is open does nothing. */
export async function openBatchPlan(ctx) {
  if (open) return open;
  const body = h('div', { class: 'lt-sheet' }, h('div', { class: 'loading' }, h('i', { class: 'spin' }), h('span', { text: 'orq calcula el orden…' })));
  const box = sheet({ title: 'Integrar todos', content: body, onClose: () => { if (open === box) open = null; } });
  open = box;
  let plan = null;
  try {
    plan = (await ctx.net.order({ op: 'batch.plan' }, { timeout: 120000 })).plan;
  } catch (err) {
    clear(body).append(h('p', { class: 'inline-warn' }, icon('warn'), h('span', { text: err.message })));
    return box;
  }
  const draw = (changed) => {
    const places = plan && !plan.problem && Array.isArray(plan.places) ? plan.places.length : 0;
    const said = h('p', { class: 'pl-err', role: 'alert' });
    const go = button(places ? `Sí, integrar ${places === 1 ? 'el 1' : 'los ' + places}` : 'Nada que integrar', {
      kind: 'go', iconName: 'merge', disabled: !places || !canOrder(), onClick: () => run(go, said),
    });
    clear(body).append(planView(plan, { changed }),
      places ? h('p', { class: 'lt-rule', text: ruleText(plan) }) : null,
      said,
      h('div', { class: 'confirm-a' }, button('Ahora no', { onClick: () => box.close() }), go));
  };
  async function run(go, said) {
    go.disabled = true;
    setText(said, '');
    try {
      const res = await ctx.net.order({ op: 'batch.run', shown: shownOf(plan) }, { timeout: 120000, late: lateRefusal('Integrar todos') });
      box.close();
      toast(res.text || 'Integración pedida.', { kind: res.stopped ? 'error' : 'ok', ms: 9000 });
    } catch (err) {
      const answer = err && err.code === 'rejected' ? err.result : null;
      if (answer && answer.changed && answer.plan) {
        plan = answer.plan;
        draw(true);
        return;
      }
      if (err && err.code === 'timeout') {
        // it may still be going through them: no «try again» on a button that would ask for it twice
        box.close();
        orderError(err, 'los tickets');
        return;
      }
      setText(said, err.message);
      go.disabled = !canOrder();
    }
  }
  draw(false);
  return box;
}

/** The button, on top of «Listos para integrar». */
export function integrateAllRow(ctx) {
  const b = batchOf();
  if (!offersAll()) return null;
  return h('div', { class: 'lt-all' },
    button(`Integrar todos (${b.candidates})`, { kind: 'go', iconName: 'merge', disabled: !canOrder(), onClick: () => openBatchPlan(ctx) }),
    h('span', { class: 'lt-all-t', text: 'orq calcula el orden y te lo enseña antes.' }));
}
