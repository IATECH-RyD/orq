// The bridge to the Android app (protocol §11). Inside the app this client is the same one the relay
// serves, but it comes from the signed APK, and `window.OrqNative` gives it what a browser cannot: a key
// in the phone's hardware behind the fingerprint, native notices, and saving a file.
//
// Calls return at once; what takes time answers with an `orq-native` event whose detail carries the
// id of the request.

const bridge = typeof window !== 'undefined' && window.OrqNative && typeof window.OrqNative.info === 'function'
  ? window.OrqNative : null;

export const present = !!bridge;

const waiting = new Map();   // id -> {resolve, reject, timer}
let next = 1;

const dictations = new Map();   // id -> handler of a dictation's events (several per id)

if (bridge) {
  window.addEventListener('orq-native', (event) => {
    const detail = event && event.detail;
    if (detail && detail.kind === 'dictation') {
      const handler = dictations.get(String(detail.id));
      if (handler) {
        if (detail.final) dictations.delete(String(detail.id));
        handler(detail);
      }
      return;
    }
    const entry = detail && waiting.get(String(detail.id));
    if (!entry) return;
    waiting.delete(String(detail.id));
    clearTimeout(entry.timer);
    if (detail.ok) entry.resolve(detail);
    else entry.reject(new Error(typeof detail.error === 'string' && detail.error ? detail.error : 'La app no pudo hacerlo.'));
  });
}

function ask(timeout, call) {
  return new Promise((resolve, reject) => {
    if (!bridge) {
      reject(new Error('Solo dentro de la app.'));
      return;
    }
    const id = 'r' + (next++);
    const timer = setTimeout(() => {
      waiting.delete(id);
      reject(new Error('La app no contestó.'));
    }, timeout);
    waiting.set(id, { resolve, reject, timer });
    try {
      call(id);
    } catch (err) {
      waiting.delete(id);
      clearTimeout(timer);
      reject(err instanceof Error ? err : new Error(String(err)));
    }
  });
}

/** `{app, code, name, biometric}`, or null outside the app. */
export function info() {
  if (!bridge) return null;
  try {
    const data = JSON.parse(bridge.info());
    return data && typeof data === 'object' ? data : null;
  } catch {
    return null;
  }
}

/** The door's proof with the key in the phone's hardware. `mode`: `register` or `assert`. */
export const door = (mode, rp, challenge) => ask(130000, (id) => bridge.door(id, mode, rp, challenge));

export function keep(dev, secret) {
  try {
    bridge.keep(dev, secret);
  } catch { /* the notice service will not have its key: the app says so when it is turned on */ }
}

export function forget() {
  try {
    bridge.forget();
  } catch { /* nothing kept */ }
}

export function notices(on) {
  try {
    bridge.notices(!!on);
  } catch { /* stays as it was */ }
}

export function noticesOn() {
  try {
    return !!bridge && !!bridge.noticesOn();
  } catch {
    return false;
  }
}

/** The door's pass, so that a notice's buttons can answer while it lasts ('' with the door off). */
export function keepPass(pass, until) {
  try {
    if (typeof bridge.keepPass === 'function') bridge.keepPass(String(pass), Number(until) || 0);
  } catch { /* the buttons will open the app instead */ }
}

/** «Permitir capturas»: screenshots and screen recordings of the app. The app forbids them until this is on. */
export function capture(on) {
  try {
    bridge.capture(!!on);
  } catch { /* stays as it was */ }
}

/** Whether the app lets the screen be captured; null when the app is older than this switch. */
export function captureOn() {
  try {
    return bridge && typeof bridge.captureOn === 'function' ? !!bridge.captureOn() : null;
  } catch {
    return null;
  }
}

export function open(url) {
  try {
    bridge.open(String(url));
    return true;
  } catch {
    return false;
  }
}

/** Save an opened delivery in the phone's downloads and offer to open it. `parts`: what a `Blob` takes. */
export async function save(name, mime, parts) {
  const blob = new Blob(parts, { type: mime });
  const STEP = 3 * 64 * 1024;       // a multiple of 3: each piece is whole base64
  let saveId = '';
  const done = ask(10 * 60 * 1000, (id) => {
    saveId = id;
    bridge.save(id, String(name), String(mime));
  });
  for (let at = 0; at < blob.size; at += STEP) {
    const bytes = new Uint8Array(await blob.slice(at, at + STEP).arrayBuffer());
    let bin = '';
    for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
    bridge.saveChunk(saveId, btoa(bin));
  }
  bridge.saveEnd(saveId);
  return done;
}

// -- dictation with the phone's own speech recognition (android/.../Dictation.java) ---------------------

/** "device" (on the phone), "online", or null: outside the app, an app without it, or none on the phone. */
export function dictation() {
  const data = info();
  const kind = data && data.dictation;
  return bridge && typeof bridge.dictate === 'function' && (kind === 'device' || kind === 'online') ? kind : null;
}

/**
 * Starts a dictation. `on(detail)` gets `{state: 'listening'}`, `{level}`, `{text}` while it hears, and at
 * the end `{final: true, ok, text | error}`. Returns `{stop(), cancel()}`.
 */
export function dictate(on) {
  const id = 'd' + (next++);
  dictations.set(id, on);
  try {
    bridge.dictate(id);
  } catch (err) {
    dictations.delete(id);
    on({ final: true, ok: false, error: 'La app no pudo empezar el dictado.' });
  }
  return {
    stop() {
      try { bridge.dictateStop(); } catch { /* the app is gone */ }
    },
    cancel() {
      dictations.delete(id);
      try { bridge.dictateCancel(); } catch { /* the app is gone */ }
    },
  };
}
