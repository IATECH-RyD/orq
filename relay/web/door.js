// The door (protocol §10). Holding this phone's credential is not enough to get in: whoever enters has
// to prove, with the fingerprint or the device's lock, that the phone is in their hand. The proof is a
// signature made by a key that lives in the phone's hardware and cannot be copied out of it:
//
//   - in a browser, a WebAuthn platform credential (a passkey bound to this device);
//   - inside the Android app, a key of the system's key store, through the bridge.
//
// The relay sends a challenge; this module answers with the frame that registers the key (once, right
// after pairing) or proves it.

import { b64urlToBytes, bytesToB64url } from './keys.js';
import * as native from './native.js';

const enc = new TextEncoder();

export class DoorError extends Error {
  /** `code`: `unsupported`, `closed` (no key and none may be made), `cancelled` or `failed`. */
  constructor(code, message) {
    super(message);
    this.name = 'DoorError';
    this.code = code;
  }
}

/** Can this browser (or the app) hold a door key at all? */
export async function supported() {
  if (native.present) return true;
  try {
    if (!(window.PublicKeyCredential && navigator.credentials)) return false;
    // some browsers never answer this question; not knowing must not hold the page
    const late = new Promise((resolve) => setTimeout(() => resolve(true), 1500));
    return !!(await Promise.race([PublicKeyCredential.isUserVerifyingPlatformAuthenticatorAvailable(), late]));
  } catch {
    return false;
  }
}

function refused(err) {
  const name = err && err.name;
  if (name === 'NotAllowedError' || name === 'AbortError') {
    return new DoorError('cancelled', 'No se confirmó la huella. Toca «Entrar» para probar otra vez.');
  }
  if (name === 'InvalidStateError') return new DoorError('failed', 'Este teléfono ya tenía una llave para este relé. Emparéjalo de nuevo.');
  if (name === 'SecurityError') return new DoorError('failed', 'El navegador no deja usar la huella en esta dirección.');
  return new DoorError('failed', (err && err.message) || 'No se pudo usar la huella.');
}

/**
 * Answer the relay's `door` frame. Returns the frame to send back. Throws `DoorError`.
 * `door`: `{challenge, rp, registered: [{id, kind}], may_register}`; `dev`: this device's id.
 */
export async function prove(door, dev) {
  const challenge = String(door.challenge || '');
  const rp = String(door.rp || '');
  const registered = Array.isArray(door.registered) ? door.registered : [];
  const kind = native.present ? 'app' : 'webauthn';
  const mine = registered.filter((r) => r && r.kind === kind && typeof r.id === 'string');
  const closed = () => new DoorError('closed', registered.length
    ? 'La llave de este teléfono se guardó en otro sitio (el navegador o la app). Empareja este de nuevo: orq rc pair.'
    : 'Este teléfono se emparejó sin guardar su llave y el plazo pasó. Emparéjalo de nuevo: orq rc pair.');

  if (native.present) {
    const mode = mine.length ? 'assert' : door.may_register ? 'register' : '';
    if (!mode) throw closed();
    let got;
    try {
      got = await native.door(mode, rp, challenge);
    } catch (err) {
      throw new DoorError('cancelled', (err && err.message) || 'No se confirmó la huella.');
    }
    return mode === 'register'
      ? { t: 'door', register: { kind: 'app', id: String(got.key_id), spki: String(got.spki), sig: String(got.sig) } }
      : { t: 'door', assert: { kind: 'app', id: String(got.key_id), sig: String(got.sig) } };
  }

  if (!(await supported())) {
    throw new DoorError('unsupported', 'Este navegador no puede guardar una llave con huella o bloqueo de pantalla. '
      + 'Usa la app de Android o un navegador con passkeys.');
  }
  const bytes = b64urlToBytes(challenge);
  if (mine.length) {
    let cred;
    try {
      cred = await navigator.credentials.get({ publicKey: {
        challenge: bytes, rpId: rp, timeout: 110000, userVerification: 'required',
        allowCredentials: mine.map((r) => ({ type: 'public-key', id: b64urlToBytes(r.id), transports: ['internal'] })),
      } });
    } catch (err) {
      throw refused(err);
    }
    const r = cred.response;
    return { t: 'door', assert: {
      kind: 'webauthn', id: bytesToB64url(cred.rawId), auth_data: bytesToB64url(r.authenticatorData),
      client_data: bytesToB64url(r.clientDataJSON), sig: bytesToB64url(r.signature),
    } };
  }
  if (!door.may_register) throw closed();
  let cred;
  try {
    cred = await navigator.credentials.create({ publicKey: {
      rp: { id: rp, name: 'orq' },
      user: { id: enc.encode(dev), name: 'orq', displayName: 'orq' },
      challenge: bytes, timeout: 110000, attestation: 'none',
      pubKeyCredParams: [{ type: 'public-key', alg: -7 }, { type: 'public-key', alg: -257 }],
      authenticatorSelection: { authenticatorAttachment: 'platform', userVerification: 'required', residentKey: 'discouraged' },
    } });
  } catch (err) {
    throw refused(err);
  }
  const r = cred.response;
  if (typeof r.getPublicKey !== 'function' || typeof r.getAuthenticatorData !== 'function') {
    throw new DoorError('unsupported', 'Este navegador es demasiado antiguo para guardar la llave. Actualízalo o usa la app.');
  }
  const spki = r.getPublicKey();
  if (!spki) throw new DoorError('unsupported', 'El teléfono eligió un tipo de llave que orq no usa.');
  return { t: 'door', register: {
    kind: 'webauthn', id: bytesToB64url(cred.rawId), alg: r.getPublicKeyAlgorithm(), spki: bytesToB64url(spki),
    auth_data: bytesToB64url(r.getAuthenticatorData()), client_data: bytesToB64url(r.clientDataJSON),
  } };
}
