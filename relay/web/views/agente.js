// Agente: what one agent is doing now, what it has done, what it has cost; and stopping it.

import { h, icon, clear, fmtClock, fmtMoney, fmtPct, fmtTokens, shorten, plainWords } from '../dom.js';
import { S, canOrder, agentById } from '../state.js';
import { labColor } from '../labs.js';
import { markdown } from '../md.js';
import { labBadge, engineEl, modelEl, agentPill, bar, ageEl, button, sectionTitle, confirm, toast, emptyState } from '../ui.js';
import { baseName } from './ticket.js';
import { route } from './esquema.js';

const DONE = new Set(['ENTREGO', 'FALLO', 'DETENIDO']);

/** One event as a line of the activity feed (the terminal's `event_lines`). Null: not worth a line. */
function eventLine(ev) {
  const d = ev.data || {};
  const make = (cls, mark, text) => h('li', { class: 'evl ' + cls + (ev.parent ? ' sub' : '') },
    h('time', { text: fmtClock(ev.ts, true) }), h('span', { class: 'evl-m', text: mark }), h('span', { class: 'evl-t', text }));
  switch (ev.kind) {
    case 'user':
      if (d.internal === 'relevo') return make('note', '—', 'orq pide un resumen para el relevo');
      return make(d.internal ? 'note' : 'me', d.internal ? 'orq' : 'tú', shorten(String(d.text || '').replace(/^\[aviso de orq\]\s*/, ''), 400));
    case 'text':
      return String(d.text || '').trim() ? make('say', '', shorten(d.text, 500)) : null;
    case 'text_delta':
      return String(d.text || '').trim() ? make('say writing', '', '…' + String(d.text).split(/\s+/).join(' ').slice(-220)) : null;
    case 'tool_start':
      return make('tool', '›', ev.summary || d.name || 'herramienta');
    case 'tool_end':
      return d.is_error ? make('bad', '‹', shorten(d.output || ev.summary || 'falló', 240)) : null;
    case 'subagent_start':
      return make('subs', '+', `subagente ${d.role || ''}: ${d.description || ev.summary || ''}`);
    case 'subagent_end':
      return make('subs', '−', `subagente terminado${d.status ? ' (' + d.status + ')' : ''}`);
    case 'permission_denied':
      return make('warn', '!', ev.summary || 'permiso denegado');
    case 'error':
    case 'retry':
      return make('bad', '!', ev.summary || ev.kind);
    case 'status':
      if (d.orq) return make('note', '—', ev.summary || '');
      return d.status === 'compact' ? make('note', '—', 'contexto compactado') : null;
    case 'rate_limit': {
      const state = (d.info || {}).status;
      return state && state !== 'allowed' ? make('warn', '!', 'cuota: ' + state) : null;
    }
    case 'init':
      return make('dim', '·', (ev.summary || 'arrancó') + (d.model ? ' · ' + d.model : ''));
    case 'result':
      return make(d.ok === false ? 'bad' : 'dim', '·', ev.summary || (d.ok === false ? 'terminó con error' : 'terminó el turno'));
    case 'exit':
      return d.ok === false ? make('bad', '·', (ev.summary || 'salió') + (d.error ? ': ' + d.error : '')) : null;
    default:
      return null;
  }
}

function names(paths, limit = 8) {
  const list = (Array.isArray(paths) ? paths : []).map(String);
  const shown = list.slice(-limit).reverse().map(baseName);
  return shown.join(', ') + (list.length > shown.length ? ` y ${list.length - shown.length} más` : '');
}

export function mount(root, ctx, params) {
  const id = params[0] || '';
  const head = h('div');
  const feedBox = h('div');
  root.append(h('div', { class: 'agent' }, head, feedBox));
  let extra = null;          // what `agent.get` adds: files, skills, last text
  let fetched = [];
  let failed = '';
  let wasLive = null;
  let alive = true;
  let headSig = '';
  let loading = false;

  async function load() {
    if (loading || !canOrder()) return;
    loading = true;
    try {
      const res = await ctx.net.order({ op: 'agent.get', id });
      extra = res.agent || null;
      fetched = Array.isArray(res.events) ? res.events : [];
      failed = '';
    } catch (err) {
      failed = err.message;
    }
    loading = false;
    if (alive) {
      headSig = '';
      renderHead();
      renderFeed();
    }
  }

  async function stop(agent) {
    const ok = await confirm({
      title: `Detener a ${agent.number || ''} ${agent.role || 'agente'}`.replace(/\s+/g, ' '),
      text: agent.ticket ? `Trabaja en ${agent.ticket}. Si lo detienes, el ticket queda interrumpido y te espera.` : 'Se corta lo que esté haciendo.',
      confirmLabel: 'Detener',
      danger: true,
    });
    if (!ok) return;
    try {
      const res = await ctx.net.order({ op: 'agent.stop', id });
      toast(res.text || 'Agente detenido.', { kind: 'ok' });
    } catch (err) {
      toast(err.message, { kind: 'error' });
    }
  }

  function renderHead() {
    const a = agentById(id) || extra;
    const sig = JSON.stringify([a, extra && [extra.files_read, extra.files_written, extra.skills, extra.last_text], canOrder(), failed]);
    if (sig === headSig) return;
    headSig = sig;
    clear(head);
    if (!a) {
      ctx.setTitle('Agente', '');
      head.append(emptyState('warn', 'Este agente ya no está en la flota', failed || 'orq olvida a los agentes más antiguos que ya terminaron. Su trabajo sigue en el ticket.'));
      return;
    }
    ctx.setTitle(`${a.number || ''} ${a.role || 'agente'}`.trim(), a.ticket || '');
    const done = DONE.has(a.state) || (!a.live && !!a.ended);
    const more = extra && extra.id === a.id ? extra : {};
    const children = S.fleet.filter((x) => x.parent === a.id);

    head.append(h('header', { class: 'agh' + (a.live ? ' live' : ''), vars: { '--lab': labColor(a.lab) } },
      h('div', { class: 'agh-top' },
        h('span', { class: 'ag-num big', text: a.number || '·' }),
        h('div', { class: 'agh-who' },
          h('h1', { class: 'agh-role', text: a.role || 'agente' }),
          a.engine && a.engine !== '-' ? h('div', { class: 'agh-model' }, modelEl(a.model, a.effort, a.lab), engineEl(a.engine)) : null),
        labBadge(a.lab, a.lab_name, true)),
      h('div', { class: 'agh-state' }, agentPill(a.state), done ? ageEl(a.started, a.ended || a.started) : ageEl(a.started),
        a.conversation ? h('a', { class: 'chip link', href: route('conversacion') }, 'Maestro', icon('chevron'))
          : a.ticket ? h('a', { class: 'chip link', href: route('ticket', a.ticket) }, a.ticket, icon('chevron')) : null),
      h('div', { class: 'agh-now' },
        h('span', { class: 'eyebrow', text: done ? 'Terminó' : 'Ahora' }),
        a.live && a.loop && a.loop.times > 0 ? h('p', { class: 'agh-act err', role: 'status',
          text: `Da vueltas: repite la misma llamada (${a.loop.times} seguidas): ${a.loop.call || ''}`.replace(/: $/, '') }) : null,
        h('p', { class: 'agh-act' + (a.error && !a.live ? ' err' : ''), text: (a.error && !a.live ? a.error : a.activity) || (a.live ? 'trabajando' : '—') }))));

    const stats = [
      ['Turnos', a.turns || 0],
      ['Herramientas', a.tools || 0],
      ['Tokens leídos', fmtTokens(a.tokens_in)],
      ['Tokens escritos', fmtTokens(a.tokens_out)],
      ['Coste', fmtMoney(a.cost)],
    ];
    const grid = h('div', { class: 'stats' }, stats.map(([label, value]) => h('div', { class: 'stat' }, h('b', { text: String(value) }), h('span', { text: label }))));
    grid.append(h('div', { class: 'stat' },
      a.context != null && a.context > 0 ? h('b', null, fmtPct(a.context)) : h('b', { text: '—' }),
      h('span', { text: 'Contexto' }),
      a.context != null && a.context > 0 ? bar(a.context) : null));
    head.append(grid);

    if (a.live && !a.conversation) {
      head.append(h('div', { class: 'act-bar' }, button('Detener este agente', { kind: 'danger-soft', iconName: 'stop', disabled: !canOrder(), onClick: () => stop(a) }),
        canOrder() ? null : h('p', { class: 'act-off', text: 'El ordenador no está conectado.' })));
    }

    if (children.length) {
      head.append(sectionTitle('Subagentes', String(children.length)), h('div', { class: 'card rows' }, children.map((c) => h('a', { class: 'row-agent', href: route('agente', c.id) },
        h('span', { class: 'ag-num', text: c.number || '·' }),
        h('span', { class: 'row-agent-t' }, h('b', { text: c.role || 'subagente' }), h('span', { text: shorten(c.activity || '', 80) })),
        agentPill(c.state), icon('chevron')))));
    }

    const facts = [];
    if ((more.files_written || []).length) facts.push(['editados', `${more.files_written.length}: ${names(more.files_written)}`]);
    if ((more.files_read || []).length) facts.push(['leídos', `${more.files_read.length}: ${names(more.files_read, 6)}`]);
    if ((more.skills || []).length) facts.push(['skills', more.skills.slice(-8).reverse().join(', ')]);
    if (facts.length) {
      head.append(sectionTitle('Lo que tocó'), h('dl', { class: 'card facts' }, facts.map(([k, v]) => [h('dt', { text: k }), h('dd', { text: v })])));
    }
    if (more.last_text && String(more.last_text).trim()) {
      head.append(sectionTitle('Lo último que dijo'), h('details', { class: 'card fold' },
        h('summary', null, h('span', { text: shorten(plainWords(more.last_text), 110) }), icon('down')),
        h('div', { class: 'brief-b' }, markdown(String(more.last_text).slice(0, 20000), { compact: true }))));
    }
  }

  function renderFeed() {
    const live = S.agentLog.get(id) || [];
    const key = (ev) => `${ev.ts}|${ev.kind}|${ev.summary || ''}`;
    const seen = new Set(live.map(key));
    const all = [...fetched.filter((ev) => ev && !seen.has(key(ev)) && ev.kind !== 'text_delta'), ...live].sort((x, y) => (x.ts || 0) - (y.ts || 0));
    const lines = all.map(eventLine).filter(Boolean).slice(-80);
    clear(feedBox);
    if (!agentById(id) && !extra) return;
    feedBox.append(sectionTitle('Actividad', lines.length ? 'lo más reciente arriba' : ''));
    if (!lines.length) {
      feedBox.append(h('p', { class: 'quiet', text: failed || (canOrder() ? 'Todavía no hay eventos de este agente.' : 'Los eventos se piden al ordenador, que ahora no está conectado.') }));
      return;
    }
    feedBox.append(h('ol', { class: 'feed' }, lines.reverse()));
  }

  renderHead();
  renderFeed();
  load();

  return {
    update(keys, payload) {
      if (keys.has('fleet') || keys.has('snapshot') || keys.has('link') || keys.has('sessions')) {
        renderHead();
        const a = agentById(id);
        const liveNow = !!(a && a.live);
        if (wasLive === true && !liveNow) load();      // it just finished: ask for the full account
        wasLive = liveNow;
        if (!extra && canOrder() && !failed) load();
      }
      if (keys.has('ev') && payload && payload.agent_id === id) renderFeed();
    },
    unmount() {
      alive = false;
    },
  };
}
