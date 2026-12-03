// What the app shows when it cannot show a session: not paired yet, pairing, a code that failed,
// only from home, a relay that cannot be reached, no PC. Each says what happened and what to do.

import { h, icon, nova, lockup } from '../dom.js';
import { S, session } from '../state.js';
import { button, wakeButton } from '../ui.js';
import { openGuide } from '../guia.js';

function screen(mark, title, lines, actions) {
  const buttons = (actions || []).filter(Boolean);
  return h('div', { class: 'state' },
    h('div', { class: 'state-m' }, mark),
    h('h1', { class: 'state-t', text: title }),
    lines.filter(Boolean).map((line) => (line instanceof Node ? line : h('p', { class: 'state-p', text: line }))),
    buttons.length ? h('div', { class: 'state-a' }, buttons) : null);
}

const cmd = (text) => h('code', { class: 'cmd', text });
const warn = () => h('span', { class: 'state-warn' }, icon('warn'));
const spinner = () => lockup('big');
const quote = (text) => (text ? h('p', { class: 'state-q', text: 'El relé dijo: «' + text + '»' }) : null);

function steps(items) {
  return h('ol', { class: 'steps' }, items.map((parts) => h('li', null, parts)));
}

/** The screen for the current phase, or null when a session can be shown. */
export function phaseScreen(ctx) {
  const retry = button('Reintentar ahora', { kind: 'primary', iconName: 'refresh', onClick: () => ctx.net && ctx.net.kick() });
  switch (S.phase) {
    case 'boot':
      return screen(spinner(), 'Abriendo…', []);
    case 'unpaired':
      return screen(lockup('big'), 'Empareja este teléfono', [
        'Desde aquí manejas una sesión de orq que está abierta en tu ordenador: hablas con el Maestro, ves a los agentes y decides sobre los tickets.',
        steps([
          ['En el ordenador, dentro del proyecto, ejecuta ', cmd('orq rc pair'), '.'],
          ['Escanea con la cámara del teléfono el código QR que aparece.'],
          ['Se abre esta página y el teléfono queda emparejado.'],
        ]),
        h('p', { class: 'state-s', text: 'El código vale una sola vez y caduca a los pocos minutos. La clave no sale del teléfono ni pasa por el relé.' }),
      ], [h('a', { class: 'btn', href: '?demo' }, icon('schema'), h('span', { text: 'Ver una demostración' })),
        button('Cómo se usa', { iconName: 'info', onClick: () => openGuide() })]);
    case 'pair_offer': {
      const offer = ctx.offer || {};
      return screen(lockup('big'), 'Emparejar este teléfono', [
        'Este código da acceso a la sesión de orq de tu ordenador. Vale una sola vez: elige dónde usarlo.',
        offer.app ? h('p', { class: 'state-s', text: 'En la app, el programa que guarda tus claves va dentro de la propia app y no se descarga del relé cada vez: es la opción más segura.' }) : null,
        offer.door ? null : h('p', { class: 'state-s', text: 'Este navegador no puede guardar una llave con huella o bloqueo de pantalla; si el relé la pide, no podrás entrar desde aquí.' }),
      ], [
        offer.app ? h('a', { class: 'btn primary', href: offer.app }, icon('download'), h('span', { text: 'Abrir en la app' })) : null,
        button(offer.app ? 'Emparejar este navegador' : 'Emparejar', { kind: offer.app ? '' : 'primary', onClick: () => offer.accept && offer.accept() }),
        offer.app ? h('a', { class: 'btn', href: 'app/orq.apk' }, h('span', { text: 'Descargar la app' })) : null,
      ]);
    }
    case 'insecure':
      return screen(warn(), 'Hace falta una conexión segura', [
        'El navegador solo deja guardar la clave del teléfono en una página servida por HTTPS.',
        'Abre el relé con su dirección https:// y escanea el código otra vez.',
      ]);
    case 'pairing':
      if (S.link === 'waiting') {
        return screen(warn(), 'No se puede llegar al relé', [
          'El emparejamiento sigue pendiente. Comprueba que tienes red y que el relé está encendido.',
          countdown(),
        ], [retry]);
      }
      return screen(spinner(), 'Emparejando…', ['Hablando con el relé para dar de alta este teléfono.']);
    case 'pair_failed': {
      const text = {
        expired: ['El código caducó', 'Los códigos duran pocos minutos. Genera uno nuevo y escanéalo enseguida.'],
        unauthorized: ['El código no vale', 'Ya se usó, o no es de este relé. Cada código sirve para un solo teléfono.'],
        version: ['La app y el relé no coinciden', 'Recarga la página para tener la última versión y escanea un código nuevo.'],
        malformed: ['El código no se pudo leer', 'Escanéalo otra vez; si copiaste el enlace a mano, comprueba que está entero.'],
      }[S.phaseCode] || ['No se pudo emparejar', 'Genera un código nuevo y prueba otra vez.'];
      return screen(warn(), text[0], [text[1], h('p', { class: 'state-p' }, 'En el ordenador: ', cmd('orq rc pair')), quote(S.phaseText)],
        [ctx.hasDevice ? button('Seguir con el emparejamiento anterior', { kind: 'primary', onClick: () => ctx.resume() }) : null,
          S.phaseCode === 'version' ? button('Recargar', { iconName: 'refresh', onClick: () => location.reload() }) : null]);
    }
    case 'door':
      return doorScreen(ctx);
    case 'home_only':
      return screen(h('span', { class: 'state-warn' }, icon('home')), 'Solo desde casa o la VPN', [
        'El relé está configurado para atender solo a la WiFi de casa y a la VPN.',
        'Conéctate a una de las dos y vuelve a intentarlo. El emparejamiento de este teléfono sigue siendo válido.',
        countdown(),
      ], [retry]);
    case 'unauthorized':
      return screen(warn(), 'Este teléfono ya no está emparejado', [
        'El relé no reconoce su clave: alguien lo quitó con orq rc devices, o el relé perdió sus datos.',
        h('p', { class: 'state-p' }, 'Para volver a usarlo, olvida la clave vieja y emparéjalo otra vez con ', cmd('orq rc pair'), '.'),
        quote(S.phaseText),
      ], [button('Olvidar y empezar de nuevo', { kind: 'primary', iconName: 'trash', onClick: () => ctx.forget() })]);
    case 'version':
      return screen(warn(), 'Hay una versión nueva', ['El relé habla una versión del protocolo que esta copia de la app no conoce.', quote(S.phaseText)],
        [button('Recargar', { kind: 'primary', iconName: 'refresh', onClick: () => ctx.reload() })]);
    default:
      break;
  }
  if (S.has) return null;
  // Paired, but nothing to show yet.
  if (S.link === 'waiting') {
    return screen(warn(), 'No se puede llegar al relé', [
      'Puede que no haya red, o que el relé esté apagado o reiniciándose. La app sigue intentándolo sola.',
      countdown(),
    ], [retry]);
  }
  if (S.link !== 'open') return screen(spinner(), 'Conectando…', ['Buscando el relé.']);
  if (!S.sessions.length) {
    return screen(lockup('big'), 'Ningún ordenador conectado', [
      'El teléfono está emparejado, pero todavía no hay ninguna sesión.',
      h('p', { class: 'state-p' }, 'En el ordenador, dentro del proyecto, abre ', cmd('orq rc'), ' (o ', cmd('orq --rc'), ' para verlo también en la terminal).'),
    ]);
  }
  const current = session();
  if (current && !current.online) {
    return screen(warn(), 'El ordenador no está conectado', [
      `${current.name || 'El ordenador'} no tiene abierto orq rc en ${current.project || 'este proyecto'}, y el relé no guarda ninguna foto de esa sesión.`,
      S.wake ? 'Si está apagado, enciéndelo desde aquí: al arrancar Windows se abre orq rc solo.' : 'En cuanto lo abras, aparecerá aquí.',
    ], [wakeButton(ctx, S),
      S.sessions.length > 1 ? h('a', { class: 'btn', href: '#view=sesiones' }, icon('devices'), h('span', { text: 'Ver otras sesiones' })) : null]);
  }
  return screen(spinner(), 'Esperando al ordenador…', ['Pidiendo la foto de la sesión.']);
}

/**
 * The door: having this phone is not enough, whoever comes in shows the fingerprint (or the phone's
 * own lock). The nova, one line and one button; what went wrong, if something did, in its place.
 */
function doorScreen(ctx) {
  const enter = (label) => button(label, { kind: 'primary', iconName: 'finger', onClick: () => ctx.net && ctx.net.enter() });
  const again = () => h('p', { class: 'state-p' }, 'En el ordenador: ', cmd('orq rc pair'));
  const said = S.phaseText ? h('p', { class: 'state-s', text: S.phaseText }) : null;
  switch (S.phaseCode) {
    case 'checking':
      return screen(nova('huge'), 'Comprobando…', ['El relé comprueba que eres tú.']);
    case 'cancelled':
      return screen(nova('huge'), 'Entra con tu huella', [S.phaseText || 'No se confirmó la huella.'], [enter('Entrar')]);
    case 'refused':
      return screen(warn(), 'El relé no aceptó la huella', [S.phaseText || 'Prueba otra vez dentro de un momento.'], [enter('Probar otra vez')]);
    case 'failed':
      return screen(warn(), 'No se pudo usar la huella', [said || 'Algo falló al pedirla.'], [enter('Probar otra vez')]);
    case 'unsupported':
      return screen(warn(), 'Este navegador no puede usar la huella', [said || 'Hace falta la app de Android o un navegador con passkeys.']);
    case 'closed':
      return screen(warn(), 'Hay que emparejar este teléfono otra vez', [said, again()],
        [button('Olvidar y empezar de nuevo', { iconName: 'trash', onClick: () => ctx.forget() })]);
    default:
      return screen(nova('huge'), 'Entra con tu huella', ['orq pide tu huella, o el bloqueo del teléfono, antes de abrir la sesión.'], [enter('Entrar')]);
  }
}

function countdown() {
  const el = h('p', { class: 'state-s', 'data-retry': '1' });
  const paint = () => {
    const left = Math.max(0, Math.ceil((S.retryAt - Date.now()) / 1000));
    el.textContent = S.link === 'connecting' ? 'Reintentando…' : left ? `Reintento en ${left} s.` : 'Reintentando…';
  };
  paint();
  const timer = setInterval(() => {
    if (!el.isConnected) clearInterval(timer);
    else paint();
  }, 1000);
  return el;
}
