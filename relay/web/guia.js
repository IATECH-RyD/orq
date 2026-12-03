// The guide: how orq is used from the phone, in cards that pass one after another. Each card plays a
// short scene on a loop, drawn with the same pieces the app uses (the nova, the pills, the key of the
// space view), with a label on what each thing is. Nothing is a video file: everything here is DOM and
// CSS, so it travels inside the app and the relay's CSP needs no exception.
//
// With reduced motion the scenes stand still on their last frame: every animated piece is drawn, at
// rest, as the scene ends.
//
// It opens over whatever is on screen (a session, or the screen that asks to pair), so it works before
// the phone is paired and in the demo. `openGuide()` opens it; `offerGuide()` opens it once, the first
// time the app runs on this phone.

import { h, icon, nova, wordmark, s } from './dom.js';
import { prefs } from './prefs.js';

// -- small pieces ----------------------------------------------------------------

/** Text with `code` between backticks, as text nodes and <code>: nothing is parsed as HTML. */
function rich(text) {
  return String(text).split('`').map((part, i) => (i % 2 ? h('code', { class: 'gd-code', text: part }) : part));
}

/** A step of the scene: shown from its moment (1..6) to the end of the loop. */
const at = (n, el) => {
  el.classList.add('gd-a', 'gd-a' + n);
  return el;
};

/** A label that says what the scene is showing; the labels of a scene stack under it as they come. */
const note = (n, text) => at(n, h('span', { class: 'gd-note' }, h('i'), text));

const pill = (cls, text) => h('span', { class: 'pill ' + cls }, h('i', { class: 'dot' }), h('span', { class: 'pill-t', text }));

/** A command being typed: the width grows letter by letter. */
const typed = (n, text) => at(n, h('span', { class: 'gd-typed', text, vars: { '--n': String(text.length) } }));

function term(lines) {
  return h('div', { class: 'gd-term' },
    h('div', { class: 'gd-term-bar' }, h('i'), h('i'), h('i'), h('span', { text: 'Terminal · tu PC' })),
    h('div', { class: 'gd-term-b' }, lines));
}

const prompt = (n, text) => h('div', { class: 'gd-line' }, h('span', { class: 'gd-ps', text: '>' }), typed(n, text));
const out = (n, text, cls = '') => at(n, h('div', { class: 'gd-out ' + cls, text }));

function phone(...kids) {
  return h('div', { class: 'gd-phone' }, h('div', { class: 'gd-notch' }), h('div', { class: 'gd-screen' }, kids));
}

/** The app's own screen, alone, as wide as the scene lets it be. */
function screen(title, ...kids) {
  return h('div', { class: 'gd-solo' }, h('div', { class: 'gd-solo-h' }, h('span', { class: 'eyebrow', text: title })), h('div', { class: 'gd-solo-b' }, kids));
}

/** A QR-looking block, drawn from a fixed pattern. Decorative: it encodes nothing. */
function fakeQr() {
  const size = 17;
  const cells = [];
  let seed = 7;
  const finder = (x, y) => [[0, 0], [size - 7, 0], [0, size - 7]].some(([fx, fy]) => x >= fx && x < fx + 7 && y >= fy && y < fy + 7);
  for (let y = 0; y < size; y++) {
    for (let x = 0; x < size; x++) {
      if (finder(x, y)) {
        const [fx, fy] = x < 7 && y < 7 ? [0, 0] : x >= size - 7 ? [size - 7, 0] : [0, size - 7];
        const dx = x - fx;
        const dy = y - fy;
        const ring = dx === 0 || dy === 0 || dx === 6 || dy === 6;
        const core = dx >= 2 && dx <= 4 && dy >= 2 && dy <= 4;
        if (ring || core) cells.push(s('rect', { x: String(x), y: String(y), width: '1', height: '1' }));
        continue;
      }
      seed = (seed * 1103515245 + 12345) % 2147483648;
      if (seed % 7 < 3) cells.push(s('rect', { x: String(x), y: String(y), width: '1', height: '1' }));
    }
  }
  return s('svg', { class: 'gd-qr', viewBox: `-1 -1 ${size + 2} ${size + 2}`, 'aria-hidden': 'true' }, s('rect', { class: 'gd-qr-bg', x: '-1', y: '-1', width: String(size + 2), height: String(size + 2) }), cells);
}

// -- the scenes --------------------------------------------------------------------

function sceneWhat() {
  const node = (cls, iconName, title, sub) => h('div', { class: 'gd-node ' + cls }, h('span', { class: 'gd-node-i' }, iconName ? icon(iconName) : nova('md still')), h('b', { text: title }), h('span', { text: sub }));
  const wire = (cls) => h('div', { class: 'gd-wire ' + cls }, h('i', { class: 'gd-pkt' }), h('i', { class: 'gd-pkt back' }));
  return h('div', { class: 'gd-sc gd-what' },
    h('div', { class: 'gd-chain' },
      at(1, node('pc', 'devices', 'Tu PC', 'Maestro, agentes, código')),
      at(2, wire('w1')),
      at(2, node('relay', '', 'Relé', 'reparte sobres cerrados')),
      at(3, wire('w2')),
      at(3, node('ph', 'chat', 'Teléfono', 'ves y decides'))),
    note(4, 'Cifrado de extremo a extremo: el relé no puede leer ni dar órdenes'),
    note(5, 'En el PC no se abre ningún puerto'));
}

function scenePair() {
  return h('div', { class: 'gd-sc gd-pair' },
    term([prompt(1, 'orq rc pair --name "Mi móvil"'), at(2, h('div', { class: 'gd-qr-box' }, fakeQr(), h('span', { text: 'vale una vez · 10 min' })))]),
    phone(
      at(3, h('div', { class: 'gd-scan' }, h('i', { class: 'gd-scan-l' }), h('span', { text: 'Cámara' }))),
      at(4, h('div', { class: 'gd-ask' }, h('b', { text: 'Emparejar este teléfono' }), h('span', { class: 'gd-btn primary' }, icon('download'), h('span', { text: 'Abrir en la app' })))),
      at(5, h('div', { class: 'gd-door' }, h('span', { class: 'gd-finger' }, icon('finger')), h('span', { text: 'Entra con tu huella' })))),
    note(2, 'El QR sale en la terminal'),
    note(5, 'Una llave en el hardware del teléfono'));
}

function sceneStart() {
  const row = (n, project, pc, cls, when) => at(n, h('div', { class: 'gd-sess ' + cls }, h('i', { class: 'gd-sess-d' }), h('span', { class: 'gd-sess-t' }, h('b', { text: project }), h('span', { text: pc + ' · ' + when }))));
  const item = (n, name, sub, cls = '') => at(n, h('div', { class: 'gd-pj ' + cls }, icon(cls ? 'plus' : 'box'), h('span', { class: 'gd-sess-t' }, h('b', { text: name }), h('span', { text: sub }))));
  return h('div', { class: 'gd-sc gd-start' },
    term([prompt(1, 'orq rc wake on'), out(2, '● al iniciar Windows se abre «Inicio»', 'ok')]),
    phone(
      h('div', { class: 'gd-sh' }, h('span', { class: 'eyebrow', text: 'Sesiones' })),
      row(2, 'Inicio', 'Tu PC', 'on', 'en línea'),
      at(3, h('span', { class: 'gd-btn gd-open' }, icon('plus'), h('span', { text: 'Abrir un proyecto' }))),
      item(4, 'reservas', 'proyecto nuevo · git init', 'new'),
      row(5, 'reservas', 'Tu PC', 'on', 'en línea')),
    note(2, 'Inicio: la sesión que siempre está'),
    note(4, 'Eliges un proyecto o creas uno vacío'),
    note(5, 'Se abre orq rc en él y aparece aquí'));
}

function sceneSchema() {
  const card = (n, id, title, p, who) => at(n, h('div', { class: 'gd-tk' }, h('div', { class: 'gd-tk-top' }, h('span', { class: 'tk-id', text: id }), p), h('b', { text: title }), h('span', { class: 'gd-tk-who', text: who })));
  return h('div', { class: 'gd-sc gd-schema' },
    at(1, h('div', { class: 'gd-m' }, nova('sm still'), h('span', { class: 'gd-m-t' }, h('span', { class: 'eyebrow', text: 'Maestro' }), h('b', { text: 'claude:fable · high' })), pill('as-think', 'piensa'))),
    at(2, h('i', { class: 'gd-rail' })),
    h('div', { class: 'gd-tks' },
      card(2, 'T-012', 'Calendario de horas libres', pill('ts-live', 'AUTOR'), 'autor: Sonnet · revisa: Gemini'),
      card(3, 'T-014', 'Recordatorios por correo', pill('ts-wait', 'TE ESPERA'), 'aprobado por 2 revisores'),
      card(4, 'T-015', 'Ilustraciones de la portada', pill('ts-idle', 'EN COLA'), 'espera un hueco')),
    note(1, 'Quién manda, su modelo y qué hace'),
    note(5, 'Rosa: te necesita a ti'));
}

function sceneSpace() {
  const planet = (cls, n) => at(n, h('div', { class: 'gd-orb ' + cls }, h('i', { class: 'gd-x' }, h('i', { class: 'gd-y' }, h('i', { class: 'gd-body' })))));
  const lg = (mark, label, n) => h('span', { class: 'lg' }, h('i', { class: 'lg-m ' + mark }), label, h('b', { text: String(n) }));
  return h('div', { class: 'gd-sc gd-space' },
    h('div', { class: 'gd-sky' },
      h('i', { class: 'gd-ring r1' }), h('i', { class: 'gd-ring r2' }), h('i', { class: 'gd-ring r3' }),
      h('div', { class: 'gd-sun' }, nova('md still')),
      planet('o1 live', 1), planet('o2 wait', 2), planet('o3 idle', 3),
      at(3, h('i', { class: 'gd-belt' })),
      at(4, h('i', { class: 'gd-comet' }))),
    at(1, h('div', { class: 'legend gd-legend' }, lg('live', 'En marcha', 1), lg('wait', 'Te esperan', 1), lg('comet', 'Preguntas', 1), lg('idle', 'En cola', 1), lg('done', 'Cerrados', 6), lg('moon', 'Agentes', 3))),
    at(5, h('div', { class: 'gd-peek' }, h('span', { class: 'gd-tap' }), h('span', { class: 'tk-id', text: 'T-014' }), pill('ts-wait', 'TE ESPERA'), h('b', { text: 'Recordatorios por correo' }))));
}

function sceneTalk() {
  return h('div', { class: 'gd-sc gd-talk' },
    screen('Conversación',
      at(1, h('div', { class: 'gd-bub me' }, 'Haz un ticket para que se pueda cancelar una reserva.')),
      at(2, h('div', { class: 'gd-bub maestro' }, h('span', { class: 'eyebrow', text: 'Maestro' }), 'Creo T-016 con Sonnet de autor y Gemini de revisor. ¿Lo lanzo?')),
      at(3, h('div', { class: 'gd-bub me' }, 'Sí, lánzalo.')),
      h('div', { class: 'gd-composer' }, at(4, h('span', { class: 'gd-draft', text: '¿qué le falta a T-012?' })), at(4, h('span', { class: 'gd-mic' }, icon('mic'))))),
    note(4, 'Dictas: el texto cae en la caja y tú lo envías'),
    note(2, 'Se habla normal, sin comandos'));
}

function sceneWait() {
  return h('div', { class: 'gd-sc gd-wait' },
    screen('Te esperan',
      at(1, h('div', { class: 'gd-q' }, h('div', { class: 'gd-tk-top' }, h('span', { class: 'tk-id', text: 'D-006' }), h('span', { class: 'tag bad', text: 'Pregunta del Maestro' })),
        h('b', { text: '¿Se cancela hasta 24 h antes o hasta 2 h?' }),
        h('span', { class: 'gd-opt on' }, '24 h', h('span', { class: 'tag ok', text: 'recomendada' })), h('span', { class: 'gd-opt', text: '2 h' }))),
      at(3, h('div', { class: 'gd-q' }, h('div', { class: 'gd-tk-top' }, h('span', { class: 'tk-id', text: 'T-014' }), pill('ts-wait', 'TE ESPERA')),
        h('b', { text: 'Recordatorios por correo' }),
        h('div', { class: 'gd-acts' }, at(4, h('span', { class: 'gd-btn primary' }, icon('merge'), h('span', { text: 'Integrar' }))), h('span', { class: 'gd-btn' }, icon('check'), h('span', { text: 'Aprobar' })), h('span', { class: 'gd-btn' }, icon('undo'), h('span', { text: 'Devolver' })))))),
    note(2, 'Respondes con una opción o con tus palabras'),
    note(5, 'Integrar: un commit en la rama del proyecto, sin push'));
}

function sceneQuota() {
  return h('div', { class: 'gd-sc gd-quota' },
    screen('Cuotas',
      h('div', { class: 'gd-pool' }, h('b', { text: 'Anthropic · 5 h' }), h('div', { class: 'gd-meter' }, h('i', { class: 'gd-fill' }), h('i', { class: 'gd-stop' }))),
      at(3, h('div', { class: 'gd-held' }, pill('as-quota', 'pausa por cuota'), h('span', { text: 'T-012 · vuelve a las 12:10' }))),
      at(4, h('div', { class: 'gd-sw' }, h('span', { text: 'Reanudar solo al volver la cuota' }), h('i', { class: 'gd-toggle on' }))),
      at(5, h('div', { class: 'gd-held ok' }, pill('ts-live', 'AUTOR'), h('span', { text: 'T-012 siguió donde iba' })))),
    note(1, 'Al 85 % no se lanza nada nuevo'),
    note(3, 'Lo cortado se guarda; no cuenta como fallo'));
}

function sceneNotices() {
  const n = (k, iconName, title, text) => at(k, h('div', { class: 'gd-ntf' }, h('span', { class: 'gd-ntf-i' }, icon(iconName)), h('span', { class: 'gd-ntf-t' }, h('b', { text: title }), h('span', { text }))));
  return h('div', { class: 'gd-sc gd-notices' },
    screen('Pantalla de bloqueo',
      h('div', { class: 'gd-clock', text: '12:10' }),
      n(1, 'wait', 'Cuota agotada', 'Anthropic vuelve a las 12:10 · T-012 en pausa'),
      n(2, 'refresh', 'Cuota disponible', 'Se reanudó T-012'),
      n(3, 'info', 'Pregunta del Maestro', '¿Se cancela hasta 24 h antes o hasta 2 h?'),
      n(4, 'inbox', 'T-014 te espera', 'Pasó sus revisiones'),
      n(5, 'check', 'Terminó T-009', 'El informe está listo')),
    note(6, 'Tocar un aviso abre lo que dice'));
}

function sceneEnd() {
  return h('div', { class: 'gd-sc gd-end' },
    h('div', { class: 'gd-end-m' }, nova('huge still')),
    at(2, h('div', { class: 'gd-end-w' }, wordmark())));
}

// -- the cards ------------------------------------------------------------------------

const CARDS = [
  {
    eyebrow: 'Qué es', title: 'Tu PC trabaja; el teléfono lo maneja', scene: sceneWhat,
    text: 'orq corre en tu ordenador: ahí están el Maestro, los tickets, los agentes y el código. El teléfono es una ventana a esa sesión, para ver lo que pasa y dar órdenes.',
    points: ['Los dos se conectan a un relé: un servidor pequeño que montas tú. Todo va cifrado de extremo a extremo.',
      'Cada orden va firmada por tu teléfono, y el PC la comprueba.',
      'Un teléfono solo puede pedir una lista cerrada de cosas. Ninguna ejecuta un comando en tu PC.'],
  },
  {
    eyebrow: 'Primera vez', title: 'Vincula el teléfono con tu PC', scene: scenePair,
    text: 'Se hace una vez por teléfono.',
    points: ['En el ordenador: `orq rc pair --name "Mi móvil"`. Sale un código QR.',
      'Escanéalo con la cámara y elige «Abrir en la app». El código vale una sola vez y caduca a los 10 minutos.',
      'La primera vez la app pide tu huella: crea una llave que no se puede copiar. Cada entrada vale 12 horas.',
      '¿Perdiste el teléfono? `orq rc revoke "Mi móvil"` lo deja fuera en el acto.'],
  },
  {
    eyebrow: 'Empezar', title: 'Abre un proyecto desde el teléfono', scene: sceneStart,
    text: 'Una sesión es un proyecto abierto en el ordenador. La sesión «Inicio» está siempre: desde ella abres cualquier otro, o empiezas uno nuevo.',
    points: ['En el ordenador, una vez: `orq rc wake on`. Desde entonces, al iniciar Windows se abre sola la sesión Inicio (a mano: `orq rc home`).',
      'En «Sesiones» → «Abrir un proyecto» salen los proyectos de las carpetas que pongas en `[rc] projects`, en la configuración de orq.',
      '«Proyecto nuevo» crea una carpeta vacía con su repositorio git. Al abrirse, le cuentas al Maestro qué quieres construir.',
      'Varios proyectos a la vez, cada uno en su sesión: se cambia de uno a otro tocándolo en «Sesiones».',
      'Con el PC apagado, «Encender el ordenador» lo arranca por la red de casa (Wake-on-LAN en la BIOS, y por cable) y la sesión Inicio vuelve sola.'],
  },
  {
    eyebrow: 'Esquema', title: 'El Maestro arriba, los tickets debajo', scene: sceneSchema,
    text: 'El Maestro es el agente con el que hablas: reparte el trabajo en tickets. Cada ticket tiene un autor que lo hace y revisores que lo comprueban.',
    points: ['Cada tarjeta dice quién trabaja, con qué modelo y qué hace ahora.',
      'Cian: alguien trabaja. Rosa: te espera a ti, o falló. Gris: en cola o en pausa.',
      'Toca una tarjeta para ver el ticket entero: criterios, revisiones, historia y entregas.'],
  },
  {
    eyebrow: 'Espacio', title: 'La misma sesión, como un sistema', scene: sceneSpace,
    text: 'El Maestro es la estrella del centro; los tickets, planetas en órbita (cerca, los que avanzan; más lejos, los que esperan); los agentes, lunas del color de su laboratorio.',
    points: ['La leyenda de arriba dice qué es cada color y cuántos hay. El botón ⓘ la muestra u oculta.',
      'Los cometas son preguntas del Maestro. Los puntos del cinturón exterior, tickets cerrados.',
      'Arrastra para girar, pellizca para acercar y toca un cuerpo para abrir su tarjeta.',
      'Se cambia entre Esquema y Espacio con el botón de arriba.'],
  },
  {
    eyebrow: 'Conversación', title: 'Háblale al Maestro como a una persona', scene: sceneTalk,
    text: 'No hay comandos que aprender: le dices qué quieres y él crea los tickets, elige agentes o te pregunta.',
    points: ['«Investiga por qué fallan las pruebas de extremo a extremo y dime qué propones.»',
      '«Haz un ticket para que se pueda cancelar una reserva; que lo revise Gemini.»',
      '«¿Qué le falta a T-012?» · «Cuando T-014 pase las revisiones, intégralo.»',
      'El micrófono dicta (hasta 2 minutos). El texto cae en la caja y no se envía solo: léelo antes, sobre todo si nombra archivos o tickets.'],
  },
  {
    eyebrow: 'Te esperan', title: 'Lo que solo tú decides', scene: sceneWait,
    text: 'Aquí llega lo que necesita tu decisión. La pestaña muestra cuántas cosas hay.',
    points: ['Preguntas del Maestro, con sus opciones y la que recomienda.',
      'Tickets terminados: Integrar, Aprobar, Devolver con una nota o Cancelar.',
      'Integrar lleva lo aprobado a la rama del proyecto en un solo commit. Nunca hace push.'],
  },
  {
    eyebrow: 'Cuotas', title: 'Si se acaba la cuota, sigue solo', scene: sceneQuota,
    text: 'orq vigila cuánto llevas gastado de cada cuenta y no deja trabajos a medias.',
    points: ['Pasado el 85 % de una ventana no lanza trabajo nuevo en esa cuenta.',
      'Si un agente se corta por cuota, su ticket queda en pausa con todo lo hecho guardado.',
      'Cuando la cuota vuelve, lo reanuda solo, donde iba. Si se cortó el Maestro, le dice que siga.',
      'Se apaga en «Cuotas» o con `orq quota --resume off`. El PC tiene que seguir encendido durante la espera.'],
  },
  {
    eyebrow: 'Avisos', title: 'Te avisa aunque la app esté cerrada', scene: sceneNotices,
    text: 'Enciéndelos en «Sesiones» → «Avisos».',
    points: ['Cuota agotada (con la hora a la que vuelve) y cuota disponible, cuando se reanudó.',
      'Una pregunta del Maestro, un ticket que te espera, uno que falló o que terminó solo.',
      'Con el teléfono bloqueado solo dice «orq: algo te espera»; el detalle sale al desbloquear.',
      'En la app de Android, quítale a orq la optimización de batería para que no se duerma.'],
  },
  {
    eyebrow: 'Listo', title: 'Ya sabes lo esencial', scene: sceneEnd,
    text: 'Las cinco pestañas de abajo, en una línea cada una:',
    points: ['Esquema: qué pasa ahora, como tarjetas o como sistema.',
      'Conversación: lo que le pides al Maestro y lo que te contesta.',
      'Te esperan: lo que solo tú puedes decidir.',
      'Cuotas: cuánto queda de cada cuenta y qué está en pausa.',
      'Sesiones: tus proyectos (y abrir otro), este teléfono, los avisos, y esta guía cuando quieras volver a verla.'],
  },
];

// -- the overlay ----------------------------------------------------------------------

let openNow = null;

/** The scene in its frame, with its labels taken out into a strip at the bottom. */
function stage(scene) {
  const moment = (el) => Number((el.className.match(/gd-a(\d)/) || [0, 9])[1]);
  const notes = [...scene.querySelectorAll('.gd-note')].sort((x, y) => moment(x) - moment(y));
  const box = h('div', { class: 'gd-stage' + (notes.length ? ' has-notes' : ''), 'aria-hidden': 'true' }, scene);
  if (notes.length) box.append(h('div', { class: 'gd-notes' }, notes));
  return box;
}

/** Open the guide over the app. Resolves when it closes. */
export function openGuide(start = 0) {
  if (openNow) return openNow;
  const before = document.activeElement;
  let index = Math.max(0, Math.min(CARDS.length - 1, start));
  let resolveClose;
  openNow = new Promise((resolve) => { resolveClose = resolve; });

  const cards = CARDS.map((c, i) => h('section', { class: 'gd-card', 'aria-roledescription': 'tarjeta', 'aria-label': `${i + 1} de ${CARDS.length}: ${c.title}`, data: { i } },
    stage(c.scene()),
    h('div', { class: 'gd-copy' },
      h('span', { class: 'eyebrow gd-eyebrow', text: c.eyebrow }),
      h('h2', { class: 'gd-title', text: c.title }),
      h('p', { class: 'gd-text' }, rich(c.text)),
      c.points.length ? h('ul', { class: 'gd-points' }, c.points.map((p) => h('li', null, rich(p)))) : null)));
  const track = h('div', { class: 'gd-track' }, cards);
  const viewport = h('div', { class: 'gd-view' }, track);
  const dots = CARDS.map((c, i) => h('button', { type: 'button', class: 'gd-dot', 'aria-label': `Ir a ${i + 1}: ${c.eyebrow}`, on: { click: () => show(i) } }));
  const back = h('button', { type: 'button', class: 'btn small gd-back', on: { click: () => show(index - 1) } }, icon('back'), h('span', { text: 'Atrás' }));
  const nextLabel = h('span');
  const next = h('button', { type: 'button', class: 'btn small primary gd-next', on: { click: () => (index === CARDS.length - 1 ? close() : show(index + 1)) } }, nextLabel, icon('chevron'));
  const count = h('span', { class: 'gd-count' });
  const panel = h('div', { class: 'gd-panel', role: 'dialog', 'aria-modal': 'true', 'aria-label': 'Cómo se usa orq', tabIndex: -1 },
    h('header', { class: 'gd-head' },
      h('span', { class: 'gd-brand' }, nova('sm still'), h('span', { class: 'gd-brand-t' }, wordmark())),
      count,
      h('button', { type: 'button', class: 'icon-btn gd-x', 'aria-label': 'Cerrar la guía', on: { click: () => close() } }, icon('close'))),
    viewport,
    h('footer', { class: 'gd-foot' }, back, h('div', { class: 'gd-dots' }, dots), next));
  const root = h('div', { class: 'gd' }, panel);
  root.addEventListener('click', (event) => { if (event.target === root) close(); });

  function show(i, instant = false) {
    index = Math.max(0, Math.min(CARDS.length - 1, i));
    track.classList.toggle('instant', instant);
    track.style.transform = `translateX(${-index * 100}%)`;
    cards.forEach((card, k) => {
      card.classList.toggle('on', k === index);
      card.inert = k !== index;
    });
    dots.forEach((dot, k) => {
      dot.classList.toggle('on', k === index);
      dot.classList.toggle('seen', k < index);
      if (k === index) dot.setAttribute('aria-current', 'step');
      else dot.removeAttribute('aria-current');
    });
    back.disabled = index === 0;
    nextLabel.textContent = index === CARDS.length - 1 ? 'Empezar' : 'Siguiente';
    count.textContent = `${index + 1} / ${CARDS.length}`;
    cards[index].querySelector('.gd-copy').scrollTop = 0;
  }

  // a swipe: the track follows the finger, and a long enough drag passes the card
  let startX = 0;
  let startY = 0;
  let dx = 0;
  let dragging = false;
  let decided = false;
  viewport.addEventListener('pointerdown', (event) => {
    if (event.pointerType === 'mouse' && event.button !== 0) return;
    startX = event.clientX;
    startY = event.clientY;
    dx = 0;
    dragging = true;
    decided = false;
  });
  viewport.addEventListener('pointermove', (event) => {
    if (!dragging) return;
    const mx = event.clientX - startX;
    const my = event.clientY - startY;
    if (!decided) {
      if (Math.abs(mx) < 8 && Math.abs(my) < 8) return;
      decided = true;
      if (Math.abs(my) > Math.abs(mx)) {
        dragging = false;            // a vertical move scrolls the text
        return;
      }
      try {
        viewport.setPointerCapture(event.pointerId);
      } catch { /* the drag still works without it */ }
      track.classList.add('instant');
    }
    dx = mx;
    const edge = (index === 0 && dx > 0) || (index === CARDS.length - 1 && dx < 0) ? 0.3 : 1;
    track.style.transform = `translateX(calc(${-index * 100}% + ${dx * edge}px))`;
  });
  const end = () => {
    if (!dragging) return;
    dragging = false;
    if (!decided) return;
    const width = viewport.clientWidth || 1;
    const step = Math.abs(dx) > Math.min(70, width * 0.18) ? (dx < 0 ? 1 : -1) : 0;
    show(index + step);
  };
  viewport.addEventListener('pointerup', end);
  viewport.addEventListener('pointercancel', end);

  function onKey(event) {
    if (event.key === 'Escape') close();
    else if (event.key === 'ArrowRight') show(index + 1);
    else if (event.key === 'ArrowLeft') show(index - 1);
    else if (event.key === 'Tab') {
      // the focus stays inside the guide
      const items = [...panel.querySelectorAll('button:not([disabled]), a[href]')].filter((el) => !el.closest('[inert]'));
      if (!items.length) return;
      const first = items[0];
      const last = items[items.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    }
  }

  function close() {
    if (!root.isConnected) return;
    prefs.set('guide', true);
    document.removeEventListener('keydown', onKey);
    window.removeEventListener('hashchange', close);
    root.classList.add('out');
    const done = () => {
      root.remove();
      openNow = null;
      if (before && before.focus && before.isConnected) before.focus();
      resolveClose();
    };
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) done();
    else setTimeout(done, 180);
  }

  document.addEventListener('keydown', onKey);
  window.addEventListener('hashchange', close);
  document.body.append(root);
  show(index, true);
  requestAnimationFrame(() => {
    track.classList.remove('instant');
    panel.focus();
  });
  return openNow;
}

/** The first time the app runs on this phone, the guide opens by itself. Once. */
export function offerGuide() {
  if (prefs.get('guide')) return;
  prefs.set('guide', true);
  setTimeout(() => openGuide(), 400);
}
