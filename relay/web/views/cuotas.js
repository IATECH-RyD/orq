// Cuotas y coste: how much of each account is used, when each window resets, and what the week
// and each ticket cost (as the CLIs report it: what the same work would have cost by API).

import { h, icon, clear, fmtMoney, fmtPct, fmtRemaining, fmtWhen, shorten } from '../dom.js';
import { S, canOrder } from '../state.js';
import { labColor, labOfPool, engineOfPool } from '../labs.js';
import { labBadge, engineEl, bar, button, sectionTitle, emptyState, toast } from '../ui.js';
import { route } from './esquema.js';

const WINDOW = { '5h': 'Ventana de 5 horas', '7d': 'Semana', '1d': 'Día', '24h': 'Día' };
const STATUS = {
  allowed: null,
  allowed_warning: ['cerca del límite', 'warn'],
  rejected: ['agotada', 'bad'],
  exceeded: ['agotada', 'bad'],
  blocked: ['agotada', 'bad'],
};

export function mount(root, ctx) {
  const box = h('div', { class: 'quotas' });
  root.append(box);
  let busy = false;
  let drawn = '';

  async function refresh() {
    busy = true;
    render(true);
    try {
      const res = await ctx.net.order({ op: 'quota.refresh' });
      toast(res.text || 'Cuotas medidas otra vez.', { kind: 'ok' });
    } catch (err) {
      toast(err.message, { kind: 'error' });
    }
    busy = false;
    render(true);
  }

  function poolCard(pool, now) {
    const lab = labOfPool(pool.name);
    const windows = (pool.windows || []).filter((w) => w && (!w.resets_at || w.resets_at > now));
    const card = h('article', { class: 'pool', vars: { '--lab': lab ? labColor(lab) : 'var(--mute)' } },
      h('div', { class: 'pool-h' }, lab ? labBadge(lab) : h('span', { class: 'lab none' }, h('span', { class: 'lab-l', text: '·' })), h('h2', { text: pool.name }),
        engineEl(engineOfPool(pool.name))));
    if (!windows.length) {
      card.append(h('p', { class: 'pool-free', text: /local/i.test(pool.name) ? 'Sin límite de cuota: corre en tu ordenador.' : 'Sin datos todavía: se mide con la primera ejecución.' }));
      return card;
    }
    for (const w of windows.sort((a, b) => String(a.key).localeCompare(String(b.key)))) {
      const status = STATUS[w.status] === undefined ? [String(w.status || ''), 'warn'] : STATUS[w.status];
      card.append(h('div', { class: 'win' },
        h('div', { class: 'win-top' },
          h('span', { class: 'win-n', text: WINDOW[w.key] || w.key }),
          status && status[0] ? h('span', { class: 'tag ' + status[1], text: status[0] }) : null,
          h('b', { class: 'win-v', text: fmtPct(w.used) })),
        bar(w.used, 'big'),
        w.resets_at ? h('p', { class: 'win-r', text: `Se restablece en ${fmtRemaining(w.resets_at - now)} · ${fmtWhen(w.resets_at)}` }) : null));
    }
    return card;
  }

  function render(force) {
    const sig = JSON.stringify([S.quota, S.auto, S.spend, S.tickets.map((t) => [t.id, t.cost]), canOrder(), busy]);
    if (!force && sig === drawn) return;
    drawn = sig;
    clear(box);
    const now = Date.now() / 1000;
    const pools = S.quota.filter((p) => p && p.name);

    box.append(sectionTitle('Cuotas', button(busy ? 'Midiendo…' : 'Volver a medir', { kind: 'small', iconName: 'refresh', disabled: busy || !canOrder(), onClick: refresh })));
    const auto = S.auto;
    if (auto) {
      // what the quota is holding right now, and whether it goes on by itself
      for (const held of (auto.held || [])) {
        const what = [...(held.tickets || []), held.maestro ? 'el Maestro' : null].filter(Boolean).join(', ');
        box.append(h('div', { class: 'card held' }, icon('gauge'), h('p', null,
          h('b', { text: `En pausa por la cuota de ${held.name}` }),
          h('span', { text: ` ${what || ''}. ` + (held.until ? `Vuelve en ${fmtRemaining(held.until - now)} · ${fmtWhen(held.until)}.` : 'No se sabe cuándo vuelve.')
            + (auto.resume ? ' Se reanuda solo.' : ' No se reanudará solo.') }))));
      }
      const toggle = h('input', { type: 'checkbox', disabled: !canOrder() });
      toggle.checked = !!auto.resume;
      toggle.addEventListener('change', async () => {
        try {
          const res = await ctx.net.order({ op: 'auto.resume', on: toggle.checked });
          toast(res.text || 'Hecho.', { kind: 'ok' });
        } catch (err) {
          toggle.checked = !toggle.checked;
          toast(err.message, { kind: 'error' });
        }
      });
      box.append(h('div', { class: 'card' }, h('label', { class: 'set-row' }, h('span', { class: 'set-t' },
        h('b', { text: 'Reanudar solo al volver la cuota' }),
        h('span', { text: 'Lo que la cuota corte (tickets y el turno del Maestro) sigue por su cuenta cuando la ventana se restablece. Te aviso al cortarse y al reanudar.' })),
      toggle)));
    }
    if (pools.length) box.append(h('div', { class: 'stack' }, pools.map((p) => poolCard(p, now))));
    else box.append(emptyState('gauge', 'Sin datos de cuotas', 'Se miden con la primera ejecución de cada motor.'));

    const spend = S.spend;
    if (spend) {
      box.append(sectionTitle('Coste de los últimos 7 días'), h('div', { class: 'spend' },
        h('div', { class: 'spend-i' }, h('b', { text: fmtMoney(spend.project) }), h('span', { text: 'en este proyecto' })),
        h('div', { class: 'spend-i' }, h('b', { text: fmtMoney(spend.all) }), h('span', { text: 'en todos' }))),
      h('p', { class: 'quiet', text: 'Es lo que cada ejecución habría costado por API. Con una suscripción no se cobra, pero es la cifra que compara modelos y tickets.' }));
    }

    const costly = S.tickets.filter((t) => t.cost >= 0.005).sort((a, b) => b.cost - a.cost).slice(0, 12);
    if (costly.length) {
      const top = costly[0].cost;
      box.append(sectionTitle('Por ticket'), h('div', { class: 'card rows' }, costly.map((t) => h('a', { class: 'cost-row', href: route('ticket', t.id) },
        h('span', { class: 'tk-id', text: t.id }),
        h('span', { class: 'cost-t', text: shorten(t.title, 60) }),
        h('span', { class: 'cost-b' }, (() => {
          const fill = h('i');
          fill.style.width = Math.max(4, (t.cost / top) * 100).toFixed(1) + '%';
          return fill;
        })()),
        h('b', { class: 'cost-v', text: fmtMoney(t.cost) }), icon('chevron')))));
    }
  }

  render(true);
  const timer = setInterval(() => render(true), 60000);      // the countdowns

  return {
    update(keys) {
      if (keys.has('quota') || keys.has('auto') || keys.has('spend') || keys.has('tickets') || keys.has('snapshot') || keys.has('link') || keys.has('sessions')) render(false);
    },
    unmount() {
      clearInterval(timer);
    },
  };
}
