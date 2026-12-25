// Ticket: on top, where it stands said in one sentence, what was done and who writes and who reviews;
// below, four tabs (the brief, the deliveries, each review with its findings, and what happened and
// what it cost); and fixed at the bottom, the actions the PC says are possible right now.

import { h, icon, clear, fmtMoney, fmtWhen, fmtBytes, fmtTokens, shorten, plainWords } from '../dom.js';
import { S, canOrder, ticketById, agentsOf, keepFull, mergeNow } from '../state.js';
import { ticketTone, labOf, modelTag } from '../labs.js';
import { markdown } from '../md.js';
import { labBadge, engineEl, modelEl, reqEl, reqEngine, whoFlow, authorVerb, agentPill, ticketPill, kindLabel, button, sheet, confirm, toast, emptyState, ageEl, orderError, lateRefusal } from '../ui.js';
import { fileKind } from '../net.js';
import { micButton } from '../voice.js';
import { route } from './esquema.js';
import { reviewPanel } from './revision.js';
import { openReassignPicker, runSuggestedReassign } from './reasignar.js';
import { SAME_LAB_TEXT, sameLab, approvalDoesNotCount, markApart } from '../audit.js';
import { batchText } from './lote.js';

export const fileRoute = (ticket, name) => '#view=archivo/' + encodeURIComponent(ticket) + '/' + encodeURIComponent(name);
export const baseName = (path) => String(path || '').replace(/\\/g, '/').split('/').filter(Boolean).pop() || String(path || '');

const FILE_ICON = { text: 'text', image: 'image', video: 'video', audio: 'audio', pdf: 'file', other: 'file' };

export function fileIcon(file) {
  const kind = fileKind(file.type, file.name);
  if (kind === 'text' && /\.(diff|patch)$/i.test(file.name)) return 'diff';
  return FILE_ICON[kind] || 'file';
}

/** A delivery as a row. `lead` takes the place of the icon of its kind (the logo of who wrote a report). */
export function fileRow(ticketId, file, lead) {
  const name = baseName(file.name);
  const folder = String(file.name || '').replace(/\\/g, '/').split('/').slice(0, -1).join('/');
  return h('a', { class: 'file', href: fileRoute(ticketId, file.name) },
    h('span', { class: 'file-i' + (lead ? ' by' : '') }, lead || icon(fileIcon(file))),
    h('span', { class: 'file-t' },
      h('b', { text: name }),
      h('span', { text: [folder, fmtBytes(file.bytes), file.attachment ? 'adjunto para ti' : ''].filter(Boolean).join(' · ') })),
    icon('chevron'));
}

// -- actions -------------------------------------------------------------

const ACTIONS = {
  integrate: { label: 'Integrar', icon: 'merge' },
  approve: { label: 'Aprobar', icon: 'check' },
  requeue: { label: 'Devolver', icon: 'undo' },
  reassign: { label: 'Reasignar', icon: 'swap' },
  reassign_suggested: { label: 'Reasignar', icon: 'swap' },
  maestro: { label: 'Pasar al Maestro', icon: 'chat' },
  budget: { label: 'Subir presupuesto', icon: 'gauge' },
  cancel: { label: 'Cancelar ticket', icon: 'close' },
};
// How each one reads in the «⋯» menu, where there is room to say what it does.
const MORE = {
  integrate: ['Integrar tal como está', 'Lo llevas a la rama del proyecto en un solo commit, con sus compuertas'],
  approve: ['Aprobar', 'Se cierra si no le queda trabajo sin integrar; si lo tiene, queda esperando para integrarlo'],
  requeue: ['Devolver al autor', 'Vuelve a la cola, con una nota tuya si quieres'],
  reassign: ['Reasignar a otro motor', 'Lo sigue otro motor o modelo; si ya tenía rama, continúa sobre ella'],
  maestro: ['Pasar al Maestro', 'Le dices o le dictas qué hacer y él se encarga: devolverlo, rehacerlo, partirlo'],
  budget: ['Subir presupuesto', 'Le das más margen y vuelve a la cola'],
  cancel: ['Cancelar ticket', 'Se cierra sin integrar nada'],
};

/** The action in front for each reason a ticket waits: stuck tickets go to the Maestro, who has the context. */
const MAIN_OF = { integrate: 'integrate', approve: 'approve', decide: 'maestro', budget: 'budget', reassign_suggested: 'reassign_suggested' };

/** Run one of the PC's actions on a ticket, asking first where it matters. Resolves true when it was done. */
export async function runAction(ctx, ticket, action) {
  const id = ticket.id;
  const send = async (body, fallback) => {
    const res = await ctx.net.order(body, { late: lateRefusal(id) });
    toast(res.text || fallback, { kind: 'ok' });
    return true;
  };
  try {
    if (action === 'approve') {
      return await send({ op: 'ticket.approve', id }, `${id} aprobado.`);
    }
    if (action === 'integrate') {
      const ok = await confirm({
        title: `Integrar ${id}`,
        text: ticket.title,
        detail: 'Lleva lo aprobado a la rama del proyecto en un solo commit, con sus compuertas. No hace push.',
        confirmLabel: 'Integrar',
      });
      if (!ok) return false;
      try {
        return await send({ op: 'ticket.integrate', id }, `Integración de ${id} pedida.`);
      } catch (err) {
        // The branch moved after what was reviewed: the PC says so and nothing is integrated unless accepted.
        if (err.code !== 'rejected' || !/accept-changes|cambi[oó] despu[eé]s/i.test(err.message)) throw err;
        const again = await confirm({
          title: 'La rama cambió después de la revisión',
          text: err.message.replace(/\s*Para integrarlo igualmente:.*$/s, ''),
          detail: 'Puedes integrar también esos cambios, que no pasaron por el revisor, o devolver el ticket para que se revise.',
          confirmLabel: 'Integrar también esos cambios',
          danger: true,
        });
        if (!again) return false;
        return await send({ op: 'ticket.integrate', id, accept_changes: true }, `Integración de ${id} pedida.`);
      }
    }
    if (action === 'requeue') {
      const ok = await confirm({
        title: `Devolver ${id} a la cola`,
        text: ticket.title,
        confirmLabel: 'Devolver',
        input: { label: 'Nota para su autor (opcional)', placeholder: 'Qué falta o qué hay que cambiar' },
      });
      if (!ok) return false;
      const body = { op: 'ticket.requeue', id };
      if (ok.value) body.note = ok.value;
      return await send(body, `${id} vuelve a la cola.`);
    }
    if (action === 'maestro') {
      // Through the Maestro's own conversation: the person sees what was asked and what it answers.
      const ok = await confirm({
        title: `Pasar ${id} al Maestro`,
        text: ticket.title,
        detail: 'El Maestro ve el ticket entero y decide cómo seguir: devolverlo con una nota, rehacerlo en tickets nuevos o lo que pidas.',
        confirmLabel: 'Pasárselo',
        input: { label: 'Qué quieres que haga', placeholder: 'Escribe o dicta qué falló o qué hay que cambiar', required: true },
      });
      if (!ok) return false;
      const state = ticket.label ? `, que está ${String(ticket.label).toLowerCase()}` : '';
      await ctx.net.order({
        op: 'say',
        text: `Te paso el ticket ${id} («${ticket.title}»)${state}. Mira su detalle con \`orq ticket show ${id}\` y encárgate:\n\n${ok.value}`,
      }, { late: lateRefusal(id) });
      toast(`${id} pasado al Maestro.`, { kind: 'ok' });
      location.hash = route('conversacion');
      return true;
    }
    if (action === 'budget') {
      const ok = await confirm({
        title: `Subir el presupuesto de ${id}`,
        text: ticket.title,
        detail: `Lleva gastado ${fmtMoney(ticket.cost || 0)}. Con más margen vuelve a la cola y sigue donde se quedó.`,
        confirmLabel: 'Subir y seguir',
        input: { label: 'Presupuesto nuevo, en dólares', placeholder: String(Math.ceil((ticket.cost || 0) * 1.5) || 10), required: true, single: true, voice: false, max: 12 },
      });
      if (!ok) return false;
      const usd = Number(String(ok.value).replace(',', '.'));
      if (!(usd > 0)) {
        toast('Escribe una cantidad en dólares.', { kind: 'error' });
        return false;
      }
      return await send({ op: 'ticket.budget', id, usd }, `${id} vuelve a la cola con ${usd} $.`);
    }
    if (action === 'reassign') return openReassignPicker(ctx, ticket);
    if (action === 'reassign_suggested') return runSuggestedReassign(ctx, ticket);
    if (action === 'cancel') {
      const ok = await confirm({
        title: `Cancelar ${id}`,
        text: ticket.title,
        detail: 'El ticket se cierra sin integrar nada. Lo que su autor escribió queda en su rama.',
        confirmLabel: 'Cancelar el ticket',
        danger: true,
      });
      if (!ok) return false;
      return await send({ op: 'ticket.cancel', id }, `${id} cancelado.`);
    }
  } catch (err) {
    orderError(err, id);       // integrating may take longer than the app waits (a slow commit hook): not a failure
  }
  return false;
}

/** The «⋯» button: the actions that are not the main one, in a sheet that says what each does. */
function moreButton(ctx, ticket, names, after, able) {
  const open = () => {
    const box = sheet({
      title: `Más acciones para ${ticket.id}`,
      content: h('div', { class: 'menu' }, names.map((name) => h('button', {
        type: 'button', class: 'menu-i' + (name === 'cancel' ? ' danger' : ''),
        on: {
          click: async () => {
            box.close();
            const done = await runAction(ctx, ticket, name);
            if (done && after) after(name);
          },
        },
      }, icon(ACTIONS[name].icon), h('span', { class: 'menu-t' }, h('b', { text: MORE[name][0] }), h('span', { text: MORE[name][1] })), icon('chevron')))),
    });
  };
  return h('button', {
    type: 'button', class: 'btn more', disabled: !able, title: 'Más acciones', 'aria-haspopup': 'dialog',
    'aria-label': 'Más acciones: ' + names.map((name) => MORE[name][0].toLowerCase()).join(', '), on: { click: open },
  }, icon('more'));
}

/**
 * The actions of a ticket (the PC's `actions`) as a row: the one that decides it in front, in green;
 * returning it next to it; and what is secondary or cannot be undone (approving when integrating is in
 * front, cancelling) behind «⋯». With `detail` (a route), a card offers «Ver detalle» in the second place.
 */
export function actionButtons(ctx, ticket, actions, after, { detail = '' } = {}) {
  const able = canOrder();
  // Anything not closed may go to the Maestro, when the session has one: the PC answers `say` either way.
  const why = ticket.waiting_for || {};
  const withSuggested = why.action === 'reassign_suggested' && why.agent && actions.includes('reassign') ? [...actions, 'reassign_suggested'] : actions;
  const all = S.maestro && !ticket.closed && withSuggested.length ? [...withSuggested, 'maestro'] : withSuggested;
  const have = ['integrate', 'approve', 'budget', 'reassign_suggested', 'requeue', 'reassign', 'maestro', 'cancel'].filter((name) => all.includes(name));
  if (!have.length) return null;
  const make = (name, kind, label) => {
    const btn = button(label || ACTIONS[name].label, {
      kind, iconName: ACTIONS[name].icon, disabled: !able,
      onClick: async () => {
        btn.disabled = true;
        const done = await runAction(ctx, ticket, name);
        btn.disabled = !canOrder();
        if (done && after) after(name);
      },
    });
    return btn;
  };
  const row = h('div', { class: 'actions' });
  // why it waits says which action moves it on (src/orq/core/models.py Ticket.waiting_for)
  const wanted = MAIN_OF[why.action];
  const main = wanted && have.includes(wanted) ? wanted : have.find((name) => name !== 'cancel' && name !== 'maestro');
  let rest = have.filter((name) => name !== main);
  if (!main || main === 'requeue') {
    // Nothing to approve: returning it, reassigning, passing it to the Maestro and cancelling it.
    if (main) row.append(make(main, 'primary', 'Devolver al autor'));
    if (rest.includes('reassign')) {
      row.append(make('reassign', ''));
      rest = rest.filter((name) => name !== 'reassign');
    }
    if (rest.length > 2 || (main && rest.length > 1 && row.childNodes.length >= 2)) {
      row.append(moreButton(ctx, ticket, rest, after, able));
    } else {
      for (const name of rest) row.append(make(name, name === 'cancel' ? 'danger-soft' : ''));
    }
    return row;
  }
  const mainLabel = main === 'reassign_suggested' && why.to_label ? `Reasignar a ${why.to_label}` : '';
  row.append(make(main, main === 'maestro' || main === 'budget' || main === 'reassign' || main === 'reassign_suggested' ? 'primary' : 'go', mainLabel));
  if (detail) {
    row.append(h('a', { class: 'btn', href: detail }, h('span', { text: 'Ver detalle' })));
  } else if (main === 'reassign_suggested' && rest.includes('reassign')) {
    row.append(make('reassign', ''));
    rest = rest.filter((name) => name !== 'reassign');
  } else if (rest.includes('requeue')) {
    row.append(make('requeue', ''));
    rest = rest.filter((name) => name !== 'requeue');
  }
  if (rest.length) row.append(moreButton(ctx, ticket, rest, after, able));
  return row;
}

// -- pieces --------------------------------------------------------------

const TONE_ICON = { ok: 'check', warn: 'undo', bad: 'warn', quota: 'gauge', idle: 'wait' };
export const plural = (n, one, many) => (n === 1 ? `1 ${one}` : `${n} ${many}`);
export const findingsOf = (v) => (Array.isArray(v.findings) ? v.findings.length : Number(v.findings) || 0);

/** Who signed a verdict: the reviewer the ticket asked for, or what its label says. */
export function reviewerOf(ticket, v) {
  const req = (ticket.reviewers || []).find((r) => r.label === v.reviewer);
  if (req) return req;
  const model = String(v.reviewer || '').replace(/^[a-z]+:/, '').split('@')[0];
  return { label: v.reviewer || '', model, effort: String(v.reviewer || '').split('@')[1] || null, lab: labOf(v.reviewer), lab_name: '' };
}

/**
 * Where a ticket stands, in one sentence and a second line: `{tone, title, text}`. The tone is one
 * of the palette's meanings (ok, warn, bad, live, idle). `verdicts` may be empty: the summary alone
 * (before `ticket.get` answers) already says most of it.
 */
const STEP_ICON = { ok: 'check', fail: 'warn', skip: 'chevron' };

/**
 * An integration, step by step (src/orq/core/integrate.py): what ran, what runs now and for how long,
 * what is left. Asked for and not started: what it waits for. `compact` keeps what matters on a card:
 * the step running, any that failed, and how many are done.
 */
export function mergeSteps(t, merge, { compact = false } = {}) {
  if (!merge) return null;
  if (merge.phase === 'queued') {
    return h('div', { class: 'mg mg-wait' }, icon('wait'),
      h('span', { text: merge.waiting ? `Espera para integrarse: ${merge.waiting}` : 'Espera su turno para integrarse. No hace falta que hagas nada.' }));
  }
  const steps = Array.isArray(merge.steps) ? merge.steps.filter((s) => s && typeof s === 'object') : [];
  if (!steps.length) return null;
  const jobs = agentsOf(t.id).filter((a) => /^trabajo: /.test(a.role || ''));
  const jobOf = (s) => {
    const name = String(s.key || '').split(':')[1];
    if (!name) return null;
    const mine = jobs.filter((a) => a.role === 'trabajo: ' + name);
    return mine.length ? mine[mine.length - 1] : null;
  };
  const done = steps.filter((s) => s.state === 'ok' || s.state === 'skip').length;
  const shown = compact ? steps.filter((s) => s.state === 'run' || s.state === 'fail') : steps;
  const row = (s) => {
    const job = s.state === 'run' || s.state === 'fail' ? jobOf(s) : null;
    const mark = s.state === 'run' ? h('i', { class: 'spin' }) : s.state === 'todo' ? h('i', { class: 'mg-dot' }) : icon(STEP_ICON[s.state] || 'info');
    const label = h('span', { class: 'mg-l', text: String(s.label || s.key || '') });
    return h('li', { class: 'mg-s st-' + String(s.state || 'todo') },
      h('span', { class: 'mg-m' }, mark),
      job ? h('a', { class: 'mg-l link', href: route('agente', job.id) }, label.textContent, icon('chevron')) : label,
      s.start && s.state !== 'skip' ? h('span', { class: 'mg-t' }, ageEl(s.start, s.state === 'run' ? undefined : s.end)) : null,
      s.detail && (s.state === 'fail' || !compact) ? h('p', { class: 'mg-d', text: String(s.detail) }) : null);
  };
  return h('div', { class: 'mg' + (compact ? ' compact' : '') },
    h('div', { class: 'mg-bar', role: 'img', 'aria-label': `${done} de ${steps.length} pasos` },
      steps.map((s) => h('i', { class: 'st-' + String(s.state || 'todo') }))),
    h('ol', { class: 'mg-list' }, shown.map(row)),
    compact ? h('p', { class: 'mg-sum', text: `${done} de ${steps.length} pasos hechos` }) : null);
}

const WAITING_STATES = new Set(['AWAITING_HUMAN', 'ESCALATED', 'FAILED', 'PAUSED_QUOTA']);
const WAIT_TONE = { ready: 'ok', review: 'ok', queued: 'live', integrating: 'live', budget: 'warn', quota_reassign: 'quota', unverified: 'warn' };

/** What holds a ticket and since when, `{text, since}` (bridge.wait_view: a seat, the graphics card, quota, the
 *  disk, a lock, its batch, another ticket); null when nothing does. */
export function waitOf(t) {
  if (!t) return null;
  if (t.wait && t.wait.text) return { kind: t.wait.kind, text: String(t.wait.text), since: Number(t.wait.since) || 0 };
  const why = t.waiting_for;        // a computer whose orq sends the reason only there
  return why && why.since && why.label ? { kind: why.reason || why.kind, text: String(why.label), since: Number(why.since) || 0 } : null;
}

export const sinceText = (since) => (since ? `desde ${fmtWhen(since)}` : '');
/** The same in one line, for a card: what holds it · since when. '' when nothing does. */
export function waitLine(t) {
  const holds = waitOf(t);
  return holds ? [holds.text, sinceText(holds.since)].filter(Boolean).join(' · ') : '';
}
const sentence = (text) => String(text).replace(/\.?$/, '.');

export function standing(t, verdicts = []) {
  // an approval of the author's own lab is not one: that goes first, over any «Listo para integrar» (audit.js)
  if ((t.state === 'AWAITING_HUMAN' || t.state === 'ESCALATED') && !t.merge_requested && approvalDoesNotCount(t, verdicts)) {
    return { tone: 'warn', title: SAME_LAB_TEXT + '.', text: sameLabText(t, verdicts), kind: 'same_lab' };
  }
  const said = baseStanding(t, verdicts);
  const why = t.waiting_for;
  const holds = waitOf(t);
  const since = holds && holds.since ? `Desde ${fmtWhen(holds.since)}.` : '';
  if (why && why.label && WAITING_STATES.has(t.state)) {
    // the PC names why it waits («Te espera» alone meant too many things): that is the title
    // the line under a held one would only say the reason again; its place in a batch is more than that
    const text = [waitText(t, why, holds && !t.batch ? '' : said.text), since].filter(Boolean).join(' ');
    return { tone: WAIT_TONE[why.kind] || 'bad', title: sentence(why.label), text, kind: why.kind };
  }
  if (!holds) return said;
  // held, queued or at work: what holds it, never «En cola» or «En marcha» alone
  const title = t.state === 'MERGING' ? `Integrando: ${holds.text.replace(/^./, (c) => c.toLowerCase())}` : holds.text;
  return { tone: holds.kind === 'quota' ? 'quota' : 'idle', title: sentence(title), text: since, kind: holds.kind };
}

/** The line under that title: what adds to it, never the title again. */
function waitText(t, why, fallback) {
  const note = String(t.note || '');
  if (why.kind === 'budget') return `Lleva gastado ${fmtMoney(t.cost || 0)}. Súbelo para que siga donde se quedó, o cancélalo.`;
  if (why.kind === 'no_agreement') {
    const counts = note.match(/(\d+(?: → \d+)+)/);
    return counts ? `Los hallazgos que bloquean no bajan entre rondas (${counts[1]}). El Maestro puede acotarlo, partirlo o integrarlo como está.` : fallback;
  }
  if (why.kind === 'unverified') {
    return 'Hay hallazgos graves sin una cita que orq pudiera comprobar: no volvieron al autor y tampoco cuenta como aprobado. Míralos en Revisión antes de decidir.';
  }
  if (why.kind === 'permission') return note.replace(/^el autor pide permiso:\s*/i, 'Pide: ');
  if (why.kind === 'quota_reassign') {
    if (why.target === 'review') {
      return `El revisor espera cuota: puedes cambiarlo a ${why.to_label || 'otro motor'} sin tocar el autor.`;
    }
    return why.started
      ? `Lleva días esperando cuota: puedes reasignarlo a ${why.to_label || 'otro motor'} y seguirá sobre su rama con el relevo de lo hecho.`
      : `Todavía no empezó: puedes reasignarlo a ${why.to_label || 'otro motor'} para no esperar.`;
  }
  return fallback;
}

/** The line under a same-lab approval: who reviewed whom, and that the decision is the person's without it. */
function sameLabText(t, verdicts) {
  const name = (req) => (req ? modelTag(req.model, req.effort).name : '');
  const last = verdicts.length ? verdicts[verdicts.length - 1] : null;
  const who = last ? name(reviewerOf(t, last)) : (t.reviewers || []).map(name).filter(Boolean).join(' y ');
  const author = name(t.author);
  const lab = (t.author && t.author.lab_name) || '';
  return `${who || 'El revisor'} y ${author || 'el autor'} son del mismo laboratorio${lab ? ` (${lab})` : ''}: su visto bueno no `
    + 'es una revisión independiente. Mira tú el trabajo, o pide otra revisión, antes de decidir si entra.';
}

function baseStanding(t, verdicts = []) {
  const last = verdicts.length ? verdicts[verdicts.length - 1] : null;
  const name = (req) => (req ? modelTag(req.model, req.effort).name : '');
  const author = name(t.author) || 'el autor';
  const reviewers = (t.reviewers || []).map(name).filter(Boolean).join(' y ') || 'el revisor';
  const round = t.round ? `Ronda ${t.round}.` : '';
  const note = t.note || '';
  if (t.state === 'AWAITING_HUMAN' && t.merge_requested) {
    const why = t.merge && t.merge.waiting;
    // one of a batch of «Integrar todos» says its place and what it waits for (views/lote.js)
    if (t.batch) return { tone: 'live', title: 'Por integrar: espera su turno en el lote.', text: batchText(t) + '. Si uno de antes no se integra, este no se intenta.' };
    return { tone: 'live', title: 'Por integrar: espera su turno.', text: why ? `Espera: ${why}.` : 'No hace falta que hagas nada: orq te avisa al terminar.' };
  }
  switch (t.state) {
    case 'DONE':
      return t.merged ? { tone: 'ok', title: 'Integrado.', text: `Entró en la rama del proyecto como ${String(t.merged).slice(0, 10)}.` }
        : { tone: 'ok', title: 'Hecho.', text: note };
    case 'AWAITING_HUMAN': {
      if (!last) return { tone: 'ok', title: 'Listo. Falta tu decisión.', text: note };
      const who = name(reviewerOf(t, last)) || 'El revisor';
      const n = findingsOf(last);
      if (last.verdict === 'APPROVE' && sameLab(t)) return { tone: 'warn', title: SAME_LAB_TEXT + '.', text: sameLabText(t, verdicts) };
      if (last.verdict === 'APPROVE') {
        const left = last.mode === 'asset' ? '' : n ? ` Dejó ${plural(n, 'hallazgo', 'hallazgos')}: ${n === 1 ? 'míralo' : 'míralos'} en Revisión.` : ' Sin hallazgos.';
        return { tone: 'ok', title: 'Aprobado. Falta que decidas si entra.', text: `${who} revisó lo que ${t.kind === 'asset' ? 'generó' : 'escribió'} ${author}.${left}` };
      }
      if (last.verdict === 'REQUEST_CHANGES') return { tone: 'warn', title: 'El revisor pide cambios. Decide tú qué pasa.', text: `${who} dejó ${plural(n, 'hallazgo', 'hallazgos')}.` };
      return { tone: 'bad', title: 'El revisor lo escaló. Decide tú qué pasa.', text: note };
    }
    case 'ESCALATED': return { tone: 'bad', title: 'Atascado: necesita que decidas.', text: note };
    case 'FAILED': return { tone: 'bad', title: 'Falló.', text: note };
    case 'INTERRUPTED': return { tone: 'bad', title: 'Se interrumpió.', text: note };
    case 'CANCELLED': return { tone: 'idle', title: 'Cancelado.', text: note };
    case 'REWORK': return { tone: 'warn', title: 'El revisor pidió cambios.', text: `${author} los corrige. ${round}`.trim() };
    case 'PAUSED_QUOTA': return { tone: 'quota', title: 'En pausa por la cuota.', text: note || 'Sigue cuando la ventana se restablezca.' };
    case 'AUTHORING': return { tone: 'live', title: `En marcha: ${author} ${authorVerb(t)}.`, text: round };
    case 'GATE': return { tone: 'live', title: 'En marcha: pasan las compuertas.', text: note };
    case 'REVIEW': return { tone: 'live', title: `En marcha: lo revisa ${reviewers}.`, text: round };
    case 'MERGING': {
      const now = mergeNow(t);
      return { tone: 'live', title: 'Integrando' + (now ? `: ${String(now.label || '').replace(/^./, (c) => c.toLowerCase())}.` : '.'), text: now ? '' : note };
    }
    case 'PREPARING': return { tone: 'live', title: 'En marcha: se prepara.', text: note };
    case 'QUEUED': return { tone: 'idle', title: 'En cola.', text: note };
    case 'DRAFT': return { tone: 'idle', title: 'Borrador.', text: note };
    case 'WAITING_LOCK': return { tone: 'idle', title: 'Espera un cerrojo.', text: note };
    default: return { tone: ticketTone(t), title: String(t.label || t.state || 'Sin estado'), text: note };
  }
}

/** The strip that says it: the verdict in its colour, in one sentence. */
function standingBanner(st) {
  return h('div', { class: 'vb tone-' + st.tone },
    h('span', { class: 'vb-i' }, st.tone === 'live' ? h('i', { class: 'spin' }) : icon(st.kind === 'same_lab' ? 'warn' : TONE_ICON[st.tone] || 'info')),
    h('div', { class: 'vb-t' }, h('strong', { text: st.title }), st.text ? h('span', { text: st.text }) : null));
}

function runRow(run) {
  const mark = run.ok === true ? ['hecho', 'ok'] : run.ok === false ? ['falló', 'bad'] : run.ended ? ['cortado', 'warn'] : ['en marcha', 'live'];
  const seconds = run.started && run.ended ? run.ended - run.started : 0;
  const lab = run.lab || labOf(run.model);
  return h('div', { class: 'run' },
    h('span', { class: 'run-r', text: run.role || '' }),
    h('span', { class: 'req' }, labBadge(lab, run.lab_name), modelEl(run.model, run.effort, lab)),
    h('span', { class: 'tag ' + mark[1], text: mark[0] }),
    h('span', { class: 'run-f', text: [run.turns ? run.turns + ' turnos' : '', seconds ? Math.max(1, Math.round(seconds / 60)) + ' min' : '',
      run.tokens_in ? `${fmtTokens(run.tokens_in)}/${fmtTokens(run.tokens_out)}` : '', run.cost ? fmtMoney(run.cost) : ''].filter(Boolean).join(' · ') }));
}

/** What orq ranking did with this ticket (method v3): explored, its shadow reviewer, its difficulty. */
function evaluationCard(ev) {
  if (!ev || typeof ev !== 'object') return null;
  const lines = [];
  const x = ev.explored;
  if (x && x.to) {
    lines.push(['explorado', `Lo hace ${x.to} en lugar de ${x.from}: orq prueba así modelos más baratos.`]);
    if (x.rescued) lines.push(['rescatado', `No salió (${x.rescued.why}); vuelve a ${x.from}.`]);
  } else if (x && x.skipped) {
    lines.push(['sin explorar', `Le tocaba ${x.would}; el Maestro lo sacó.`]);
  }
  const sh = ev.shadow;
  if (sh) {
    const said = (sh.verdicts || []).map((v) => `ronda ${(v.round || 0) + 1}: ${v.verdict === 'APPROVE' ? 'aprueba' : v.verdict === 'REQUEST_CHANGES' ? 'pide cambios' : v.verdict}`);
    lines.push(['sombra', `${sh.reviewer} revisa también, a ciegas, sin bloquear.` + (said.length ? ' ' + said.join(' · ') : '')]);
  }
  if (ev.difficulty || ev.prior) {
    lines.push(['dificultad', [ev.difficulty ? `declarada ${ev.difficulty}` : '', ev.prior ? `previa ${ev.prior}` : ''].filter(Boolean).join(' · ')]);
  }
  if (ev.exam) lines.push(['examen', 'Un examen para un revisor: se corrige solo.']);
  if (!lines.length) return null;
  return h('div', { class: 'card people' }, lines.map(([k, v]) => h('div', { class: 'person' },
    h('span', { class: 'person-r', text: k }), h('span', { class: 'ev-t', text: v }))));
}

/** A block of a tab: its title (with something beside it, if given) and what goes under it. */
function block(title, aside, ...kids) {
  return h('section', { class: 'blk' },
    h('div', { class: 'blk-h' }, h('h2', { class: 'blk-t', text: title }), aside ? h('span', { class: 'blk-a' }, aside) : null),
    kids);
}

const MEDIA = new Set(['image', 'video', 'audio', 'pdf']);
const isMedia = (file) => MEDIA.has(fileKind(file.type, file.name));
const isReport = (file) => /\.(md|markdown)$/i.test(file.name || '');

/** A delivery to look at (a capture, a video), as a tile: what it is, and its name under it. */
function fileTile(ticketId, file) {
  return h('a', { class: 'tile', href: fileRoute(ticketId, file.name) },
    h('span', { class: 'tile-i' }, icon(fileIcon(file))), h('span', { class: 'tile-n', text: baseName(file.name) }));
}

// -- the screen ----------------------------------------------------------

const TABS = [['resumen', 'Resumen'], ['entregas', 'Entregas'], ['revision', 'Revisión'], ['actividad', 'Actividad']];

export function mount(root, ctx, params) {
  const id = params[0] || '';
  const box = h('div', { class: 'ticket' });
  root.append(box);
  let loading = false;
  let failed = '';
  let asked = 0;
  let alive = true;
  let tab = 'resumen';        // survives a rebuild: the person stays where they were

  async function load() {
    if (loading || !canOrder()) return;
    loading = true;
    failed = '';
    try {
      const res = await ctx.net.order({ op: 'ticket.get', id });
      if (res.ticket) keepFull(res.ticket);
      else failed = 'El ordenador no devolvió el ticket.';
    } catch (err) {
      failed = err.message;
    }
    loading = false;
    asked = (ticketById(id) || {}).updated || 0;
    if (alive) render();
  }

  // What the screen is drawn from: it is only rebuilt when that changes (a rebuild closes whatever
  // the person had unfolded).
  const signature = () => JSON.stringify([ticketById(id), agentsOf(id).map((a) => [a.id, a.state, a.activity, a.live]), canOrder(), S.full.has(id)]);
  let drawn = '';

  function render() {
    drawn = signature();
    draw();
  }

  /** The tabs and their panels. Arrows, Home and End move between tabs, as a tablist is expected to. */
  function tabbed(counts, panels) {
    const list = h('div', { class: 'tabs', role: 'tablist', 'aria-label': 'Partes del ticket' });
    const buttons = new Map();
    const select = (name, focus) => {
      tab = name;
      for (const [key, btn] of buttons) {
        const on = key === name;
        btn.classList.toggle('on', on);
        btn.setAttribute('aria-selected', on ? 'true' : 'false');
        btn.tabIndex = on ? 0 : -1;
        panels[key].hidden = !on;
      }
      if (focus) buttons.get(name).focus();
    };
    for (const [name, label] of TABS) {
      const btn = h('button', { type: 'button', role: 'tab', class: 'tabs-b', id: 'tk-tab-' + name, 'aria-controls': 'tk-panel-' + name, on: { click: () => select(name) } },
        h('span', { text: label }), counts[name] != null ? h('span', { class: 'tabs-n', text: String(counts[name]) }) : null);
      buttons.set(name, btn);
      list.append(btn);
      const panel = panels[name];
      panel.id = 'tk-panel-' + name;
      panel.className = 'tabp';
      panel.setAttribute('role', 'tabpanel');
      panel.setAttribute('aria-labelledby', 'tk-tab-' + name);
    }
    list.addEventListener('keydown', (e) => {
      const names = TABS.map(([name]) => name);
      const at = names.indexOf(tab);
      const to = e.key === 'ArrowRight' ? (at + 1) % names.length : e.key === 'ArrowLeft' ? (at + names.length - 1) % names.length
        : e.key === 'Home' ? 0 : e.key === 'End' ? names.length - 1 : -1;
      if (to < 0) return;
      e.preventDefault();
      select(names[to], true);
    });
    select(TABS.some(([name]) => name === tab) ? tab : 'resumen');
    return { list, select };
  }

  function agentRows(agents) {
    return h('div', { class: 'card rows' }, agents.map((a) => h('a', { class: 'row-agent', href: route('agente', a.id) },
      h('span', { class: 'ag-num', text: a.number || '·' }),
      h('span', { class: 'row-agent-t' }, h('b', { text: a.role || 'agente' }), h('span', { text: shorten(a.activity || '', 80) })),
      agentPill(a.state), a.live ? ageEl(a.started) : null, icon('chevron'))));
  }

  /** «Dar por resuelto»: a finding set aside with its reason, on record (orq ticket resolve). */
  async function resolve(f) {
    const ok = await confirm({
      title: `Dar por resuelto el hallazgo ${f.n}`,
      text: f.problem || '',
      detail: 'No hace falta arreglarlo: queda en el historial con tu motivo y deja de frenar la integración.',
      confirmLabel: 'Dar por resuelto',
      input: { label: 'Por qué no hace falta', placeholder: 'Algo que otro pueda comprobar', required: true },
    });
    if (!ok || !ok.value) return;
    try {
      const res = await ctx.net.order({ op: 'ticket.resolve', id, n: f.n, why: ok.value });
      toast(res.text || `Hallazgo ${f.n} resuelto.`, { kind: 'ok' });
      load();
    } catch (err) {
      toast(err.message, { kind: 'error' });
    }
  }

  function noteForm() {
    const field = h('input', { class: 'field', type: 'text', placeholder: 'Añadir una nota al ticket', 'aria-label': 'Nota para el ticket', maxLength: 2000, enterKeyHint: 'send' });
    const add = button('Añadir', { iconName: 'note', disabled: true });
    field.addEventListener('input', () => { add.disabled = !field.value.trim() || !canOrder(); });
    const send = async (e) => {
      e.preventDefault();
      const text = field.value.trim();
      if (!text) return;
      add.disabled = true;
      try {
        const res = await ctx.net.order({ op: 'ticket.note', id, text });
        toast(res.text || 'Nota añadida.', { kind: 'ok' });
        field.value = '';
        load();
      } catch (err) {
        toast(err.message, { kind: 'error' });
        add.disabled = false;
      }
    };
    add.type = 'submit';
    return h('form', { class: 'note-form', on: { submit: send } }, field, micButton(field), add);
  }

  function draw() {
    const summary = ticketById(id);
    const full = S.full.get(id) || null;
    // The summary is live; the rest is what `ticket.get` last answered.
    const t = full || summary ? { ...(full || {}), ...(summary || {}) } : null;
    clear(box);
    ctx.setTitle(id, t ? kindLabel(t.kind) : '');
    if (!t) {
      box.append(loading ? h('div', { class: 'loading' }, h('i', { class: 'spin' }), h('span', { text: 'Pidiendo el ticket…' }))
        : emptyState('warn', `${id} no está a la vista`, failed || (canOrder()
          ? 'No está entre los tickets abiertos ni entre los últimos cerrados.'
          : 'El ordenador no está conectado y este ticket no estaba en la última foto.')));
      return;
    }
    // In the summary `files` is a count; the list only comes with the whole ticket.
    const files = full && Array.isArray(full.files) ? full.files : [];
    const verdicts = full && Array.isArray(full.verdicts) ? full.verdicts.filter((v) => v && typeof v === 'object') : [];
    const runs = full && Array.isArray(full.runs) ? full.runs : [];
    const history = full && Array.isArray(full.history) ? full.history : [];
    const agents = agentsOf(id).filter((a) => !a.parent);
    const st = standing(t, verdicts);
    const meta = [kindLabel(t.kind)];
    if (t.round) meta.push('ronda ' + t.round);
    if (t.updated) meta.push('movido ' + fmtWhen(t.updated));
    // What was done, in a few lines: the whole of it is in the first tab when it is longer.
    const whole = full && full.summary ? plainWords(full.summary) : '';
    const done = shorten(full && full.summary ? plainWords(String(full.summary).split(/\n\s*\n/)[0]) : '', 320);

    box.append(h('header', { class: 'tkx' },
      h('div', { class: 'tkx-top' }, h('span', { class: 'tk-id', text: t.id }), h('span', { class: 'tkx-meta', text: meta.join(' · ') }), ticketPill(t)),
      h('h1', { class: 'tkx-title', text: t.title || '' }),
      standingBanner(st),
      markApart(t, verdicts) ? h('p', { class: 'v-samelab' }, icon('warn'), h('span', { text: SAME_LAB_TEXT + '.' })) : null,
      // the last note of its history: once the whole ticket is here, it is read in Actividad
      !full && t.note && t.note !== st.text ? h('p', { class: 'tkx-note', text: t.note }) : null,
      t.merged && t.state !== 'DONE' ? h('p', { class: 'tkh-merge good' }, icon('merge'), `Integrado como ${String(t.merged).slice(0, 10)}`) : null,
      done ? h('p', { class: 'tkx-sum', text: done }) : null,
      whoFlow(t)));
    // the integration, live: the summary carries it while it is asked for or running; the whole ticket, how the last one ended
    const merge = t.merge || (full && full.merge) || null;
    if (merge && (merge.phase !== 'ended' || t.state === 'AWAITING_HUMAN')) {
      box.append(block(merge.phase === 'ended' ? 'La última integración' : 'Integración', null, mergeSteps(t, merge)));
    }

    if (!full) {
      if (agents.length) box.append(block('Agentes', null, agentRows(agents)));
      box.append(h('div', { class: 'card note-card' },
        loading ? h('div', { class: 'loading' }, h('i', { class: 'spin' }), h('span', { text: 'Pidiendo el detalle al ordenador…' }))
          : h('p', { text: failed || 'El historial, los veredictos y las entregas se piden al ordenador, que ahora no está conectado.' }),
        !loading && canOrder() ? button('Reintentar', { iconName: 'refresh', onClick: load }) : null));
      return;
    }

    const panels = { resumen: h('div'), entregas: h('div'), revision: h('div'), actividad: h('div') };
    const tabs = tabbed({ entregas: files.length, revision: verdicts.length }, panels);
    box.append(tabs.list, panels.resumen, panels.entregas, panels.revision, panels.actividad);

    // Resumen: what was asked, what was done, what to look at before deciding
    const media = files.filter(isMedia);
    const working = agents.filter((a) => a.live);
    if (working.length) panels.resumen.append(block('Trabajando ahora', null, agentRows(working)));
    if (full.brief) panels.resumen.append(block('Lo que se pidió', null, h('div', { class: 'blk-md' }, markdown(full.brief, { compact: true }))));
    if ((full.criteria || []).length) {
      panels.resumen.append(block('Criterios de aceptación', String(full.criteria.length),
        h('ul', { class: 'criteria' }, full.criteria.map((c) => h('li', { text: String(c) })))));
    }
    if (whole && whole !== done) panels.resumen.append(block('Lo que se hizo', null, h('div', { class: 'card pad' }, markdown(full.summary, { compact: true }))));
    if (files.length) {
      const shown = media.slice(0, 2);
      const more = files.length - shown.length;
      panels.resumen.append(block(t.needs_human ? 'Para mirar antes de decidir' : 'Para mirar', null,
        h('div', { class: 'tiles three' }, shown.map((f) => fileTile(id, f)),
          more ? h('button', { type: 'button', class: 'tile', on: { click: () => tabs.select('entregas', true) } },
            h('span', { class: 'tile-i more', text: shown.length ? `${more} más` : plural(more, 'entrega', 'entregas') }),
            h('span', { class: 'tile-n', text: 'Informes, cambio y lo demás' })) : null)));
    }
    const worked = runs.reduce((sum, r) => sum + (r.started && r.ended ? r.ended - r.started : 0), 0);
    const kpis = [
      verdicts.length ? [String(verdicts.length), verdicts.length === 1 ? 'revisión' : 'revisiones'] : null,
      worked ? [Math.max(1, Math.round(worked / 60)) + ' min', 'de trabajo'] : null,
      t.cost ? [fmtMoney(t.cost), 'equiv. API'] : null,
    ].filter(Boolean);
    if (kpis.length) panels.resumen.append(h('div', { class: 'kpis' }, kpis.map(([value, label]) => h('div', { class: 'kpi' }, h('b', { text: value }), h('span', { text: label })))));
    // what it may spend and where that comes from («4 $ × 3 por L»): src/orq/core/presupuesto.py
    const budget = full.budget && typeof full.budget === 'object' ? full.budget : null;
    if (budget && budget.source) panels.resumen.append(h('p', { class: 'quiet tk-budget', text: `Presupuesto: ${budget.source}.` }));
    const people = h('div', { class: 'card people' });
    const person = (role, req) => h('div', { class: 'person' }, h('span', { class: 'person-r', text: role }), reqEl(req), engineEl(reqEngine(req)),
      h('code', { class: 'person-l', text: req.label || '' }));
    if (t.author) people.append(person(t.kind === 'asset' ? 'genera' : 'autor', t.author));
    for (const r of t.reviewers || []) people.append(person('revisor', r));
    if (people.childNodes.length) panels.resumen.append(block('Quién', null, people));
    const evalCard = evaluationCard(full.evaluation);
    if (evalCard) panels.resumen.append(block('Evaluación de modelos', null, evalCard));
    const chips = [...(full.gates || []).map((g) => ['compuerta', g]), ...(full.locks || []).map((l) => ['cerrojo', l])];
    if (chips.length) panels.resumen.append(block('Compuertas y cerrojos', null, h('div', { class: 'chips' }, chips.map(([what, name]) => h('span', { class: 'chip' }, h('i', { text: what }), String(name))))));
    if (!t.closed) panels.resumen.append(noteForm());
    if (!panels.resumen.childNodes.length) panels.resumen.append(h('p', { class: 'quiet', text: 'Este ticket no trae encargo ni resumen.' }));

    // Entregas: what to look at first, then the reports, then the change and the rest
    const reports = files.filter((f) => !isMedia(f) && isReport(f));
    const others = files.filter((f) => !isMedia(f) && !isReport(f));
    const signer = (file) => {
      const name = baseName(file.name);
      const req = /-autor-/.test(name) ? t.author : /-revisor-/.test(name) ? (t.reviewers || [])[0] : null;
      return req ? labBadge(req.lab, req.lab_name) : null;
    };
    if (media.length) panels.entregas.append(block('Para mirar', String(media.length), h('div', { class: 'tiles' }, media.map((f) => fileTile(id, f)))));
    if (reports.length) panels.entregas.append(block('Informes', String(reports.length), h('div', { class: 'card rows' }, reports.map((f) => fileRow(id, f, signer(f))))));
    if (others.length) panels.entregas.append(block('El cambio y lo demás', String(others.length), h('div', { class: 'card rows' }, others.map((f) => fileRow(id, f)))));
    if (!files.length) panels.entregas.append(h('p', { class: 'quiet', text: 'Todavía no hay entregas de este ticket.' }));

    // Revisión: round by round, with the findings folded and the rounds compared (views/revision.js)
    if (verdicts.length) {
      const listed = new Map(files.map((f) => [baseName(f.name), f.name]));
      panels.revision.append(reviewPanel(full, {
        onResolve: t.closed || !canOrder() ? null : resolve,
        notIndependent: sameLab(t) || sameLab(full),
        reviewerOf: (v) => reviewerOf(t, v),
        fileHref: (name) => (listed.has(baseName(name)) ? fileRoute(id, listed.get(baseName(name))) : ''),
      }));
    } else {
      panels.revision.append(h('p', { class: 'quiet', text: (t.reviewers || []).length ? 'Todavía no hay ningún veredicto.' : 'Este ticket no pide revisión.' }));
    }

    // Actividad: who worked on it, what happened and what each pass cost
    if (agents.length) panels.actividad.append(block('Agentes', String(agents.length), agentRows(agents)));
    if (history.length || runs.length) {
      const spent = runs.reduce((sum, r) => sum + (Number(r.cost) || 0), 0);
      panels.actividad.append(block('Línea de tiempo', spent ? fmtMoney(spent) + ' en total' : '', timeline(history, runs)));
    }
    const proved = Array.isArray(full.evidence) ? full.evidence : [];
    if (proved.length || (full.evidence_skipped || []).length) {
      panels.actividad.append(block('Lo que probaron las compuertas', null, gatesProved(proved, full.evidence_skipped || [])));
    }
    if (runs.length || t.cost) {
      panels.actividad.append(block('Lo que costó cada pasada', t.cost ? fmtMoney(t.cost) + ' (equiv. API)' : '',
        runs.length ? h('div', { class: 'card runs' }, runs.map(runRow)) : null));
    }
    if (!panels.actividad.childNodes.length) panels.actividad.append(h('p', { class: 'quiet', text: 'Todavía no ha pasado nada con este ticket.' }));

    // The decision, fixed at the bottom
    const row = Array.isArray(full.actions) && full.actions.length ? actionButtons(ctx, t, full.actions, () => load()) : null;
    if (row) {
      box.append(h('footer', { class: 'tkx-bar' },
        canOrder() ? null : h('p', { class: 'act-off', text: 'El ordenador no está conectado: ahora no se puede decidir.' }),
        row));
    }
  }

  render();
  load();

  return {
    update(keys) {
      if (keys.has('full')) return;      // `load` renders when its answer arrives
      const summary = ticketById(id);
      if ((keys.has('tickets') || keys.has('snapshot')) && summary && summary.updated !== asked && canOrder()) load();
      if (keys.has('tickets') || keys.has('fleet') || keys.has('snapshot') || keys.has('link') || keys.has('sessions')) {
        // Do not rebuild under someone who is typing a note.
        const typing = box.contains(document.activeElement) && document.activeElement.tagName === 'INPUT';
        if (!typing && signature() !== drawn) render();
        if (!S.full.get(id) && canOrder()) load();
      }
    },
    unmount() {
      alive = false;
    },
  };
}

// -- the timeline of a ticket ------------------------------------------------------------------------------

const ROLE_VERB = { autor: 'escribe', revisor: 'revisa', auditor: 'revisa', investigador: 'investiga', integrador: 'cierra la integración', validador: 'escribe las pruebas' };

/**
 * What happened to a ticket, newest first, in one thread: its states (with who moved it and why) and each
 * pass of an agent (who, which model, how long, what it cost). Between two moments, how long it waited.
 */
export function timeline(history, runs) {
  const items = [];
  for (const item of history) items.push({ ts: Number(item.ts) || 0, kind: 'state', item });
  for (const run of runs) if (run.started) items.push({ ts: Number(run.started) || 0, kind: 'run', item: run });
  items.sort((a, b) => b.ts - a.ts);
  const list = h('ol', { class: 'timeline tlx' });
  items.forEach((e, k) => {
    const next = items[k + 1];
    if (e.kind === 'run') {
      const r = e.item;
      const seconds = r.started && r.ended ? r.ended - r.started : 0;
      const lab = r.lab || labOf(r.model);
      const verb = ROLE_VERB[r.role] || 'trabaja';
      const state = r.ok === true ? '' : r.ok === false ? ' · falló' : r.ended ? ' · cortado' : ' · en marcha';
      list.append(h('li', { class: 'tl tl-run tone-' + (r.ok === false ? 'bad' : r.ended ? 'idle' : 'live') },
        h('i', { class: 'tl-dot' }),
        h('div', { class: 'tl-b' },
          h('div', { class: 'tl-top' }, labBadge(lab, r.lab_name), h('b', { text: `${r.role || 'agente'} ${verb}` }), h('time', { text: fmtWhen(r.started) })),
          h('p', { class: 'tl-note' }, modelEl(r.model, r.effort, lab),
            h('span', { text: [seconds ? ' · ' + Math.max(1, Math.round(seconds / 60)) + ' min' : '', r.turns ? ` · ${r.turns} turnos` : '',
              r.cost ? ' · ' + fmtMoney(r.cost) : ''].join('') + state })))));
    } else {
      const item = e.item;
      list.append(h('li', { class: 'tl tone-' + ticketTone({ state: item.state }) + (k === 0 ? ' now' : '') },
        h('i', { class: 'tl-dot' }),
        h('div', { class: 'tl-b' },
          h('div', { class: 'tl-top' }, h('b', { text: item.label || item.state || '' }), h('time', { text: fmtWhen(item.ts) }),
            item.by && item.by !== 'orq' ? h('span', { class: 'tl-by', text: 'por ' + item.by }) : null),
          item.note ? h('p', { class: 'tl-note', text: String(item.note) }) : null)));
    }
    const gap = next && e.ts - next.ts;
    if (gap && gap >= 600 && e.kind === 'state' && next.kind === 'state') {
      list.append(h('li', { class: 'tl-gap' }, h('span', { text: `${fmtSpan(gap)} sin moverse` })));
    }
  });
  return list;
}

function fmtSpan(seconds) {
  const m = Math.round(seconds / 60);
  return m < 60 ? `${m} min` : `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, '0')}`;
}

/** What the last pass of the gates proved: the same the reviewer read, gate by gate. */
function gatesProved(items, skipped) {
  const totals = (t) => Object.entries(t || {}).map(([k, v]) => `${v} ${({ passed: 'pasan', failed: 'fallan', skipped: 'omitidas', total: 'en total' })[k] || k}`).join(' · ');
  return h('div', { class: 'card rows gates-proved' },
    items.map((g) => h('div', { class: 'gp ' + (g.ok ? 'good' : 'bad') },
      h('span', { class: 'gp-m' }, icon(g.ok ? 'check' : 'warn')),
      h('span', { class: 'gp-t' }, h('b', { text: g.gate }),
        h('span', { text: [g.ok ? 'pasó' : 'falló', g.seconds ? Math.round(g.seconds) + ' s' : '', totals(g.totals),
          ...(g.xml || []).map((x) => totals(Object.fromEntries(Object.entries(x).filter(([k]) => k !== 'file'))))].filter(Boolean).join(' · ') }),
        (g.failed || []).length ? h('span', { class: 'gp-f', text: 'Fallan: ' + g.failed.join('; ') }) : null))),
    skipped.length ? h('p', { class: 'quiet gp-skip', text: 'No aplicaban a este cambio: ' + skipped.join(', ') + '.' }) : null);
}
