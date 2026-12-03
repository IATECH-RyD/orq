// Notices (protocol §7): the relay sends a push with no content; the service worker asks the relay
// what is waiting and shows it. This module only turns the subscription on and off.

import { S } from './state.js';
import { b64urlToBytes } from './keys.js';
import * as native from './native.js';

const supported = () => 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window;

export function createPush(net) {
  async function registration() {
    const reg = await navigator.serviceWorker.getRegistration();
    if (!reg) throw new Error('La app todavía no terminó de instalarse en el navegador. Recarga y prueba otra vez.');
    return navigator.serviceWorker.ready;
  }

  return {
    /** unsupported | denied | off | on | demo */
    async state() {
      if (S.demo) return 'demo';
      // inside the Android app the notices are the app's own: a service that listens to the relay, with no
      // push server of anyone in between
      if (native.present) return native.noticesOn() ? 'on' : 'off';
      if (!supported()) return 'unsupported';
      if (Notification.permission === 'denied') return 'denied';
      try {
        const reg = await navigator.serviceWorker.getRegistration();
        const sub = reg ? await reg.pushManager.getSubscription() : null;
        return sub && Notification.permission === 'granted' ? 'on' : 'off';
      } catch {
        return 'off';
      }
    },

    async enable() {
      if (native.present) {
        native.notices(true);
        return;
      }
      if (!supported()) throw new Error('Este navegador no admite avisos.');
      const permission = await Notification.requestPermission();
      if (permission !== 'granted') throw new Error('Sin permiso para avisos: se cambia en los ajustes del navegador.');
      const key = await net.pushKey();
      if (!key) throw new Error('El relé no tiene clave para avisos.');
      const reg = await registration();
      let sub = await reg.pushManager.getSubscription();
      if (!sub) sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64urlToBytes(key) });
      try {
        await net.pushSubscribe(sub.toJSON());
      } catch (err) {
        await sub.unsubscribe().catch(() => {});
        throw err;
      }
    },

    async disable() {
      if (native.present) {
        native.notices(false);
        return;
      }
      if (!supported()) return;
      const reg = await navigator.serviceWorker.getRegistration();
      const sub = reg ? await reg.pushManager.getSubscription() : null;
      if (!sub) return;
      const data = sub.toJSON();
      await sub.unsubscribe().catch(() => {});
      await net.pushUnsubscribe({ endpoint: data.endpoint }).catch(() => {});
    },
  };
}
