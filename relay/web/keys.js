// Pairing and the device's secrets (protocol §2).
//
//   A = HMAC-SHA256(S, "orq-rc-1 relay")   -> base64url, 43 characters: the credential for the relay
//   K = HMAC-SHA256(S, "orq-rc-1 orders")  -> signs the orders; the relay never sees it
//   E = HMAC-SHA256(S, "orq-rc-2 seal")    -> AES-256 key: closes the orders, opens the house key
//
// K, E and the house key are kept as non-extractable CryptoKeys in IndexedDB: page code can use them,
// but cannot read them.

import * as native from './native.js';

const DB = 'orq-rc';
const STORE = 'kv';
const enc = new TextEncoder();
let held = null;     // {dev, secret} of a pairing the relay has not confirmed yet (inside the app only)

// -- encoding ------------------------------------------------------------

export function bytesToB64url(bytes) {
  let bin = '';
  for (const b of new Uint8Array(bytes)) bin += String.fromCharCode(b);
  return btoa(bin).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

export function b64urlToBytes(text) {
  const clean = String(text).replace(/-/g, '+').replace(/_/g, '/');
  if (!/^[A-Za-z0-9+/]*$/.test(clean)) throw new Error('base64url no válido');
  const bin = atob(clean + '='.repeat((4 - (clean.length % 4)) % 4));
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

export function hex(bytes) {
  let out = '';
  for (const b of new Uint8Array(bytes)) out += b.toString(16).padStart(2, '0');
  return out;
}

// -- crypto --------------------------------------------------------------

export const hasCrypto = () => !!(globalThis.crypto && crypto.subtle && globalThis.indexedDB);

async function hmac(keyBytes, text) {
  const key = await crypto.subtle.importKey('raw', keyBytes, { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  return new Uint8Array(await crypto.subtle.sign('HMAC', key, enc.encode(text)));
}

/** From the pairing secret S (32 bytes) to `auth` (A, as it travels), `key` (K) and `seal` (E), both non-extractable. */
export async function derive(secret) {
  const auth = bytesToB64url(await hmac(secret, 'orq-rc-1 relay'));
  const raw = await hmac(secret, 'orq-rc-1 orders');
  const key = await crypto.subtle.importKey('raw', raw, { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  raw.fill(0);
  const own = await hmac(secret, 'orq-rc-2 seal');
  const seal = await crypto.subtle.importKey('raw', own, 'AES-GCM', false, ['encrypt', 'decrypt']);
  own.fill(0);
  return { auth, key, seal };
}

/** The string an order's signature covers (protocol §5). `body` is signed exactly as it is sent. */
export function signingText(sid, dev, n, body) {
  return 'orq-rc-2\n' + sid + '\n' + dev + '\n' + n + '\n' + body;
}

export async function sign(key, sid, dev, n, body) {
  return hex(await crypto.subtle.sign('HMAC', key, enc.encode(signingText(sid, dev, n, body))));
}

/**
 * Read `#pair=<D>.<base64url(S)>`. Returns `{dev, secret}` or null when the fragment is something else.
 * Throws when it is a pairing fragment but a malformed one.
 */
export function parsePairing(hash) {
  const m = /^#?pair=(.*)$/.exec(String(hash || ''));
  if (!m) return null;
  const parts = /^([0-9a-f]{12})\.([A-Za-z0-9_-]{43})=*$/.exec(decodeURIComponent(m[1]).trim());
  if (!parts) throw new Error('El código de emparejamiento no tiene la forma esperada.');
  const secret = b64urlToBytes(parts[2]);
  if (secret.length !== 32) throw new Error('El código de emparejamiento no tiene la forma esperada.');
  return { dev: parts[1], secret };
}

// -- storage -------------------------------------------------------------

function open() {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(DB, 1);
    req.onupgradeneeded = () => req.result.createObjectStore(STORE);
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
}

async function tx(mode, fn) {
  const db = await open();
  try {
    return await new Promise((resolve, reject) => {
      const t = db.transaction(STORE, mode);
      const req = fn(t.objectStore(STORE));
      t.oncomplete = () => resolve(req ? req.result : undefined);
      t.onerror = () => reject(t.error);
      t.onabort = () => reject(t.error);
    });
  } finally {
    db.close();
  }
}

export const idbGet = (key) => tx('readonly', (store) => store.get(key));
export const idbSet = (key, value) => tx('readwrite', (store) => store.put(value, key));
export const idbDel = (key) => tx('readwrite', (store) => store.delete(key));

/** The paired device, `{dev, auth, key, seal, name, at}`, or null. One paired before orders were sealed does not count. */
export async function load() {
  try {
    const d = await idbGet('device');
    return d && d.dev && d.auth && d.key && d.seal ? d : null;
  } catch {
    return null;
  }
}

/** A pairing that the relay has not confirmed yet. It only replaces the device once it is. */
export async function loadPending() {
  try {
    const d = await idbGet('pending');
    return d && d.dev && d.auth && d.key && d.seal ? d : null;
  } catch {
    return null;
  }
}

export async function savePending(dev, secret, name) {
  const { auth, key, seal } = await derive(secret);
  // inside the Android app, its notice service needs the secret too. It is handed over only once the relay
  // confirmed the pairing (a link that pairs nothing must not replace what the service already holds), so
  // until then it waits here, in memory
  if (native.present) held = { dev, secret: bytesToB64url(secret) };
  secret.fill(0);
  const record = { dev, auth, key, seal, name, at: Date.now() };
  await idbSet('pending', record);
  return record;
}

export async function confirmPending() {
  const pending = await loadPending();
  if (!pending) return null;
  await idbSet('device', pending);
  await idbDel('pending');
  if (native.present && held && held.dev === pending.dev) native.keep(held.dev, held.secret);
  held = null;
  return pending;
}

export const dropPending = () => idbDel('pending').catch(() => {});

export const idbKeys = () => tx('readonly', (store) => store.getAllKeys());

/** Where what a session left on this phone is kept: IndexedDB here, and the page's localStorage. */
const KEPT = { keys: idbKeys, del: idbDel, get storage() { return globalThis.localStorage; } };
/** What a session left on this phone: its index of artefacts (views/artefactos.js) and what was opened of it. */
const keptOf = (sid) => ({ index: (k) => typeof k === 'string' && k.startsWith('artefactos:') && (!sid || k === 'artefactos:' + sid),
  seen: (k) => typeof k === 'string' && k.startsWith('orq.vistos.') && (!sid || k === 'orq.vistos.' + sid) });

/** Take out what session `sid` left on this phone (every session's when `sid` is ''). `io` only in tests. */
async function dropKept(sid, io) {
  const which = keptOf(sid);
  try {
    for (const key of await io.keys()) if (which.index(key)) await io.del(key).catch(() => {});
  } catch { /* nothing kept */ }
  try {
    const storage = io.storage;
    const names = [];
    for (let k = 0; storage && k < storage.length; k++) names.push(storage.key(k));
    for (const name of names) if (which.seen(name)) storage.removeItem(name);
  } catch { /* private mode: nothing kept */ }
}

/** A session taken out of the list: what it left here goes with it. Never every session's: `sid` is required. */
export async function forgetSession(sid, io = KEPT) {
  if (sid) await dropKept(String(sid), io);
}

/** Forget this phone: its keys, and what every session left on it. `io` only in tests. */
export async function forget(io = KEPT) {
  for (const key of ['device', 'pending', 'house', 'pass']) await io.del(key).catch(() => {});
  await dropKept('', io);
  if (native.present) native.forget();
}

/** The house key as the relay handed it and this phone opened it: `{pc, kid, mk}`. The service worker reads it too. */
export const saveHouse = (house) => idbSet('house', { pc: house.pc, kid: house.kid, mk: house.mk }).catch(() => {});
export const loadHouse = () => idbGet('house').then((h) => (h && h.kid && h.mk ? h : null)).catch(() => null);

/** Having gone through the door: `{pass, until}` (protocol §10), for as long as the relay said. */
export const savePass = (pass, until) => idbSet('pass', { pass, until }).catch(() => {});
export const dropPass = () => idbDel('pass').catch(() => {});
export async function loadPass() {
  return (await loadPassUntil()).pass;
}

/** The kept pass and until when it lasts (seconds since 1970); `{pass: '', until: 0}` if none is live. */
export async function loadPassUntil() {
  try {
    const p = await idbGet('pass');
    return p && typeof p.pass === 'string' && Number(p.until) * 1000 > Date.now() + 5000
      ? { pass: p.pass, until: Number(p.until) } : { pass: '', until: 0 };
  } catch {
    return { pass: '', until: 0 };
  }
}

/** `Android · Chrome`: what the PC lists under `orq rc devices`. */
export async function deviceName() {
  let model = '';
  let browser = '';
  const data = navigator.userAgentData;
  try {
    if (data) {
      const high = data.getHighEntropyValues ? await data.getHighEntropyValues(['model']) : {};
      model = (high && high.model) || '';
      const brand = (data.brands || []).find((b) => !/not.?a.?brand/i.test(b.brand) && !/chromium/i.test(b.brand));
      browser = brand ? brand.brand.replace(/^Google /, '') : '';
      if (!model) model = data.platform || '';
    }
  } catch { /* the UA string is enough */ }
  const ua = navigator.userAgent || '';
  if (!model) {
    const android = /Android [^;)]*;\s*([^;)]+?)(?:\s+Build|\)|;)/.exec(ua);
    model = android ? android[1] : /iPhone/.test(ua) ? 'iPhone' : /Windows/.test(ua) ? 'Windows' : /Mac OS X/.test(ua) ? 'Mac' : /Linux/.test(ua) ? 'Linux' : 'Navegador';
  }
  if (!browser) browser = /Firefox\//.test(ua) ? 'Firefox' : /Edg\//.test(ua) ? 'Edge' : /Chrome\//.test(ua) ? 'Chrome' : /Safari\//.test(ua) ? 'Safari' : '';
  return (model + (browser ? ' · ' + browser : '')).slice(0, 48);
}
