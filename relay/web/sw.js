// Service worker: keeps the app shell so the app opens without network, and turns the relay's
// empty pushes into notices by asking the relay what is waiting (protocol §7).

const VERSION = 'orq-shell-v29';
const SHELL = [
  './',
  'index.html',
  'nova.css',
  'style.css',
  'app.js',
  'dom.js',
  'labs.js',
  'state.js',
  'nova.js',
  'keys.js',
  'seal.js',
  'door.js',
  'native.js',
  'net.js',
  'md.js',
  'code.js',
  'preview.js',
  'artefactos.js',
  'tabla.js',
  'audit.js',
  'ui.js',
  'prefs.js',
  'voice.js',
  'push.js',
  'demo.js',
  'demo-artefactos.js',
  'guia.js',
  'selftest.js',
  'views/inicio.js',
  'views/esquema.js',
  'views/espacio.js',
  'views/conversacion.js',
  'views/actividad.js',
  'actividad.js',
  'lugar.js',
  'historia.js',
  'visor.js',
  'views/maestro.js',
  'views/ticket.js',
  'views/revision.js',
  'views/agente.js',
  'views/esperan.js',
  'views/entregas.js',
  'views/artefactos.js',
  'views/reasignar.js',
  'views/cuotas.js',
  'views/sesiones.js',
  'views/estado.js',
  'views/proyectos.js',
  'views/pleno.js',
  'views/lote.js',
  'views/tetoca.js',
  'espacio/novaia-espacio.js',
  'manifest.webmanifest',
  'icons/icon.svg',
  'icons/icon-192.png',
  'icons/icon-512.png',
  'icons/maskable-512.png',
  'icons/badge-96.png',
  'icons/marcas/anthropic-blanco.svg',
  'icons/marcas/anthropic-negro.svg',
  'icons/marcas/antigravity-color.svg',
  'icons/marcas/claudecode-color.svg',
  'icons/marcas/codex-color.svg',
  'icons/marcas/cohere-color.svg',
  'icons/marcas/deepseek-color.svg',
  'icons/marcas/google-color.svg',
  'icons/marcas/ibm-blanco.svg',
  'icons/marcas/ibm-negro.svg',
  'icons/marcas/meta-color.svg',
  'icons/marcas/microsoft-color.svg',
  'icons/marcas/mistral-color.svg',
  'icons/marcas/moonshot-blanco.svg',
  'icons/marcas/moonshot-negro.svg',
  'icons/marcas/nvidia-color.svg',
  'icons/marcas/ollama-blanco.svg',
  'icons/marcas/ollama-negro.svg',
  'icons/marcas/openai-blanco.svg',
  'icons/marcas/openai-negro.svg',
  'icons/marcas/qwen-color.svg',
  'icons/marcas/stability-color.svg',
  'icons/marcas/xai-blanco.svg',
  'icons/marcas/xai-negro.svg',
  'icons/marcas/zhipu-color.svg',
  'fuentes/web/space-grotesk-latin-400-normal.woff2',
  'fuentes/web/space-grotesk-latin-500-normal.woff2',
  'fuentes/web/space-grotesk-latin-600-normal.woff2',
  'fuentes/web/inter-latin-400-normal.woff2',
  'fuentes/web/inter-latin-500-normal.woff2',
  'fuentes/web/inter-latin-600-normal.woff2',
];

const scope = new URL(self.registration.scope);
const shellPaths = new Set(SHELL.map((path) => new URL(path, scope).pathname));

self.addEventListener('install', (event) => {
  event.waitUntil((async () => {
    const cache = await caches.open(VERSION);
    // One file missing must not leave the app without a shell: each is fetched on its own.
    await Promise.all(SHELL.map(async (path) => {
      try {
        const res = await fetch(new Request(path, { cache: 'reload' }));
        if (res.ok) await cache.put(new URL(path, scope).pathname, res);
      } catch { /* it will be cached the first time it is used */ }
    }));
    await self.skipWaiting();
  })());
});

self.addEventListener('activate', (event) => {
  event.waitUntil((async () => {
    for (const name of await caches.keys()) {
      if (name !== VERSION && name.startsWith('orq-shell-')) await caches.delete(name);
    }
    await self.clients.claim();
  })());
});

/** The network first, so a new version shows at once; the cache when the relay is slow or away. */
async function shell(request) {
  const cache = await caches.open(VERSION);
  const key = new URL(request.url).pathname;
  const fresh = fetch(request).then(async (res) => {
    if (res.ok && res.type === 'basic') {
      // Storing can lose to another request for the same file, or to a copy still being read: no harm.
      try {
        await cache.put(key, res.clone());
      } catch { /* the copy already there stays */ }
    }
    return res;
  });
  fresh.catch(() => {});
  const late = new Promise((resolve) => setTimeout(() => resolve(null), 2500));
  try {
    const res = await Promise.race([fresh, late]);
    if (res && res.ok) return res;
  } catch { /* offline */ }
  // The stored copy is only opened here, when it is going to be used.
  return (await cache.match(key)) || fresh;
}

self.addEventListener('fetch', (event) => {
  const request = event.request;
  if (request.method !== 'GET') return;
  const url = new URL(request.url);
  if (url.origin !== scope.origin) return;
  // Only the shell goes through here. Sessions, files, voice and notices always go to the relay.
  if (request.mode === 'navigate' && url.pathname === scope.pathname) {
    event.respondWith(shell(new Request(scope.pathname, { credentials: 'same-origin' })));
  } else if (shellPaths.has(url.pathname)) {
    event.respondWith(shell(request));
  }
});

// -- notices -------------------------------------------------------------

const GENERIC = { title: 'orq', body: 'Algo te espera.' };
const ICON = 'icons/icon-192.png';
const BADGE = 'icons/badge-96.png';

function show(notice) {
  const title = String(notice.title || '').slice(0, 120) || GENERIC.title;
  return self.registration.showNotification(title, {
    body: String(notice.text || '').slice(0, 400),
    // a notice with a group replaces the last one of that group: a ticket has one, which changes
    tag: notice.group ? 'orq-' + String(notice.sid || '') + '-' + notice.group : notice.id ? 'orq-' + notice.id : 'orq',
    icon: ICON,
    badge: BADGE,
    lang: 'es',
    renotify: !!(notice.group || notice.id),
    // only what cannot wait (a permission, a failure) sounds; an older computer sends no level and sounds as before
    silent: notice.level === 'normal',
    data: { sid: String(notice.sid || ''), ticket: String(notice.ticket || ''), event: String(notice.event || '') },
  });
}

// Notices come sealed (protocol §7): the relay keeps and hands over envelopes it cannot read. They are
// opened here with the house key the page left in IndexedDB, which this worker can use but not read
// either. Same steps as seal.js, kept short: a worker that is not a module cannot import it.

function houseKey() {
  return new Promise((resolve) => {
    let req;
    try {
      req = indexedDB.open('orq-rc', 1);
    } catch {
      resolve(null);
      return;
    }
    req.onupgradeneeded = () => req.result.createObjectStore('kv');
    req.onerror = () => resolve(null);
    req.onsuccess = () => {
      const db = req.result;
      try {
        const get = db.transaction('kv', 'readonly').objectStore('kv').get('house');
        get.onsuccess = () => {
          db.close();
          resolve(get.result && get.result.kid && get.result.mk ? get.result : null);
        };
        get.onerror = () => {
          db.close();
          resolve(null);
        };
      } catch {
        db.close();
        resolve(null);
      }
    };
  });
}

function fromB64url(text) {
  const bin = atob(String(text).replace(/-/g, '+').replace(/_/g, '/'));
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

/** The notice inside a sealed item `{id, sid, at, k, c}`, or null if this phone cannot open it. */
async function openNotice(house, item) {
  try {
    const k = String(item.k || '');
    const [kid, boot] = k.split('.');
    const sid = String(item.sid || '');
    if (!house || kid !== house.kid || !/^[0-9a-f]{16}$/.test(boot || '') || !/^[A-Za-z0-9_-]{8,64}$/.test(sid)) return null;
    const text = new TextEncoder();
    const raw = new Uint8Array(await crypto.subtle.sign('HMAC', house.mk, text.encode('orq-rc-2 boot\n' + boot)));
    const key = await crypto.subtle.importKey('raw', raw, 'AES-GCM', false, ['decrypt']);
    raw.fill(0);
    const sealed = fromB64url(item.c);
    const clear = await crypto.subtle.decrypt(
      { name: 'AES-GCM', iv: sealed.subarray(0, 12), additionalData: text.encode('orq-rc-2 msg\n' + sid + '\n' + k), tagLength: 128 },
      key, sealed.subarray(12));
    const notice = JSON.parse(new TextDecoder().decode(clear));
    return notice && notice.t === 'notice' ? { ...notice, sid } : null;
  } catch {
    return null;
  }
}

self.addEventListener('push', (event) => {
  event.waitUntil((async () => {
    let items = null;
    try {
      const res = await fetch('/notices', { credentials: 'same-origin', cache: 'no-store' });
      if (res.ok) items = (await res.json()).notices;
    } catch { /* no network or no session: the generic notice says enough */ }
    const house = Array.isArray(items) && items.length ? await houseKey() : null;
    const notices = [];
    for (const item of Array.isArray(items) ? items.slice(-6) : []) {
      const notice = await openNotice(house, item);
      if (notice) notices.push(notice);
    }
    if (!notices.length) {
      // nothing to say, or nothing this phone could open: something waits, and the app will tell what
      await self.registration.showNotification(GENERIC.title, { body: GENERIC.body, tag: 'orq', icon: ICON, badge: BADGE, lang: 'es', data: {} });
      return;
    }
    await Promise.all(notices.map(show));
  })());
});

/** Where a notice leads: its ticket; the conversation for a reply; the quotas for one about quota; what is
 * waiting for anything else. */
function target(data) {
  const sid = /^[A-Za-z0-9_-]{8,64}$/.test(data.sid || '') ? data.sid : '';
  if (sid && data.ticket) return `#ticket=${sid}/${encodeURIComponent(data.ticket)}`;
  const view = data.event === 'reply' ? 'conversacion' : data.event === 'quota' || data.event === 'resumed' ? 'cuotas' : 'esperan';
  return sid ? `#sid=${sid}&view=${view}` : `#view=${view}`;
}

self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  const hash = target(event.notification.data || {});
  event.waitUntil((async () => {
    const windows = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
    const client = windows.find((c) => new URL(c.url).origin === scope.origin);
    if (client) {
      await client.focus().catch(() => {});
      client.postMessage({ t: 'open', hash });
      return;
    }
    await self.clients.openWindow(scope.pathname + hash);
  })());
});
