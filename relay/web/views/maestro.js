// Sheets about the Maestro and its conversations: choose another Maestro, start a conversation,
// compact it, or go back to an earlier one.

import { h, icon, clear, fmtAgo } from '../dom.js';
import { S, canOrder } from '../state.js';
import { labBadge, engineEl, modelEl, sheet, confirm, toast } from '../ui.js';
import { newActivity, countLabel } from '../actividad.js';

function loading(text) {
  return h('div', { class: 'loading' }, h('i', { class: 'spin' }), h('span', { text }));
}

function failed(text) {
  return h('p', { class: 'sheet-err', text });
}

export function openMaestroMenu(ctx) {
  const able = canOrder();
  const item = (iconName, title, sub, run, always = false, tag = null) => h('button', { type: 'button', class: 'menu-i', disabled: !able && !always, on: { click: run } },
    icon(iconName), h('span', { class: 'menu-t' }, h('b', { text: title }), h('span', { text: sub })), tag, icon('chevron'));
  const fresh = newActivity(S.conversation.events, S.sid);
  const box = sheet({
    title: 'Maestro y conversación',
    content: h('div', { class: 'menu' },
      able ? null : h('p', { class: 'sheet-err', text: 'El ordenador no está conectado: ahora no se puede cambiar nada.' }),
      // only reading: it works with the computer off too
      item('toc', 'Actividad', 'Órdenes, avisos de orq y registro del Maestro', () => {
        box.close();
        ctx.go('actividad');
      }, true, fresh ? h('span', { class: 'tag conv-new', text: countLabel(fresh) }) : null),
      item('swap', 'Cambiar de Maestro', 'Otro modelo o esfuerzo; la conversación sigue', () => openMaestroPicker(ctx)),
      item('plus', 'Conversación nueva', 'Empieza con el contexto limpio', async () => {
        box.close();
        await run(ctx, { op: 'conversation.new' }, 'Conversación nueva.');
      }),
      item('refresh', 'Compactar', 'Releva al Maestro a una sesión limpia, con un resumen', async () => {
        const ok = await confirm({
          title: 'Compactar la conversación',
          text: 'orq pide al Maestro un resumen y sigue en una sesión limpia. Libera contexto; el detalle anterior ya no lo tendrá delante.',
          confirmLabel: 'Compactar',
        });
        if (ok) await run(ctx, { op: 'conversation.compact' }, 'Conversación compactada.');
      }),
      item('chat', 'Conversaciones anteriores', 'Vuelve a una que dejaste', () => openConversations(ctx))),
  });
}

async function run(ctx, body, fallback) {
  try {
    const res = await ctx.net.order(body);
    toast(res.text || fallback, { kind: 'ok' });
    return res;
  } catch (err) {
    toast(err.message, { kind: 'error' });
    return null;
  }
}

/** Switch, asking first when the model can bill apart (the list says so, or the PC answers so). */
async function switchTo(ctx, label, needsConfirm) {
  const ask = (reason) => confirm({
    title: 'Cambiar a ' + label,
    text: reason || 'Este modelo puede facturar aparte de tu suscripción.',
    detail: 'Si sigues, el Maestro pasa a ser este modelo y la conversación continúa.',
    confirmLabel: 'Cambiar igualmente',
  });
  let confirmed = false;
  if (needsConfirm) {
    if (!(await ask(''))) return;
    confirmed = true;
  }
  for (;;) {
    try {
      const res = await ctx.net.order(confirmed ? { op: 'maestro.switch', label, confirm: true } : { op: 'maestro.switch', label });
      toast(res.text || 'El Maestro ahora es ' + label + '.', { kind: 'ok' });
      return;
    } catch (err) {
      if (!confirmed && err.code === 'rejected' && err.result && err.result.needs_confirm) {
        if (!(await ask(err.message))) return;
        confirmed = true;
        continue;
      }
      toast(err.message, { kind: 'error' });
      return;
    }
  }
}

export async function openMaestroPicker(ctx) {
  const content = h('div', { class: 'picker' }, loading('Pidiendo los modelos al ordenador…'));
  const box = sheet({ title: 'Elegir Maestro', content });
  let res;
  try {
    res = await ctx.net.order({ op: 'maestro.choices' });
  } catch (err) {
    clear(content).append(failed(err.message));
    return;
  }
  const choices = Array.isArray(res.choices) ? res.choices : [];
  clear(content);
  if (!choices.length) {
    content.append(failed('El ordenador no ofrece ningún modelo ahora. Mira orq doctor.'));
    return;
  }
  const current = S.maestro ? S.maestro.label : '';
  const groups = new Map();
  for (const choice of choices) {
    const key = choice.lab_name || choice.lab || 'Otros';
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(choice);
  }
  const pick = (label, needs) => {
    box.close();
    switchTo(ctx, label, needs);
  };
  for (const [name, items] of groups) {
    const group = h('section', { class: 'picker-s' },
      h('h3', { class: 'picker-g' }, labBadge(items[0].lab, items[0].lab_name), h('span', { text: name })));
    for (const choice of items) {
      // the spec maestro.switch takes: engine:model (an orq before 0.1.5 sent the display name as label)
      const base = choice.engine && choice.model ? `${choice.engine}:${choice.model}` : String(choice.label || '').split('@')[0];
      const efforts = Array.isArray(choice.efforts) ? choice.efforts.filter(Boolean) : [];
      const isCurrent = current.split('@')[0] === base;
      const local = choice.engine === 'ollama';
      const head = h('div', { class: 'picker-n' },
        modelEl(choice.model, null, choice.lab),
        isCurrent ? h('span', { class: 'tag live', text: 'En uso' }) : null,
        engineEl(choice.engine || '?', { bare: true }));
      const notes = [
        choice.name ? h('p', { class: 'picker-d', text: String(choice.name) }) : null,
        choice.confirm ? h('p', { class: 'picker-d warnish', text: 'Puede facturarse aparte de tu suscripción.' }) : null,
        local ? h('p', { class: 'picker-d', text: 'Corre en este ordenador: sin cuota y sin que el código salga de aquí.' }) : null,
      ];
      if (efforts.length) {
        group.append(h('div', { class: 'picker-i' + (isCurrent ? ' on' : '') }, head, notes,
          h('div', { class: 'picker-e', role: 'group', 'aria-label': 'Esfuerzo' }, efforts.map((effort) => {
            const label = base + '@' + effort;
            return h('button', { type: 'button', class: 'chip-btn' + (label === current ? ' on' : ''), text: effort,
              'aria-pressed': label === current ? 'true' : 'false', on: { click: () => pick(label, !!choice.confirm) } });
          }))));
      } else {
        // without efforts to choose from, the whole card is the button
        group.append(h('button', { type: 'button', class: 'picker-i tap' + (isCurrent ? ' on' : ''), disabled: isCurrent,
          on: { click: () => pick(base, !!choice.confirm) } }, head, notes));
      }
    }
    content.append(group);
  }
}

export async function openConversations(ctx) {
  const content = h('div', { class: 'convs' }, loading('Pidiendo las conversaciones…'));
  const box = sheet({ title: 'Conversaciones', content });
  let res;
  try {
    res = await ctx.net.order({ op: 'conversation.list' });
  } catch (err) {
    clear(content).append(failed(err.message));
    return;
  }
  const items = Array.isArray(res.conversations) ? res.conversations : [];
  clear(content);
  if (!items.length) {
    content.append(failed('Todavía no hay conversaciones guardadas.'));
    return;
  }
  for (const item of items) {
    const isCurrent = item.current != null ? !!item.current : item.id === S.conversation.id;
    content.append(h('button', {
      type: 'button', class: 'menu-i' + (isCurrent ? ' on' : ''), disabled: isCurrent,
      on: {
        click: async () => {
          box.close();
          await run(ctx, { op: 'conversation.open', id: item.id }, 'Conversación retomada.');
        },
      },
    },
    icon('chat'),
    h('span', { class: 'menu-t' },
      h('b', { text: item.title || item.id || 'Sin título' }),
      h('span', { text: [item.maestro, item.messages != null ? item.messages + ' mensajes' : '', item.updated ? fmtAgo(item.updated) : ''].filter(Boolean).join(' · ') })),
    isCurrent ? h('span', { class: 'tag ok', text: 'abierta' }) : icon('chevron')));
  }
}
