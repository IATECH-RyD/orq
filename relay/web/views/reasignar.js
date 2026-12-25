// Reassign a ticket to another installed engine or model (src/orq/core/reassign.py).
// Kept in its own view module so views/ticket.js stays small.

import { h, clear } from '../dom.js';
import { S } from '../state.js';
import { labBadge, engineEl, modelEl, sheet, confirm, toast, orderError, lateRefusal } from '../ui.js';

function loading(text) {
  return h('div', { class: 'loading' }, h('i', { class: 'spin' }), h('span', { text }));
}

function failed(text) {
  return h('p', { class: 'sheet-err', text });
}

/** Engines installed on the PC (from S.auto.limits.engines), plus local Ollama models if running. */
function installedChoices(rawChoices) {
  const list = Array.isArray(rawChoices) ? rawChoices : [];
  const engines = S.auto && S.auto.limits && Array.isArray(S.auto.limits.engines) ? S.auto.limits.engines : null;
  if (!engines || !engines.length) return list;
  const ok = new Set(engines.map((e) => e.id));
  return list.filter((c) => c.engine === 'ollama' || ok.has(c.engine));
}

async function sendReassign(ctx, ticket, agent, motivo, needsConfirm, { review = '' } = {}) {
  const chosen = review || agent;
  if (needsConfirm) {
    const ok = await confirm({
      title: `Reasignar ${ticket.id} a ${chosen}`,
      text: 'Este modelo puede facturar aparte de tu suscripción.',
      detail: 'Si sigues, el ticket pasa a este motor y vuelve a la cola.',
      confirmLabel: 'Reasignar igualmente',
    });
    if (!ok) return false;
  }
  const body = { op: 'ticket.reassign', id: ticket.id };
  if (review) body.review = review;
  else body.agent = agent;
  if (motivo) body.motivo = motivo;
  try {
    const res = await ctx.net.order(body, { late: lateRefusal(ticket.id) });
    toast(res.text || `${ticket.id} reasignado a ${chosen}.`, { kind: 'ok' });
    return true;
  } catch (err) {
    orderError(err, ticket.id);
    return false;
  }
}

/** One-tap confirmation for the quota-margin suggestion shown in «Te esperan» («Reasignar a Y»). */
export async function runSuggestedReassign(ctx, ticket) {
  const why = ticket.waiting_for || {};
  if (!why.agent) return openReassignPicker(ctx, ticket);
  const to = why.to_label || why.agent;
  const isReview = why.target === 'review';
  const fallbackReason = why.from_label ? `espera cuota de ${why.from_label}` : '';
  const detail = isReview
    ? `El revisor pasa a ${why.agent} y el ticket vuelve a la cola sin cambiar su autor.`
    : why.started
      ? `Pasa a ${why.agent} y vuelve a la cola; seguirá sobre su rama con el relevo de lo hecho. Si el revisor era del mismo laboratorio, orq elige uno de otro laboratorio.`
      : `Pasa a ${why.agent} y vuelve a la cola. Si el revisor era del mismo laboratorio, orq elige uno de otro laboratorio.`;
  const ok = await confirm({
    title: isReview ? `Cambiar revisor de ${ticket.id} a ${to}` : `Reasignar ${ticket.id} a ${to}`,
    text: ticket.title || '',
    detail,
    confirmLabel: `Reasignar a ${to}`,
    input: { label: 'Motivo (opcional)', placeholder: fallbackReason || 'Por qué cambias de motor' },
  });
  if (!ok) return false;
  const reason = (ok.value || '').trim() || fallbackReason;
  return sendReassign(ctx, ticket, isReview ? '' : why.agent, reason, false, isReview ? { review: why.agent } : {});
}

/** Sheet to pick any installed engine/model/effort for a ticket, with optional reason. */
export function openReassignPicker(ctx, ticket) {
  return new Promise((resolve) => {
    let settled = false;
    let picking = false;
    const finish = (value) => {
      if (settled) return;
      settled = true;
      resolve(value);
    };
    const content = h('div', { class: 'picker' }, loading('Pidiendo los motores instalados…'));
    const box = sheet({ title: `Reasignar ${ticket.id}`, content, onClose: () => { if (!picking) finish(false); } });

    (async () => {
      let res;
      try {
        res = await ctx.net.order({ op: 'maestro.choices' });
      } catch (err) {
        clear(content).append(failed(err.message));
        return;
      }
      const choices = installedChoices(res.choices);
      clear(content);
      if (!choices.length) {
        content.append(failed('El ordenador no ofrece ningún motor instalado ahora. Mira orq doctor.'));
        return;
      }

      const motivoField = h('input', {
        class: 'field', type: 'text',
        placeholder: 'Motivo (opcional, p. ej. espera cuota)',
        'aria-label': 'Motivo de la reasignación',
        maxLength: 400,
      });
      content.append(h('div', { class: 'picker-s' }, motivoField));

      const current = ticket.author ? String(ticket.author.label || '') : '';
      const reviewerLabs = new Set((ticket.reviewers || []).map((r) => r && r.lab).filter(Boolean));
      const groups = new Map();
      for (const choice of choices) {
        const key = choice.lab_name || choice.lab || 'Otros';
        if (!groups.has(key)) groups.set(key, []);
        groups.get(key).push(choice);
      }

      const pick = async (label, needs) => {
        picking = true;
        const motivo = motivoField.value.trim();
        box.close();
        const ok = await sendReassign(ctx, ticket, label, motivo, needs);
        finish(ok);
      };

      for (const [name, items] of groups) {
        const sameAsReviewer = reviewerLabs.has(items[0].lab);
        const group = h('section', { class: 'picker-s' },
          h('h3', { class: 'picker-g' }, labBadge(items[0].lab, items[0].lab_name), h('span', { text: name })));
        if (sameAsReviewer) {
          group.append(h('p', { class: 'picker-d', text: 'Mismo laboratorio que el revisor actual: orq elegirá un revisor de otro laboratorio.' }));
        }
        for (const choice of items) {
          const base = choice.engine && choice.model ? `${choice.engine}:${choice.model}` : String(choice.label || '').split('@')[0];
          const efforts = Array.isArray(choice.efforts) ? choice.efforts.filter(Boolean) : [];
          const isCurrent = current.split('@')[0] === base;
          const head = h('div', { class: 'picker-n' },
            modelEl(choice.model, null, choice.lab),
            isCurrent ? h('span', { class: 'tag live', text: 'Actual' }) : null,
            engineEl(choice.engine || '?', { bare: true }));
          const notes = [
            choice.name ? h('p', { class: 'picker-d', text: String(choice.name) }) : null,
            choice.confirm ? h('p', { class: 'picker-d warnish', text: 'Puede facturarse aparte de tu suscripción.' }) : null,
          ];
          if (efforts.length) {
            group.append(h('div', { class: 'picker-i' + (isCurrent ? ' on' : '') }, head, notes,
              h('div', { class: 'picker-e', role: 'group', 'aria-label': 'Esfuerzo' }, efforts.map((effort) => {
                const label = base + '@' + effort;
                const same = label === current;
                return h('button', {
                  type: 'button', class: 'chip-btn' + (same ? ' on' : ''), text: effort, disabled: same,
                  'aria-pressed': same ? 'true' : 'false', on: { click: () => pick(label, !!choice.confirm) },
                });
              }))));
          } else {
            group.append(h('button', {
              type: 'button', class: 'picker-i tap' + (isCurrent ? ' on' : ''), disabled: isCurrent,
              on: { click: () => pick(base, !!choice.confirm) },
            }, head, notes));
          }
        }
        content.append(group);
      }
    })();
  });
}
