// What is closed end to end (protocol §2, §5, §6): the relay carries it and keeps it without being able
// to read it. Everything is AES-256-GCM from WebCrypto, with keys the page can use but cannot read.
//
//   E   the phone's own key, from the pairing secret: closes its orders, opens the house key
//   MK  the house key, wrapped for this phone by the PC: everything the PC sends derives from it
//   CK  HMAC(MK, "orq-rc-2 boot\n" + boot): the PC's messages of one start, nonce = a counter

import { b64urlToBytes, bytesToB64url } from './keys.js';

const enc = new TextEncoder();
const dec = new TextDecoder('utf-8', { fatal: true });
const TAG = 16;
const CHUNK = 1024 * 1024;
const MAGIC = [0x4f, 0x52, 0x51, 0x46, 0x32, 0x0a];   // "ORQF2\n"
const HEAD = MAGIC.length + 16;
/** A delivery bigger than this is not opened in memory (protocol §6). */
export const FILE_LIMIT = 256 * 1024 * 1024;

export class SealError extends Error {
  constructor(message = 'No se pudo abrir: no es de este ordenador o llegó alterado.') {
    super(message);
    this.name = 'SealError';
  }
}

const aes = (raw, usages) => crypto.subtle.importKey('raw', raw, 'AES-GCM', false, usages);

/** A key for one purpose, derived from an HMAC key the page cannot read. */
async function derived(hmacKey, label, usages = ['decrypt']) {
  const raw = new Uint8Array(await crypto.subtle.sign('HMAC', hmacKey, enc.encode(label)));
  try {
    return await aes(raw, usages);
  } finally {
    raw.fill(0);
  }
}

async function openBytes(key, bytes, aad) {
  if (bytes.length < 12 + TAG) throw new SealError();
  try {
    const clear = await crypto.subtle.decrypt(
      { name: 'AES-GCM', iv: bytes.subarray(0, 12), additionalData: enc.encode(aad), tagLength: 128 }, key, bytes.subarray(12));
    return new Uint8Array(clear);
  } catch {
    throw new SealError();
  }
}

/** Open `base64url(nonce || ciphertext || tag)`. Returns the clear bytes and the nonce it came with. */
export async function open(key, sealed, aad) {
  let bytes;
  try {
    bytes = b64urlToBytes(sealed);
  } catch {
    throw new SealError();
  }
  return { bytes: await openBytes(key, bytes, aad), nonce: bytes.slice(0, 12) };
}

/** Close with a random nonce: only for keys that close few things (this phone's orders). */
export async function close(key, bytes, aad, nonce = crypto.getRandomValues(new Uint8Array(12))) {
  const sealed = new Uint8Array(await crypto.subtle.encrypt(
    { name: 'AES-GCM', iv: nonce, additionalData: enc.encode(aad), tagLength: 128 }, key, bytes));
  const out = new Uint8Array(12 + sealed.length);
  out.set(nonce);
  out.set(sealed, 12);
  return bytesToB64url(out);
}

/** An order's body as it travels (protocol §5). */
export const closeOrder = (sealKey, sid, dev, n, text, nonce) =>
  close(sealKey, enc.encode(text), 'orq-rc-2 order\n' + sid + '\n' + dev + '\n' + n, nonce);

/**
 * The house key out of its wrap, as an HMAC key the page cannot read. `key` is what the relay hands over:
 * `{pc, kid, wrap}`. Throws `SealError` if the wrap is not for this phone.
 */
export async function openWrap(sealKey, dev, key) {
  const pc = String(key.pc || '');
  const kid = String(key.kid || '');
  if (!/^[0-9a-f]{12}$/.test(pc) || !/^[0-9a-f]{8}$/.test(kid)) throw new SealError();
  const { bytes } = await open(sealKey, String(key.wrap || ''), 'orq-rc-2 wrap\n' + pc + '\n' + dev + '\n' + kid);
  try {
    if (bytes.length !== 32) throw new SealError();
    const mk = await crypto.subtle.importKey('raw', bytes, { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
    return { pc, kid, mk };
  } finally {
    bytes.fill(0);
  }
}

/** What can be opened with a house key `{pc, kid, mk}`. */
export function house({ pc, kid, mk }) {
  const boots = new Map();    // boot -> promise of its key
  let cardKey = null;

  function bootKey(boot) {
    let key = boots.get(boot);
    if (!key) {
      key = derived(mk, 'orq-rc-2 boot\n' + boot);
      boots.set(boot, key);
      if (boots.size > 16) boots.delete(boots.keys().next().value);
    }
    return key;
  }

  return {
    pc,
    kid,

    /** Is this envelope closed with this house key? (After a rotation, old ones are not.) */
    mine: (envelope) => String((envelope && envelope.k) || '').split('.')[0] === kid,

    /** Open one of the PC's envelopes. Returns the message, the envelope's `k` and its counter. */
    async envelope(sid, envelope) {
      const k = String(envelope.k || '');
      const [itsKid, boot] = k.split('.');
      if (itsKid !== kid || !/^[0-9a-f]{16}$/.test(boot || '')) throw new SealError();
      const { bytes, nonce } = await open(await bootKey(boot), String(envelope.c || ''), 'orq-rc-2 msg\n' + sid + '\n' + k);
      const view = new DataView(nonce.buffer);
      let message;
      try {
        message = JSON.parse(dec.decode(bytes));
      } catch {
        throw new SealError();
      }
      if (!message || typeof message !== 'object' || Array.isArray(message)) throw new SealError();
      return { message, k, counter: view.getUint32(4) * 2 ** 32 + view.getUint32(8) };
    },

    /** What a session shows in the list: `{name, project, home}` (home: the session of orq rc home). */
    async card(sid, sealed) {
      cardKey = cardKey || derived(mk, 'orq-rc-2 card');
      const { bytes } = await open(await cardKey, sealed, 'orq-rc-2 card\n' + sid);
      const card = JSON.parse(dec.decode(bytes));
      return { name: String(card.name || ''), project: String(card.project || ''), home: card.home === true };
    },

    /**
     * Open a delivery as it downloads (protocol §6): `source` is a `ReadableStream` of the sealed bytes.
     * Returns the clear pieces, ready for a `Blob`. A cut or altered file throws; nothing of it is returned.
     */
    async file(source, limit = FILE_LIMIT) {
      const reader = source.getReader();
      let buf = new Uint8Array(0);
      let key = null;
      let index = 0;
      let total = 0;
      const out = [];
      const piece = async (bytes, last) => {
        const iv = new Uint8Array(12);
        const view = new DataView(iv.buffer);
        view.setUint32(0, last ? 1 : 0);
        view.setUint32(4, Math.floor(index / 2 ** 32));
        view.setUint32(8, index >>> 0);
        index += 1;
        try {
          const clear = await crypto.subtle.decrypt({ name: 'AES-GCM', iv, additionalData: enc.encode('orq-rc-2 file'), tagLength: 128 }, key, bytes);
          total += clear.byteLength;
          out.push(clear);
        } catch {
          throw new SealError('El archivo llegó cortado o no es de este ordenador.');
        }
      };
      try {
        for (;;) {
          const { value, done } = await reader.read();
          if (value && value.length) {
            const joined = new Uint8Array(buf.length + value.length);
            joined.set(buf);
            joined.set(value, buf.length);
            buf = joined;
          }
          if (!key && buf.length >= HEAD) {
            if (MAGIC.some((b, i) => buf[i] !== b)) throw new SealError('Eso no es una entrega de orq.');
            let salt = '';
            for (const b of buf.subarray(MAGIC.length, HEAD)) salt += b.toString(16).padStart(2, '0');
            key = await derived(mk, 'orq-rc-2 file\n' + salt);
            buf = buf.subarray(HEAD);
          }
          // a piece is known not to be the last one only while more than a whole piece is waiting
          while (key && buf.length > CHUNK + TAG) {
            await piece(buf.subarray(0, CHUNK + TAG), false);
            buf = buf.subarray(CHUNK + TAG);
            if (total > limit) throw new SealError('Es demasiado grande para abrirlo en el teléfono: míralo en el ordenador.');
          }
          if (done) break;
        }
        if (!key || buf.length < TAG) throw new SealError('El archivo llegó cortado o no es de este ordenador.');
        await piece(buf, true);
        return out;
      } finally {
        reader.cancel().catch(() => {});
      }
    },
  };
}
