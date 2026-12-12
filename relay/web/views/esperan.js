// Te esperan: what needs the person, in order of urgency. On top, four boxes with their counts that
// lead to each section; below, the permissions an agent is stopped on, the questions the Maestro left
// (each answered with one tap), the tickets ready for a decision, and the ones that failed or are
// stuck. Notifications land here.
//
// Pinned above all that, the list «Te toca» (what the Maestro left for the person to do, views/tetoca.js); then
// the autopilot's switch with full power beside it (views/pleno.js) and how the last «Integrar todos» ended
// (views/lote.js), whose button heads «Listos para integrar». A computer whose orq sends none of these: no card.

import { h, icon, clear, shorten, fmtAgo, reducedMotion } from '../dom.js';
import { S, canOrder, keepFull, ticketById, waitingBySection, integrating } from '../state.js';
import { labOf, modelTag, engineOf, parsePermission } from '../labs.js';
import { labBadge, engineEl, whoLine, kindLabel, toast, emptyState, confirm, ageEl, waitBoxes } from '../ui.js';
import { actionButtons, standing, reviewerOf, findingsOf, plural, mergeSteps, fileRoute } from './ticket.js';
import { fileKind } from '../net.js';
import { vLabel } from '../artefactos.js';
import { route } from './esquema.js';
import { SAME_LAB_TEXT, approvalDoesNotCount, markApart } from '../audit.js';
import { plenoCard, refreshCountdowns } from './pleno.js';
import { todoCard } from './tetoca.js';
import { integrateAllRow, batchEndCard, batchLine } from './lote.js';

// The sections, in the order they are shown: the most urgent first. `tone` is the meaning its colour
// has everywhere in the app (style.css).
const SECTIONS = [
  { key: 'permisos', tone: 'perm', icon: 'lock', one: 'Permiso', many: 'Permisos', title: 'Permisos', sub: 'Un agente está parado hasta que contestes' },
  { key: 'preguntas', tone: 'warn', icon: 'ask', one: 'Pregunta', many: 'Preguntas', title: 'Preguntas del Maestro', sub: 'El trabajo sigue mientras tanto con la opción en uso' },
  { key: 'listos', tone: 'ok', icon: 'check', one: 'Listo', many: 'Listos', title: 'Listos para integrar', sub: 'Terminados: falta que decidas si entran' },
  { key: 'fallos', tone: 'bad', icon: 'warn', one: 'Fallo', many: 'Fallos', title: 'Fallos y atascos', sub: 'No avanzan sin ti' },
];

// The answers a permission offers (src/orq/core/permissions.py).
const ALLOW = 'Permitir';
const ALWAYS = 'Permitir siempre en este proyecto';
const DENY = 'Rechazar';

export function mount(root, ctx, params) {
  const box = h('div', { class: 'waiting' });
  root.append(box);
  const asking = new Set();       // tickets whose detail is on its way
  const answering = new Set();    // decisions being answered
  const marking = new Set();      // steps of «Te toca» whose mark is on its way
  let alive = true;
  let drawn = '';
  // full power counts down: only its time is written again, the card is not redrawn
  const clock = setInterval(() => refreshCountdowns(box), 20000);

  async function answer(decision, value) {
    if (answering.has(decision.id)) return;
    answering.add(decision.id);
    render(true);
    try {
      const res = await ctx.net.order({ op: 'decision.answer', id: decision.id, answer: value });
      toast(res.text || `${decision.id}: «${shorten(value, 60)}»`, { kind: 'ok' });
    } catch (err) {
      toast(err.message, { kind: 'error' });
    }
    answering.delete(decision.id);
    if (alive) render(true);
  }

  async function other(decision) {
    const got = await confirm({
      title: 'Otra respuesta',
      text: decision.question,
      confirmLabel: 'Responder',
      input: { label: 'Tu respuesta', placeholder: 'Escribe lo que prefieres', required: true },
    });
    if (got && got.value) answer(decision, got.value);
  }

  /** The actions of a waiting ticket come with the whole ticket: ask for it once. */
  const fresh = (id) => {
    const full = S.full.get(id);
    return !!full && full._summary === (ticketById(id) || {}).updated;
  };

  async function detail(id) {
    if (asking.has(id) || fresh(id) || !canOrder()) return;
    asking.add(id);
    try {
      const res = await ctx.net.order({ op: 'ticket.get', id });
      if (res.ticket) keepFull(res.ticket);
    } catch { /* the card still opens the ticket */ }
    asking.delete(id);
  }

  const ticketLinks = (d) => (d.tickets || []).map((t) => h('a', { class: 'chip link', href: route('ticket', t) }, String(t)));

  function permissionCard(d) {
    const able = canOrder() && !answering.has(d.id);
    const options = Array.isArray(d.options) ? d.options.map(String) : [];
    const asked = parsePermission(d.question);
    const tap = (option) => ({ click: () => answer(d, option) });
    const shell = asked && /^(Bash|PowerShell)$/.test(asked.tool);
    const model = asked ? asked.label.slice(asked.label.indexOf(':') + 1) : '';
    const others = options.filter((o) => o !== ALLOW && o !== ALWAYS && o !== DENY);
    return h('article', { class: 'perm' + (answering.has(d.id) ? ' busy' : '') },
      h('div', { class: 'perm-h' },
        asked ? labBadge(labOf(asked.label)) : null,
        h('b', { class: 'perm-who', text: asked ? asked.who : d.id || 'Permiso' }),
        asked ? h('span', { class: 'perm-m', text: modelTag(model.split('@')[0]).name }) : null,
        d.created ? h('span', { class: 'perm-age' }, 'espera hace ', ageEl(d.created)) : null),
      h('div', { class: 'perm-b' },
        h('div', { class: 'decision-top' }, h('span', { class: 'tk-id', text: d.id || '' }), asked ? engineEl(engineOf(asked.label), { bare: true }) : null, ticketLinks(d)),
        asked ? [
          h('p', { class: 'perm-l', text: shell ? 'Quiere ejecutar en su terminal' : `Quiere usar ${asked.tool}` }),
          h('code', { class: 'perm-c', text: asked.what }),
          asked.why ? h('p', { class: 'perm-y', text: asked.why }) : null,
        ] : h('p', { class: 'perm-q', text: d.question || '' }),
        h('div', { class: 'perm-a' },
          options.includes(ALLOW) ? h('button', { type: 'button', class: 'btn perm-go', disabled: !able, on: tap(ALLOW) }, h('span', { text: ALLOW })) : null,
          options.includes(DENY) ? h('button', { type: 'button', class: 'btn', disabled: !able, on: tap(DENY) }, h('span', { text: DENY })) : null,
          others.map((o) => h('button', { type: 'button', class: 'btn', disabled: !able, on: tap(o) }, h('span', { text: o })))),
        options.includes(ALWAYS) ? h('button', { type: 'button', class: 'perm-always', disabled: !able, on: tap(ALWAYS) },
          asked && asked.rule ? ['Permitir siempre ', h('code', { text: asked.rule }), ' en este proyecto'] : ALWAYS) : null));
  }

  function questionCard(d) {
    const able = canOrder() && !answering.has(d.id);
    const options = Array.isArray(d.options) ? d.options.map(String) : [];
    // The option the work goes on with meanwhile is the one marked; without one, the recommended.
    const marked = d.interim != null && options.includes(String(d.interim)) ? String(d.interim) : d.recommended;
    return h('article', { class: 'decision' + (answering.has(d.id) ? ' busy' : '') },
      h('div', { class: 'decision-top' }, h('span', { class: 'tk-id', text: d.id || 'Decisión' }),
        (d.tickets || []).length ? h('span', { class: 'decision-on', text: 'sobre' }) : null, ticketLinks(d)),
      h('h3', { class: 'decision-q', text: d.question || '' }),
      artifactLinks(d),
      d.interim && !options.includes(String(d.interim)) ? h('p', { class: 'decision-i' }, 'Mientras no contestes, se sigue con ', h('b', { text: String(d.interim) }), '.') : null,
      h('div', { class: 'decision-o' },
        options.map((option) => h('button', { type: 'button', class: 'opt' + (option === marked ? ' on' : ''), disabled: !able, on: { click: () => answer(d, option) } },
          h('i', { class: 'opt-r' }),
          h('span', { class: 'opt-t', text: option }),
          option === d.interim ? h('span', { class: 'opt-k', text: 'en uso' }) : null,
          option === d.recommended && option !== d.interim ? h('span', { class: 'opt-k', text: 'recomendada' }) : null)),
        h('button', { type: 'button', class: 'opt ghost', disabled: !able, on: { click: () => other(d) } },
          icon('edit'), h('span', { class: 'opt-t', text: options.length ? 'Escribir otra respuesta' : 'Escribir la respuesta' }))));
  }

  /** What the question asks to read first (orq decision ask --artefacto): each opens in the viewer. */
  function artifactLinks(d) {
    const list = Array.isArray(d.artifacts) ? d.artifacts.filter((a) => a && a.id && a.name) : [];
    if (!list.length) return null;
    return h('div', { class: 'decision-a' }, list.map((a) => h('a', { class: 'btn small decision-art', href: fileRoute(a.id, a.name) },
      icon('sheets'), h('span', { text: `Ver ${a.title} ${vLabel(a.version)}` }), icon('chevron'))));
  }

  /** The strip of a ticket's card: its verdict in its colour, with the logo of who gave it. */
  function strip(t, full) {
    const verdicts = full && Array.isArray(full.verdicts) ? full.verdicts.filter((v) => v && typeof v === 'object') : [];
    const said = causeStrip(t, verdicts);
    // a same-lab audit with no APPROVE to take the place of: its own cause, and the mark apart (audit.js)
    return markApart(t, verdicts) ? [said, h('p', { class: 'v-samelab small' }, icon('warn'), h('span', { text: SAME_LAB_TEXT + '.' }))] : said;
  }

  function causeStrip(t, verdicts) {
    const last = verdicts.length ? verdicts[verdicts.length - 1] : null;
    if (t.state === 'AWAITING_HUMAN' && approvalDoesNotCount(t, verdicts)) {
      // the author's own lab approved it: that is not an approval (audit.js)
      return h('div', { class: 'wt-strip tone-warn' }, icon('warn'), h('span', null, h('b', { text: SAME_LAB_TEXT + '.' })));
    }
    if (t.state === 'AWAITING_HUMAN' && last && last.verdict === 'APPROVE') {
      const req = reviewerOf(t, last);
      return h('div', { class: 'wt-strip tone-ok' }, labBadge(req.lab, req.lab_name),
        h('span', null, h('b', { text: 'Aprobado' }), ` por ${modelTag(req.model, req.effort).name}` + (last.round != null ? ` en la ronda ${last.round}` : '')));
    }
    const st = standing(t, verdicts);
    return h('div', { class: 'wt-strip tone-' + st.tone }, h('span', null, h('b', { text: st.title }), st.text ? ' ' + st.text : ''));
  }

  function ticketCard(t) {
    const full = fresh(t.id) ? S.full.get(t.id) : null;      // what could be done depends on the state it was asked in
    const actions = full && Array.isArray(full.actions) ? full.actions : null;
    const files = full && Array.isArray(full.files) ? full.files : null;
    const count = files ? files.length : Number(t.files) || 0;
    const shots = files ? files.filter((f) => fileKind(f.type, f.name) === 'image').length : 0;
    const last = full && Array.isArray(full.verdicts) && full.verdicts.length ? full.verdicts[full.verdicts.length - 1] : null;
    const found = last && typeof last === 'object' && last.mode !== 'asset' ? findingsOf(last) : 0;
    const facts = [count ? plural(count, 'entrega', 'entregas') : '', shots ? plural(shots, 'captura', 'capturas') : '', found ? plural(found, 'hallazgo', 'hallazgos') : ''].filter(Boolean);
    return h('article', { class: 'wt' },
      h('a', { class: 'wt-head', href: route('ticket', t.id) },
        h('div', { class: 'tk-top' }, h('span', { class: 'tk-id', text: t.id }),
          h('span', { class: 'wt-when', text: [kindLabel(t.kind), t.updated ? fmtAgo(t.updated) : ''].filter(Boolean).join(' · ') }), icon('chevron', 'tk-go')),
        h('h3', { class: 'wt-title', text: t.title || '' }),
        strip(t, full),
        facts.length ? h('p', { class: 'wt-meta' }, facts.map((fact) => h('span', { text: fact }))) : null),
      whoLine(t) || null,
      actions ? actionButtons(ctx, { ...full, ...t }, actions, () => S.full.delete(t.id), { detail: route('ticket', t.id) }) : null);
  }

  const CARD = { permisos: permissionCard, preguntas: questionCard, listos: ticketCard, fallos: ticketCard };

  /** A ticket going in: locked (nothing to decide), with the step it is on. */
  function mergingCard(t) {
    const st = standing(t);
    return h('article', { class: 'wt merging' },
      h('a', { class: 'wt-head', href: route('ticket', t.id) },
        h('div', { class: 'tk-top' }, h('span', { class: 'tk-id', text: t.id }),
          h('span', { class: 'wt-when', text: [kindLabel(t.kind), t.updated ? fmtAgo(t.updated) : ''].filter(Boolean).join(' · ') }), icon('chevron', 'tk-go')),
        h('h3', { class: 'wt-title', text: t.title || '' }),
        h('div', { class: 'wt-strip tone-live' }, icon('lock'), h('span', null, h('b', { text: st.title }))),
        batchLine(t)),
      t.batch && t.merge && t.merge.phase === 'queued' ? null : mergeSteps(t, t.merge, { compact: true }));
  }

  function mergingSection(items) {
    return h('section', { class: 'wsec tone-live', data: { section: 'integrando' } },
      h('div', { class: 'wsec-h' },
        h('span', { class: 'wsec-i' }, icon('merge')),
        h('div', { class: 'wsec-t' }, h('h2', { tabIndex: -1, text: 'Integrándose' }), h('span', { text: 'Ya decidiste: orq los integra y te avisa al terminar' }))),
      h('div', { class: 'stack' }, items.map(mergingCard)));
  }

  /** Autopilot (src/orq/core/autopilot.py): the agents decide the routine by themselves, e.g. at night. */
  function pilotCard() {
    if (!S.auto || typeof S.auto.pilot !== 'boolean') return null;   // a computer whose orq predates it
    const toggle = h('input', { type: 'checkbox', disabled: !canOrder() });
    toggle.checked = S.auto.pilot;
    toggle.addEventListener('change', async () => {
      try {
        const res = await ctx.net.order({ op: 'auto.pilot', on: toggle.checked });
        toast(res.text || 'Hecho.', { kind: 'ok' });
      } catch (err) {
        toggle.checked = !toggle.checked;
        toast(err.message, { kind: 'error' });
      }
    });
    return h('div', { class: 'card' }, h('label', { class: 'set-row' }, h('span', { class: 'set-t' },
      h('b', { text: 'Piloto automático' }),
      h('span', { text: S.auto.pilot
        ? 'Los agentes deciden solos lo rutinario y rechazan lo delicado; solo escriben en su carpeta. Aprobar, integrar, borrar y hacer push siguen siendo tuyos.'
        : 'Apagado: lo que las reglas de un agente no permiten te lo pregunta a ti. Enciéndelo para dejarlos trabajar solos (por ejemplo, de noche).' })),
    toggle));
  }

  /** Take the person to a section: a smooth scroll (none for whoever asked for no motion), and the focus with it. */
  function jump(key, smooth = true) {
    const section = box.querySelector(`[data-section="${key}"]`);
    if (!section) return;
    section.scrollIntoView({ behavior: smooth && !reducedMotion() ? 'smooth' : 'auto', block: 'start' });
    const title = section.querySelector('h2');
    if (title) title.focus({ preventScroll: true });
  }

  function render(force) {
    const groups = waitingBySection();
    const going = integrating();
    const tickets = [...groups.listos, ...groups.fallos];
    const jobs = going.length ? S.fleet.filter((a) => going.some((t) => t.id === a.ticket)).map((a) => [a.id, a.live]) : [];
    const sig = JSON.stringify([groups, going, jobs, canOrder(), tickets.map((t) => fresh(t.id)), [...answering], S.auto && S.auto.pilot,
      S.pleno, S.todo, S.batch, [...marking]]);
    if (!force && sig === drawn) return;
    drawn = sig;
    clear(box);
    const total = SECTIONS.reduce((sum, s) => sum + groups[s.key].length, 0);
    ctx.setTitle('Te esperan', total ? String(total) : '');
    if (!S.has) return;
    const todo = todoCard(ctx, marking, () => alive && render(true));
    if (todo) box.append(todo);
    const pilot = pilotCard();
    const pleno = plenoCard(ctx);
    if (pilot || pleno) box.append(h('div', { class: 'ws-auto' }, pilot, pleno));
    const ended = batchEndCard(() => alive && render(true));
    if (ended) box.append(ended);
    if (!total) {
      box.append(emptyState('check', 'Nada te espera', 'Cuando un agente pida un permiso, el Maestro tenga una pregunta o un ticket esté listo para que decidas, aparecerá aquí.'));
      if (going.length) box.append(mergingSection(going));
      return;
    }
    const urgent = groups.permisos.length;
    box.append(h('p', { class: 'ws-lead' }, plural(total, 'cosa', 'cosas'), urgent ? h('b', { text: ', ' + plural(urgent, 'urgente', 'urgentes') }) : null));
    if (!canOrder()) box.append(h('p', { class: 'inline-warn' }, icon('warn'), 'El ordenador no está conectado: puedes mirar, pero no contestar.'));
    box.append(waitBoxes(groups, { onPick: (key) => jump(key), label: 'Saltar a una sección' }));
    for (const s of SECTIONS) {
      const items = groups[s.key];
      if (!items.length) continue;
      box.append(h('section', { class: 'wsec tone-' + s.tone, data: { section: s.key } },
        h('div', { class: 'wsec-h' },
          h('span', { class: 'wsec-i' }, icon(s.icon)),
          h('div', { class: 'wsec-t' }, h('h2', { tabIndex: -1, text: s.title }), h('span', { text: s.sub }))),
        s.key === 'listos' ? integrateAllRow(ctx) : null,
        h('div', { class: 'stack' }, items.map(CARD[s.key]))));
      if (s.key === 'listos' && going.length) box.append(mergingSection(going));
    }
    if (going.length && !groups.listos.length) box.append(mergingSection(going));
    for (const t of tickets) detail(t.id);
  }

  render(true);
  // Opened on one of its sections (the boxes of the schema lead here): go to it, once the page has settled.
  const wanted = params && params[0];
  if (wanted && SECTIONS.some((s) => s.key === wanted)) requestAnimationFrame(() => alive && jump(wanted, false));

  return {
    update(keys) {
      if (keys.has('decisions') || keys.has('tickets') || keys.has('fleet') || keys.has('auto') || keys.has('snapshot') || keys.has('full') || keys.has('link') || keys.has('sessions')
        || keys.has('pleno') || keys.has('todo') || keys.has('batch')) render(false);
    },
    unmount() {
      alive = false;
      clearInterval(clock);
    },
  };
}
