// Full power (src/orq/core/pleno.py) on the phone: a card in «Te esperan», next to the autopilot's switch, with
// whether it is on, its goal and how long it has left, the button that switches it off and the summary of what
// the Maestro did with it; and the form that switches it on or extends it (hours from 1 to 24, and the goal).
//
// Switching it on or extending it gives a lot away: before the order leaves, the phone asks for the fingerprint
// with the door's own key (door.js `presence`). That check happens on this phone only (protocol §10, «La huella
// antes de una orden»). Switching it off asks for nothing but a yes. A project that does not let a phone switch it
// on (`[pleno] phone_on`, off by default and only the person's to change) says `may_on: false`: «Encender…» then
// says how to allow it on the computer instead of the form. One whose orq predates it sends no `pleno`: no card.
// Extending counts from now, as in the terminal, and never brings the end closer: the form does not offer fewer
// hours than are left, and the computer refuses them.

import { h, icon, clear, setText, fmtRemaining, fmtWhen } from '../dom.js';
import { S, canOrder, emit } from '../state.js';
import { button, sheet, confirm, toast } from '../ui.js';
import { micButton } from '../voice.js';

/** The hours the form offers at one tap; any whole number from 1 to `max_hours` goes on the slider. */
const QUICK = [2, 4, 8, 12, 24];
const GOAL_MAX = 1000;

/** The full power the computer sent, or null (an orq that predates it, or a reply that did not make sense). */
export function plenoOf(state = S) {
  const p = state && state.pleno;
  return p && typeof p === 'object' && typeof p.active === 'boolean' ? p : null;
}

/** «quedan 7 h 12 min», or «caduca ahora» at the very end. */
export function leftText(until, now = Date.now() / 1000) {
  const left = Number(until) - now;
  if (!Number.isFinite(left)) return '';
  return left <= 60 ? 'caduca ahora' : 'quedan ' + fmtRemaining(left);
}

/** How much of its time is left, from 0 to 1, for the bar. */
export function leftShare(start, until, now = Date.now() / 1000) {
  const whole = Number(until) - Number(start);
  if (!(whole > 0)) return 0;
  return Math.min(1, Math.max(0, (Number(until) - now) / whole));
}

/** Every countdown on screen, again (the card itself is drawn once: only its time moves). */
export function refreshCountdowns(root) {
  const now = Date.now() / 1000;
  for (const el of root.querySelectorAll('[data-pl-until]')) {
    const until = Number(el.dataset.plUntil);
    if (el.classList.contains('pl-bar')) el.style.setProperty('--left', String(leftShare(Number(el.dataset.plStart), until, now)));
    else setText(el, leftText(until, now));
  }
}

const who = (by) => (by === 'humano' ? 'tú' : String(by || '?'));

/** The card. `ctx`: the app's (its `net` gives the orders and the fingerprint). */
export function plenoCard(ctx) {
  const p = plenoOf();
  if (!p) return null;
  const able = canOrder();
  if (!p.active) {
    return h('div', { class: 'card pl', data: { pleno: 'off' } },
      h('div', { class: 'pl-h' },
        h('span', { class: 'pl-i' }, icon('power')),
        h('div', { class: 'pl-t' }, h('b', { text: 'Poder pleno' }), h('span', { class: 'pl-state', text: 'Apagado' }))),
      h('p', { class: 'pl-d', text: `Durante unas horas (de 1 a ${p.max_hours || 24}), el Maestro puede con orq lo que puedes tú, menos encenderlo o alargarlo: integra, publica, contesta y aprueba hasta cumplir el objetivo. Todo queda en su resumen.` }),
      h('div', { class: 'pl-a' },
        button('Encender…', { kind: p.may_on === false ? '' : 'primary', iconName: p.may_on === false ? 'info' : 'finger', disabled: !able,
          onClick: () => (p.may_on === false ? openPlenoClosed(p) : openPlenoForm(ctx, p)) }),
        p.trail ? button('Último resumen', { iconName: 'text', disabled: !able, onClick: () => openPlenoSummary(ctx) }) : null));
  }
  const now = Date.now() / 1000;
  return h('div', { class: 'card pl on', data: { pleno: 'on' } },
    h('div', { class: 'pl-h' },
      h('span', { class: 'pl-i' }, icon('power')),
      h('div', { class: 'pl-t' },
        h('b', null, 'Poder pleno ', h('span', { class: 'pl-on', text: 'activo' })),
        h('span', { class: 'pl-state' },
          h('span', { class: 'pl-left', data: { plUntil: p.until }, text: leftText(p.until, now) }),
          ` · hasta las ${fmtWhen(p.until)}`))),
    h('div', { class: 'pl-bar', role: 'img', 'aria-label': 'Tiempo que le queda', data: { plUntil: p.until, plStart: p.start },
      vars: { '--left': String(leftShare(p.start, p.until, now)) } }, h('i')),
    h('div', { class: 'pl-goal' }, h('span', { class: 'pl-k', text: 'Objetivo' }),
      h('p', { class: 'pl-g', text: p.objective || 'Sin objetivo escrito: el Maestro te lo preguntará o seguirá con lo que ya le pediste.' })),
    h('p', { class: 'pl-who', text: (p.by === 'humano' ? `Lo encendiste tú el ${fmtWhen(p.start)}.` : `Lo encendió ${who(p.by)} el ${fmtWhen(p.start)}.`)
      + ' El Maestro puede con orq lo que puedes tú, menos encenderlo o alargarlo.' }),
    h('div', { class: 'pl-a' },
      button('Apagar', { kind: 'danger-soft', iconName: 'power', disabled: !able, onClick: () => switchOff(ctx) }),
      button('Alargar…', { iconName: p.may_on === false ? 'info' : 'finger', disabled: !able,
        onClick: () => (p.may_on === false ? openPlenoClosed(p) : openPlenoForm(ctx, p)) }),
      button('Resumen', { iconName: 'text', disabled: !able, onClick: () => openPlenoSummary(ctx) })));
}

/** What the computer answered about full power, kept at once (the next `state` says the same). */
function keep(view) {
  if (view && typeof view === 'object' && typeof view.active === 'boolean') {
    S.pleno = view;
    emit('pleno');
  }
}

async function switchOff(ctx) {
  const yes = await confirm({
    title: 'Apagar el poder pleno',
    text: 'El Maestro deja de poder lo que es tuyo desde ahora: lo que tenga a medias te lo preguntará.',
    detail: 'Lo que ya hizo queda en su resumen. Volver a encenderlo pide la huella.',
    confirmLabel: 'Apagar', danger: true,
  });
  if (!yes) return;
  try {
    const res = await ctx.net.order({ op: 'pleno.off' });
    keep(res.pleno);
    toast(res.text || 'Poder pleno apagado.', { kind: 'ok' });
  } catch (err) {
    toast(err.message, { kind: 'error' });
  }
}

/** What the Maestro did with the last full power, as `orq piloto pleno resumen` prints it. */
export async function openPlenoSummary(ctx) {
  const body = h('div', { class: 'pl-sum-w' }, h('div', { class: 'loading' }, h('i', { class: 'spin' }), h('span', { text: 'Pidiendo el resumen…' })));
  const box = sheet({ title: 'Lo que hizo con el poder pleno', content: body });
  try {
    const res = await ctx.net.order({ op: 'pleno.summary' });
    clear(body).append(h('pre', { class: 'pl-sum', text: String(res.text || '').trim() || 'Sin resumen.' }));
  } catch (err) {
    clear(body).append(h('p', { class: 'inline-warn' }, icon('warn'), h('span', { text: err.message })));
  }
  return box;
}

/** What the phone may do in this project instead of the form: say where it is allowed, and with which order. */
export const ALLOW_ORDER = 'orq perfil cambiar pleno.phone_on true --por "<motivo>"';

export function openPlenoClosed(p) {
  const extending = !!(p && p.active);
  return sheet({ title: extending ? 'Alargar el poder pleno' : 'Encender el poder pleno', content: h('div', { class: 'pl-form pl-closed' },
    h('p', { class: 'confirm-t', text: 'Este proyecto no deja encender ni alargar el poder pleno desde el teléfono. Viene apagado así.' }),
    h('p', { text: 'Para permitirlo, en el ordenador, en la carpeta del proyecto:' }),
    h('pre', { class: 'pl-cmd', text: ALLOW_ORDER }),
    h('p', { class: 'quiet', text: 'Solo tú puedes cambiarlo: el Maestro no, ni con el poder pleno. También puedes encenderlo allí con orq piloto pleno. Apagarlo y leer su resumen se puede siempre desde aquí.' })) });
}

/** The fewest whole hours that do not bring the end closer: extending counts from now. 1 when it is off. */
export function minHours(p, now = Date.now() / 1000, max = 24) {
  if (!p || !p.active) return 1;
  const left = Number(p.until) - now;
  if (!(left > 0)) return 1;
  return Math.min(max, Math.max(1, Math.ceil((left - 60) / 3600)));
}

/** Whether the form may be sent: whole hours in range (never fewer than are left, when extending), and a goal when
 *  it is switched on (not to extend). */
export function formProblem(hours, goal, extending, max = 24, least = 1) {
  if (!Number.isInteger(hours) || hours < 1 || hours > max) return `Las horas van de 1 a ${max}.`;
  if (extending && hours < least) return `Eso lo acortaría: alargar cuenta desde ahora. Elige ${least} h o más, o apágalo si quieres que acabe antes.`;
  if (!extending && !String(goal || '').trim()) return 'Escribe el objetivo: es lo que el Maestro tiene que conseguir.';
  if (String(goal || '').length > GOAL_MAX) return `El objetivo cabe en ${GOAL_MAX} caracteres.`;
  return '';
}

/** An order that needs the fingerprint first: `net.presence()` (door.js), and only if it was given, the order. A
 *  client that cannot ask for it sends nothing. Its errors are the fingerprint's or the order's, as they come. */
export async function afterFingerprint(net, order) {
  if (!net || typeof net.presence !== 'function') throw new Error('Este cliente no sabe pedir la huella: actualiza la app.');
  await net.presence();
  return net.order(order);
}

/** The form: hours and goal, then the fingerprint, then the order. Extending keeps the goal unless one is written. */
export function openPlenoForm(ctx, p) {
  const extending = !!(p && p.active);
  const max = Number(p && p.max_hours) || 24;
  const least = minHours(p, Date.now() / 1000, max);
  let hours = extending ? Math.min(max, Math.max(4, least)) : 8;
  let busy = false;
  const value = h('span', { class: 'set-v pl-hv' });
  const range = h('input', { type: 'range', class: 'set-range', min: String(least), max: String(max), step: '1', 'aria-label': 'Horas del poder pleno' });
  const chips = h('div', { class: 'pl-quick', role: 'group', 'aria-label': 'Horas' });
  const goal = h('textarea', { class: 'field', rows: 3, maxLength: GOAL_MAX, 'aria-label': 'Objetivo',
    placeholder: extending ? 'Sin cambios: sigue con el mismo objetivo' : 'Qué tiene que conseguir. Por ejemplo: integrar la fase 2 y publicarla' });
  const mic = micButton(goal);
  const said = h('p', { class: 'pl-err', role: 'alert' });
  const go = button(extending ? 'Poner la huella y alargar' : 'Poner la huella y encender', { kind: 'primary', iconName: 'finger', onClick: () => send() });
  const paint = () => {
    range.value = String(hours);
    setText(value, hours === 1 ? '1 hora' : `${hours} horas`);
    for (const chip of chips.childNodes) chip.classList.toggle('on', Number(chip.dataset.h) === hours);
    const wrong = formProblem(hours, goal.value, extending, max, least);
    go.disabled = busy || !!wrong || !canOrder();
  };
  for (const n of QUICK.filter((x) => x <= max && x >= least)) {
    chips.append(h('button', { type: 'button', class: 'chip-btn', data: { h: n }, text: `${n} h`, on: { click: () => { hours = n; paint(); } } }));
  }
  range.addEventListener('input', () => { hours = Number(range.value); paint(); });
  goal.addEventListener('input', paint);

  const content = h('div', { class: 'pl-form' },
    h('p', { class: 'confirm-t', text: extending
      ? `Alargar cuenta desde ahora: el plazo nuevo empieza en este momento y no se suma a lo que queda. Ahora acaba a las ${fmtWhen(p.until)}, así que se puede alargar con ${least} h o más.`
      : 'Hasta que acabe el plazo (o lo apagues), el Maestro puede con orq lo que puedes tú, menos encenderlo o alargarlo.' }),
    h('label', { class: 'field-l', text: 'Cuántas horas' }),
    chips,
    h('div', { class: 'set-range-w' }, range, value),
    h('label', { class: 'field-l', text: extending ? 'Objetivo (opcional)' : 'Objetivo' }),
    extending && p.objective ? h('p', { class: 'pl-now', text: '«' + p.objective + '»' }) : null,
    mic ? h('div', { class: 'field-mic' }, goal, mic) : goal,
    h('p', { class: 'pl-finger' }, icon('finger'), h('span', { text: 'Antes de mandarlo, el teléfono te pide la huella o el bloqueo de pantalla. Lo comprueba este teléfono: es una salvaguarda contra un toque sin querer o un teléfono desbloqueado en otras manos, no una firma que vea el ordenador.' })),
    said,
    h('div', { class: 'confirm-a' }, button('Ahora no', { onClick: () => box.close() }), go));
  const box = sheet({ title: extending ? 'Alargar el poder pleno' : 'Encender el poder pleno', content, onClose: () => { if (mic) mic.dispose(); } });

  async function send() {
    const wrong = formProblem(hours, goal.value, extending, max, least);
    if (wrong || busy) {
      setText(said, wrong);
      return;
    }
    busy = true;
    paint();
    setText(said, '');
    try {
      const order = { op: 'pleno.on', hours };
      const text = goal.value.trim();
      if (text) order.objective = text;
      const res = await afterFingerprint(ctx.net, order);
      keep(res.pleno);
      box.close();
      toast(res.text || 'Poder pleno encendido.', { kind: 'ok', ms: 7000 });
    } catch (err) {
      busy = false;
      paint();
      setText(said, (err && err.message) || 'No se confirmó la huella: no se mandó nada.');
    }
  }
  paint();
  return box;
}
