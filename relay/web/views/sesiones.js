// Sesiones: which PCs and projects have `orq rc`, which are online, and switching between them.
// Then what the open session works at a time and spends (Esta sesión: `limits.set`).
// Also what belongs to this phone: notices, reading replies aloud, the theme, forgetting the device.

import { h, icon, clear, fmtAgo, fmtWhen, setText } from '../dom.js';
import { S, canOrder } from '../state.js';
import { prefs, applyTheme, READ_SIZES, MOTIONS, noticeSeconds } from '../prefs.js';
import { button, sectionTitle, confirm, toast, emptyState, wakeButton } from '../ui.js';
import * as native from '../native.js';
import { forgetSession } from '../keys.js';
import { openGuide } from '../guia.js';
import { openProjects } from './proyectos.js';

function toggle(label, sub, on, onChange, disabled = false) {
  const input = h('input', { type: 'checkbox', class: 'switch-in', checked: !!on, disabled, 'aria-label': label });
  input.addEventListener('change', () => onChange(input.checked, input));
  return h('label', { class: 'set-row' }, h('span', { class: 'set-t' }, h('b', { text: label }), sub ? h('span', { text: sub }) : null),
    h('span', { class: 'switch' }, input, h('i')));
}

export function mount(root, ctx) {
  const sessionsBox = h('div');
  const limitsBox = h('div', { 'data-section': 'esta-sesion' });
  const phoneBox = h('div');
  root.append(h('div', { class: 'sessions' }, sessionsBox, limitsBox, phoneBox));
  let pushState = 'checking';
  let alive = true;
  let limitsDrawn = '';

  function renderSessions() {
    clear(sessionsBox);
    sessionsBox.append(sectionTitle('Sesiones', S.sessions.length ? String(S.sessions.length) : ''));
    if (!S.sessions.length) {
      sessionsBox.append(emptyState('devices', 'Ninguna sesión todavía', 'En el ordenador, abre orq rc home: es la sesión Inicio, desde la que abres cualquier proyecto. Con orq rc wake on se abre sola al encenderlo.'));
      return;
    }
    // Inicio (orq rc home) goes last: it is where the others are opened from, not a project
    const sorted = S.sessions.slice().sort((a, b) => Number(!!a.home) - Number(!!b.home) || Number(!!b.online) - Number(!!a.online) || (b.seen || 0) - (a.seen || 0));
    sessionsBox.append(h('div', { class: 'stack' }, sorted.map((x) => {
      const current = x.sid === S.sid;
      const own = x.home ? 'Inicio' : (x.project || 'proyecto');
      const row = h('button', {
        type: 'button', class: 'sess' + (current ? ' on' : '') + (x.online ? ' online' : ''), 'aria-pressed': current ? 'true' : 'false',
        on: { click: () => { if (!current) ctx.switchSession(x.sid); } },
      },
      h('span', { class: 'sess-dot' }),
      h('span', { class: 'sess-t' },
        h('b', { text: x.title || own }),
        // a session the person named still says which project it is
        h('span', { text: [x.title ? own : '', x.name || x.pc || ''].filter(Boolean).join(' · ') }),
        h('span', { class: 'sess-w', text: x.online ? `en línea${x.since ? ' desde ' + fmtWhen(x.since) : ''}` : `sin conexión${x.seen ? ' · visto ' + fmtAgo(x.seen) : ''}` })),
      current ? h('span', { class: 'tag ok', text: 'abierta' }) : icon('chevron'));
      // an offline session can be taken out of the list (the relay forgets it; the computer keeps it all)
      if (!x.online) {
        return h('div', { class: 'sess-row' }, row,
          h('button', { type: 'button', class: 'sess-edit', 'aria-label': `Quitar «${x.title || own}» de la lista`, title: 'Quitar de la lista',
            on: { click: () => forget(x, own) } }, icon('close')));
      }
      // the name is changed, and the session closed, in the session that is open: the order goes to its computer
      if (!current) return row;
      return h('div', { class: 'sess-row' }, row,
        h('button', { type: 'button', class: 'sess-edit', 'aria-label': 'Cambiar el nombre de esta sesión', disabled: !canOrder(), on: { click: () => rename(x, own) } }, icon('edit')),
        h('button', { type: 'button', class: 'sess-edit', 'aria-label': 'Cerrar esta sesión en el ordenador', title: 'Cerrar', disabled: !canOrder(),
          on: { click: () => closeSession(x, own) } }, icon('power')));
    })));
    if (S.sessions.some((x) => x.online)) {
      sessionsBox.append(h('div', { class: 'wake-row' }, button('Abrir un proyecto', { kind: 'small', iconName: 'plus', onClick: () => openProjects(ctx) }),
        h('p', { class: 'wake-s', text: 'Cualquier proyecto del ordenador, o uno nuevo: orq rc se abre en él y aparece en esta lista.' })));
    }
    // with every session of the computer offline, it may be off: the relay can switch it on
    const power = S.sessions.some((x) => x.online) ? null : wakeButton(ctx, S, '');
    if (power) sessionsBox.append(h('div', { class: 'wake-row' }, power,
      h('p', { class: 'wake-s', text: 'Manda la señal de encendido por la red de casa. Al arrancar Windows, orq rc se abre solo.' })));
  }

  async function forget(x, own) {
    const ok = await confirm({
      title: `Quitar «${x.title || own}» de la lista`,
      text: 'Deja de salir aquí. En el ordenador no se borra nada: sus conversaciones y sus tickets siguen allí, y si vuelves a abrir orq en esa carpeta, reaparece.',
      confirmLabel: 'Quitar de la lista',
    });
    if (!ok) return;
    try {
      await ctx.net.forget(x.sid);
      await forgetSession(x.sid);
      toast(`«${x.title || own}» ya no sale en la lista.`, { kind: 'ok' });
    } catch (err) {
      toast(err.message, { kind: 'error' });
    }
  }

  async function closeSession(x, own) {
    const ok = await confirm({
      title: `Cerrar «${x.title || own}»`,
      text: x.home
        ? 'Inicio es la sesión desde la que abres los proyectos desde el teléfono: sin ella, hasta que el ordenador la vuelva a abrir, solo podrás encenderlo.'
        : 'orq se cierra en ese proyecto del ordenador, como con orq rc stop. Sigue en la lista como sin conexión y se vuelve a abrir desde «Abrir un proyecto».',
      detail: 'Los agentes que trabajan se detienen; sus tickets siguen al reabrirla.',
      confirmLabel: 'Cerrar la sesión',
      danger: !!x.home,
    });
    if (!ok) return;
    try {
      const res = await ctx.net.order({ op: 'session.close' });
      toast(res.text || 'Se cierra.', { kind: 'ok' });
    } catch (err) {
      toast(err.message, { kind: 'error' });
    }
  }

  async function rename(x, own) {
    const got = await confirm({
      title: 'Nombre de la sesión',
      text: `Así se verá en esta lista y arriba, en todos tus teléfonos. Déjalo vacío para volver a «${own}».`,
      confirmLabel: 'Guardar',
      input: { label: 'Nombre', placeholder: own, value: x.title || '', single: true, max: 60 },
    });
    if (!got) return;
    try {
      const res = await ctx.net.order({ op: 'session.rename', name: String(got.value || '').trim() });
      const title = typeof res.title === 'string' ? res.title : '';
      x.title = title;
      if (S.project) S.project.title = title;
      toast(res.text || 'Nombre guardado.', { kind: 'ok' });
      if (alive) {
        renderSessions();
        renderLimits();
      }
      ctx.setTitle('Sesiones', title || (S.project && S.project.name) || '');
    } catch (err) {
      toast(err.message, { kind: 'error' });
    }
  }

  /** A slider under its text, as «Avisos con la app abierta»; `send` is called when the finger lets go. */
  function slider({ label, aria, help, min, max, step, value, say, send }) {
    const shown = h('span', { class: 'set-v', text: say(value) });
    const sub = h('span', { text: help(value) });
    const range = h('input', { type: 'range', class: 'set-range', 'aria-label': aria, disabled: !canOrder() });
    range.min = String(min);
    range.max = String(max);
    range.step = String(step);
    range.value = String(value);
    range.addEventListener('input', () => {
      setText(shown, say(Number(range.value)));
      setText(sub, help(Number(range.value)));
    });
    range.addEventListener('change', async () => {
      const chosen = Number(range.value);
      range.disabled = true;
      try {
        const res = await send(chosen);
        toast(res.text || 'Hecho.', { kind: 'ok' });
      } catch (err) {
        range.value = String(value);
        setText(shown, say(value));
        setText(sub, help(value));
        toast(err.message, { kind: 'error' });
      }
      range.disabled = !canOrder();
    });
    return h('div', { class: 'set-row set-col' }, h('span', { class: 'set-t' }, h('b', { text: label }), sub),
      h('span', { class: 'set-range-w' }, range, shown));
  }

  // What the open session works at a time and how far it spends each quota. A computer whose orq predates it
  // sends no `auto.limits`: nothing is shown. Only the engines that computer has come (bridge._limits).
  function renderLimits(force = false) {
    const lim = S.auto && S.auto.limits;
    const ok = !!(lim && Number.isInteger(lim.agents) && Array.isArray(lim.engines));
    const here = S.sessions.find((x) => x.sid === S.sid);
    const name = (S.project && (S.project.title || S.project.name)) || (here && (here.title || here.project)) || '';
    const sig = ok ? JSON.stringify([lim, canOrder(), name]) : '';
    if (!force && sig === limitsDrawn) return;
    limitsDrawn = sig;
    clear(limitsBox);
    if (!ok) return;
    const pct = (v) => Math.round(v * 100);
    const card = h('div', { class: 'card set' },
      slider({
        label: 'Agentes a la vez por laboratorio', aria: 'Agentes a la vez por laboratorio', min: 1, max: 8, step: 1, value: lim.agents,
        say: (v) => `${v} agente${v === 1 ? '' : 's'}`,
        help: () => 'Más agentes terminan antes, pero gastan la cuota más rápido.',
        send: (v) => ctx.net.order({ op: 'limits.set', agents: v }),
      }),
      lim.engines.filter((e) => e && e.id && typeof e.stop === 'number').map((e) => slider({
        label: e.name || e.id, aria: `Hasta qué parte de su cuota: ${e.name || e.id}`, min: 50, max: 100, step: 5, value: pct(e.stop),
        say: (v) => `${v} %`,
        help: (v) => 'Hasta qué parte de su cuota. ' + (v >= 100 ? 'Sin límite: puede gastarla entera.' : `Al llegar al ${v} %, orq deja de darle trabajo nuevo.`),
        send: (v) => ctx.net.order({ op: 'limits.set', stop: { [e.id]: v / 100 } }),
      })));
    limitsBox.append(sectionTitle('Esta sesión', name), card);
  }

  async function refreshPush() {
    pushState = await ctx.push.state();
    if (alive) renderPhone();
  }

  /** How long a notice stays on screen with the app open: 0 (not shown) to 5 seconds. */
  function noticeTime() {
    const say = (v) => (v > 0 ? `${String(v).replace('.', ',')} s` : 'No se muestran');
    const value = noticeSeconds();
    const shown = h('span', { class: 'set-v', text: say(value) });
    const range = h('input', { type: 'range', class: 'set-range', 'aria-label': 'Duración de los avisos con la app abierta' });
    range.min = '0';
    range.max = '5';
    range.step = '0.5';
    range.value = String(value);
    range.addEventListener('input', () => setText(shown, say(Number(range.value))));
    range.addEventListener('change', () => prefs.set('noticeSeconds', Number(range.value)));
    return h('div', { class: 'set-row set-col' },
      h('span', { class: 'set-t' }, h('b', { text: 'Avisos con la app abierta' }), h('span', { text: 'Cuánto se quedan en pantalla. En 0 no aparecen; los del teléfono siguen llegando.' })),
      h('span', { class: 'set-range-w' }, range, shown));
  }

  function renderPhone() {
    clear(phoneBox);
    const pushSub = {
      checking: 'Comprobando…',
      unsupported: 'Este navegador no admite avisos. En Android, instala la app desde el menú de Chrome.',
      denied: 'Los avisos están bloqueados para este sitio. Se cambian en los ajustes del navegador.',
      off: 'Un aviso cuando un ticket te espera o el Maestro pregunta algo. Por los servidores del navegador no pasa ni el título.',
      on: 'Activados en este teléfono.',
      demo: 'En la demostración no hay avisos de verdad.',
    }[pushState];
    const card = h('div', { class: 'card set' },
      toggle('Avisos', pushSub, pushState === 'on', async (checked, input) => {
        input.disabled = true;
        try {
          if (checked) await ctx.push.enable();
          else await ctx.push.disable();
          toast(checked ? 'Avisos activados.' : 'Avisos desactivados.', { kind: 'ok' });
        } catch (err) {
          toast(err.message, { kind: 'error' });
        }
        refreshPush();
      }, pushState === 'checking' || pushState === 'unsupported' || pushState === 'denied' || pushState === 'demo'),
      toggle('Leer las respuestas en voz alta', 'speechSynthesis' in window ? 'Lo que diga el Maestro, con la voz del teléfono.' : 'Este navegador no tiene voz.', prefs.get('speak'), (checked) => {
        prefs.set('speak', checked);
        if (checked) ctx.say('Leeré en voz alta lo que diga el Maestro.');
        else ctx.quiet();
      }, !('speechSynthesis' in window)),
      noticeTime(),
      h('div', { class: 'set-row' }, h('span', { class: 'set-t' }, h('b', { text: 'Tema' }), h('span', { text: 'Automático sigue al teléfono.' })),
        h('span', { class: 'seg', role: 'group', 'aria-label': 'Tema' }, [['auto', 'Auto'], ['dark', 'Oscuro'], ['light', 'Claro']].map(([value, label]) => h('button', {
          type: 'button', class: 'seg-b' + (prefs.get('theme') === value ? ' on' : ''), text: label, 'aria-pressed': prefs.get('theme') === value ? 'true' : 'false',
          on: { click: () => { prefs.set('theme', value); applyTheme(); renderPhone(); } },
        })))),
      h('div', { class: 'set-row' }, h('span', { class: 'set-t' }, h('b', { text: 'Texto para leer' }), h('span', { text: 'Respuestas del Maestro, informes y revisiones.' })),
        h('span', { class: 'seg', role: 'group', 'aria-label': 'Tamaño del texto' }, READ_SIZES.map(([value, label]) => h('button', {
          type: 'button', class: 'seg-b' + (Number(prefs.get('read')) === value ? ' on' : ''), text: label, 'aria-pressed': Number(prefs.get('read')) === value ? 'true' : 'false',
          on: { click: () => { prefs.set('read', value); applyTheme(); renderPhone(); } },
        })))),
      h('div', { class: 'set-row' }, h('span', { class: 'set-t' }, h('b', { text: 'Animación' }),
        h('span', { text: 'Auto: fluida en el ordenador y con el teléfono cargando; con batería, ahorra.' })),
        h('span', { class: 'seg', role: 'group', 'aria-label': 'Animación' }, MOTIONS.map(([value, label]) => h('button', {
          type: 'button', class: 'seg-b' + ((prefs.get('motion') || 'auto') === value ? ' on' : ''), text: label,
          'aria-pressed': (prefs.get('motion') || 'auto') === value ? 'true' : 'false',
          on: { click: () => { prefs.set('motion', value); renderPhone(); } },
        })))));
    // the Android app forbids screenshots of itself unless the person allows them here (to send a picture of an error)
    const capture = native.present ? native.captureOn() : null;
    if (capture !== null) {
      card.append(toggle('Permitir capturas de pantalla',
        capture ? 'Puedes hacer capturas y grabar la pantalla de la app. Apágalo cuando termines: cualquier app que grabe la pantalla vería tus sesiones.'
          : 'Apagado: las capturas y grabaciones de la app salen en negro, y la lista de apps recientes no la enseña.',
        capture, (checked) => {
          native.capture(checked);
          toast(checked ? 'Capturas permitidas en este teléfono.' : 'Capturas bloqueadas otra vez.', { kind: 'ok' });
          setTimeout(() => { if (alive) renderPhone(); }, 150);
        }));
    }
    if (ctx.canInstall()) {
      card.append(h('div', { class: 'set-row' }, h('span', { class: 'set-t' }, h('b', { text: 'Instalar la app' }), h('span', { text: 'Queda en la pantalla de inicio y abre a pantalla completa.' })),
        button('Instalar', { kind: 'small', iconName: 'download', onClick: () => ctx.install() })));
    }
    // the Android app: offered to a browser, and to the app itself when the relay has a newer one
    const mine = native.present ? native.info() : null;
    if (S.app && !mine && /Android/i.test(navigator.userAgent || '')) {
      card.append(h('div', { class: 'set-row' }, h('span', { class: 'set-t' }, h('b', { text: 'App para Android' }),
        h('span', { text: `Versión ${S.app.name}. Sus claves y su programa van dentro de la app; después hay que emparejarla con un código nuevo.` })),
      h('a', { class: 'btn small', href: 'app/orq.apk' }, icon('download'), h('span', { text: 'Descargar' }))));
    } else if (S.app && mine && S.app.code > Number(mine.code)) {
      card.append(h('div', { class: 'set-row' }, h('span', { class: 'set-t' }, h('b', { text: 'Hay una versión nueva de la app' }),
        h('span', { text: `Tienes la ${mine.name}; el relé reparte la ${S.app.name}.` })),
      button('Actualizar', { kind: 'small', iconName: 'download', onClick: () => native.open('/app/orq.apk') })));
    }
    card.append(h('div', { class: 'set-row' }, h('span', { class: 'set-t' }, h('b', { text: 'Seguridad' }),
      h('span', { text: (S.demo ? 'Demostración. ' : '') + 'Todo viaja cifrado de extremo a extremo: el relé no puede leerlo. '
        + (S.doorOn ? 'Para entrar hace falta tu huella o el bloqueo del teléfono.' : 'El relé no pide huella para entrar.')
        + (mine ? ` App ${mine.name}.` : '') }))));
    card.append(h('div', { class: 'set-row' }, h('span', { class: 'set-t' }, h('b', { text: 'Cómo se usa' }),
      h('span', { text: 'Una guía corta, con escenas: vincular, abrir un proyecto, hablar con el Maestro, decidir, cuotas y avisos.' })),
    button('Ver la guía', { kind: 'small', iconName: 'info', onClick: () => openGuide() })));
    phoneBox.append(sectionTitle('Este teléfono'), card);

    phoneBox.append(h('div', { class: 'card set' },
      h('div', { class: 'set-row' }, h('span', { class: 'set-t' }, h('b', { text: 'Dispositivo' }),
        h('span', null, h('code', { text: S.dev || '—' }), S.demo ? ' · demostración' : ` · relé ${location.host}`))),
      h('div', { class: 'set-row' }, h('span', { class: 'set-t' }, h('b', { text: 'Olvidar este dispositivo' }),
        h('span', { text: 'Borra la clave de este teléfono. Para volver a usarlo hay que emparejarlo otra vez.' })),
      button('Olvidar', {
        kind: 'small danger-soft', iconName: 'trash', onClick: async () => {
          const ok = await confirm({
            title: 'Olvidar este dispositivo',
            text: 'Se borran de este teléfono la clave, la última foto guardada y los avisos.',
            detail: 'En el ordenador seguirá en la lista hasta que lo quites con orq rc devices.',
            confirmLabel: 'Olvidar',
            danger: true,
          });
          if (ok) ctx.forget();
        },
      }))));
    phoneBox.append(h('p', { class: 'about' }, 'orq · control remoto · protocolo 2', h('br'),
      'Lo que ves lo escriben agentes de IA: orq nunca lo interpreta como código.'));
  }

  renderSessions();
  renderLimits(true);
  renderPhone();
  refreshPush();

  return {
    update(keys) {
      if (keys.has('sessions') || keys.has('sid') || keys.has('presence')) renderSessions();
      // only when the values (or whether orders can go) change: a slider is not redrawn under the finger
      if (keys.has('auto') || keys.has('snapshot') || keys.has('sid') || keys.has('sessions') || keys.has('presence') || keys.has('phase') || keys.has('link')) renderLimits();
      if (keys.has('phase') || keys.has('install')) renderPhone();
    },
    unmount() {
      alive = false;
    },
  };
}
