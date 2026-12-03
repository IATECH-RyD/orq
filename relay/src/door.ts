/** The door (protocol, section 10): checking that whoever comes in holds the phone and its fingerprint.
 *
 * The proof is a signature made by a key that lives in the phone's hardware. Two kinds:
 *
 * - `webauthn`, from a browser: `authenticatorData` and `clientDataJSON` as WebAuthn defines them, and a
 *   signature over `authenticatorData || SHA-256(clientDataJSON)`, ES256 or RS256;
 * - `app`, from the Android app: a P-256 signature over a line of text that names the relay and the
 *   challenge.
 *
 * Everything here is pure: bytes in, a verdict out. No database, no clock, no socket; the core decides
 * when a challenge exists and what a good proof earns. Only WebCrypto is used, so nothing is installed.
 *
 * What comes in was written by whoever is at the other end of the socket, so every length is bounded
 * before anything is decoded and every structure is read strictly: a signature or a key with one byte
 * out of place is refused, not repaired.
 */

export type DoorKind = "webauthn" | "app";

/** COSE algorithm numbers: ES256 and RS256. */
export const ES256 = -7;
export const RS256 = -257;
export type DoorAlg = typeof ES256 | typeof RS256;

/** A door key as the relay keeps it. `spki` is the public key, DER in base64url. */
export interface DoorKey {
  id: string;
  kind: DoorKind;
  alg: DoorAlg;
  spki: string;
}

/** What a proof must be about: this relay, this challenge. */
export interface DoorContext {
  /** The relay's host name: the WebAuthn relying party. */
  rp: string;
  /** The relay's origin (`https://host`). */
  origin: string;
  /** The challenge this socket was given: 43 base64url characters. */
  challenge: string;
}

/** Bytes, at most, of each thing a proof carries (decoded). */
export const DOOR_SIZES = {
  /** A WebAuthn credential id is at most 1023 bytes. */
  id: 1023,
  /** `authenticatorData`: 37 bytes, plus the credential and its key when registering. */
  authData: 4096,
  clientData: 4096,
  /** An RSA key of 8192 bits fits in 1062 bytes. */
  spki: 1200,
  /** An RS256 signature with that same key. */
  sig: 1024,
} as const;

export const RSA_MIN_BITS = 2048;
export const RSA_MAX_BITS = 8192;

const RE_B64U = /^[A-Za-z0-9_-]*$/;
const RE_APP_ID = /^[0-9a-f]{16}$/;
const RE_WEBAUTHN_ID = /^[A-Za-z0-9_-]{1,1364}$/; // 1023 bytes

const utf8 = (text: string): Uint8Array => new TextEncoder().encode(text);

export function toBase64url(bytes: Uint8Array): string {
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

/** Base64url without padding, read strictly: only its alphabet, a length that can exist, no stray bits
 * at the end (so that each value has exactly one spelling), and at most `max` bytes. null otherwise. */
export function fromBase64url(text: unknown, max: number): Uint8Array | null {
  if (typeof text !== "string" || text.length === 0) return null;
  if (text.length > Math.ceil((max * 4) / 3) + 2 || text.length % 4 === 1 || !RE_B64U.test(text)) return null;
  let binary: string;
  try {
    binary = atob(text.replace(/-/g, "+").replace(/_/g, "/") + "=".repeat((4 - (text.length % 4)) % 4));
  } catch {
    return null;
  }
  if (binary.length > max) return null;
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
  return toBase64url(bytes) === text ? bytes : null;
}

function sameBytes(a: Uint8Array, b: Uint8Array): boolean {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a[i] ^ b[i];
  return diff === 0;
}

async function sha256(bytes: Uint8Array): Promise<Uint8Array> {
  return new Uint8Array(await crypto.subtle.digest("SHA-256", bytes as BufferSource));
}

// ---- DER ----------------------------------------------------------------------------------------

interface Tlv {
  tag: number;
  /** Where the value starts and ends (exclusive) in the buffer it was read from. */
  start: number;
  end: number;
}

/** One DER element at `at`, which must fit before `limit`. Lengths must be written the one way DER
 * allows: the short form below 128, and otherwise the fewest bytes that hold them. */
function readTlv(der: Uint8Array, at: number, limit: number): Tlv | null {
  if (at + 2 > limit) return null;
  const tag = der[at];
  const first = der[at + 1];
  let length: number;
  let start = at + 2;
  if (first < 0x80) {
    length = first;
  } else {
    const count = first & 0x7f;
    if (count === 0 || count > 2 || start + count > limit) return null; // indefinite, or absurdly long
    length = 0;
    for (let i = 0; i < count; i++) length = (length << 8) | der[start + i];
    start += count;
    if (length < 0x80 || (count === 2 && length < 0x100)) return null; // not the shortest form
  }
  const end = start + length;
  return end <= limit ? { tag, start, end } : null;
}

/** A positive DER INTEGER, without its sign byte. null if it is negative, zero, or padded. */
function positiveInteger(der: Uint8Array, tlv: Tlv): Uint8Array | null {
  if (tlv.tag !== 0x02) return null;
  let start = tlv.start;
  const length = tlv.end - tlv.start;
  if (length === 0) return null;
  if (der[start] & 0x80) return null; // negative
  if (der[start] === 0x00) {
    if (length === 1) return null; // zero
    if (!(der[start + 1] & 0x80)) return null; // a zero in front that is not needed
    start += 1;
  }
  return der.subarray(start, tlv.end);
}

/** An ECDSA signature as it travels (DER: `SEQUENCE { INTEGER r, INTEGER s }`) turned into what WebCrypto
 * wants: `r || s`, each padded with zeros on the left to `size` bytes. null for anything that is not
 * exactly one such sequence: trailing bytes, a negative or padded number, one too long for the curve. */
export function derToRaw(der: Uint8Array, size = 32): Uint8Array | null {
  const sequence = readTlv(der, 0, der.length);
  if (!sequence || sequence.tag !== 0x30 || sequence.end !== der.length) return null;
  const first = readTlv(der, sequence.start, sequence.end);
  if (!first) return null;
  const second = readTlv(der, first.end, sequence.end);
  if (!second || second.end !== sequence.end) return null;
  const r = positiveInteger(der, first);
  const s = positiveInteger(der, second);
  if (!r || !s || r.length > size || s.length > size) return null;
  const raw = new Uint8Array(size * 2);
  raw.set(r, size - r.length);
  raw.set(s, size * 2 - s.length);
  return raw;
}

/** `SubjectPublicKeyInfo` of a P-256 key, up to the point itself: id-ecPublicKey, prime256v1, and a BIT
 * STRING of 66 bytes that starts with no unused bits. What follows is `04 || X || Y`. */
const P256_PREFIX = Uint8Array.from([
  0x30, 0x59, 0x30, 0x13, 0x06, 0x07, 0x2a, 0x86, 0x48, 0xce, 0x3d, 0x02, 0x01, 0x06, 0x08, 0x2a, 0x86, 0x48, 0xce, 0x3d, 0x03, 0x01, 0x07, 0x03, 0x42, 0x00,
]);
/** `AlgorithmIdentifier` of a plain RSA key: rsaEncryption with NULL parameters. */
const RSA_ALGORITHM = Uint8Array.from([0x30, 0x0d, 0x06, 0x09, 0x2a, 0x86, 0x48, 0x86, 0xf7, 0x0d, 0x01, 0x01, 0x01, 0x05, 0x00]);

const P256_P = 0xffffffff00000001000000000000000000000000ffffffffffffffffffffffffn;
const P256_B = 0x5ac635d8aa3a93e7b3ebbd55769886bc651d06b0cc53b0f63bce3c3e27d2604bn;

/** Is `X || Y` (64 bytes) a point of P-256? Checked here rather than left to the runtime's importer, so
 * that what the door takes for a key does not depend on which runtime it runs on. */
function onP256(point: Uint8Array): boolean {
  const number = (bytes: Uint8Array): bigint => BigInt(`0x${Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("")}`);
  const x = number(point.subarray(0, 32));
  const y = number(point.subarray(32, 64));
  if (x >= P256_P || y >= P256_P) return false;
  return (y * y - (x * x * x - 3n * x + P256_B)) % P256_P === 0n;
}

export type SpkiKind = { type: "P-256" } | { type: "RSA"; bits: number };

/** What kind of public key this `SubjectPublicKeyInfo` holds, read byte by byte rather than trusting
 * whatever the runtime's importer happens to accept: a P-256 point, uncompressed, or an RSA key with its
 * size. null for any other curve or algorithm, and for anything with a byte to spare. */
export function inspectSpki(spki: Uint8Array): SpkiKind | null {
  if (spki.length === P256_PREFIX.length + 65) {
    const point = spki.subarray(P256_PREFIX.length);
    return sameBytes(spki.subarray(0, P256_PREFIX.length), P256_PREFIX) && point[0] === 0x04 && onP256(point.subarray(1)) ? { type: "P-256" } : null;
  }
  const outer = readTlv(spki, 0, spki.length);
  if (!outer || outer.tag !== 0x30 || outer.end !== spki.length) return null;
  const algorithm = readTlv(spki, outer.start, outer.end);
  if (!algorithm || !sameBytes(spki.subarray(outer.start, algorithm.end), RSA_ALGORITHM)) return null;
  const bits = readTlv(spki, algorithm.end, outer.end);
  if (!bits || bits.tag !== 0x03 || bits.end !== outer.end || bits.end - bits.start < 2 || spki[bits.start] !== 0x00) return null;
  const key = readTlv(spki, bits.start + 1, bits.end);
  if (!key || key.tag !== 0x30 || key.end !== bits.end) return null;
  const n = readTlv(spki, key.start, key.end);
  if (!n) return null;
  const e = readTlv(spki, n.end, key.end);
  if (!e || e.end !== key.end) return null;
  const modulus = positiveInteger(spki, n);
  const exponent = positiveInteger(spki, e);
  if (!modulus || !exponent) return null;
  // The usual exponent or a larger odd one. A tiny exponent is what the old signature forgeries needed.
  if (exponent.length > 4 || !(exponent[exponent.length - 1] & 1)) return null;
  let value = 0;
  for (const byte of exponent) value = value * 256 + byte;
  if (value < 65537) return null;
  if (!(modulus[modulus.length - 1] & 1)) return null; // an even modulus is not a key
  const size = (modulus.length - 1) * 8 + (32 - Math.clz32(modulus[0]));
  return { type: "RSA", bits: size };
}

/** Is this the public key of an algorithm the door takes? P-256 for ES256, RSA of 2048 bits or more for
 * RS256, and nothing else. */
export function acceptableSpki(spki: Uint8Array, alg: DoorAlg): boolean {
  const kind = inspectSpki(spki);
  if (!kind) return false;
  if (alg === ES256) return kind.type === "P-256";
  return kind.type === "RSA" && kind.bits >= RSA_MIN_BITS && kind.bits <= RSA_MAX_BITS;
}

async function importKey(spki: Uint8Array, alg: DoorAlg): Promise<CryptoKey | null> {
  if (!acceptableSpki(spki, alg)) return null;
  try {
    const algorithm = alg === ES256 ? { name: "ECDSA", namedCurve: "P-256" } : { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" };
    return await crypto.subtle.importKey("spki", spki as BufferSource, algorithm, false, ["verify"]);
  } catch {
    return null; // a point that is not on the curve, a key the runtime will not take
  }
}

/** Does `signature` (as it came: DER for ES256, the plain number for RS256) sign `data` with this key? */
async function signed(spki: Uint8Array, alg: DoorAlg, signature: Uint8Array, data: Uint8Array): Promise<boolean> {
  const key = await importKey(spki, alg);
  if (!key) return false;
  try {
    if (alg === ES256) {
      const raw = derToRaw(signature);
      if (!raw) return false;
      return await crypto.subtle.verify({ name: "ECDSA", hash: "SHA-256" }, key, raw as BufferSource, data as BufferSource);
    }
    return await crypto.subtle.verify({ name: "RSASSA-PKCS1-v1_5" }, key, signature as BufferSource, data as BufferSource);
  } catch {
    return false;
  }
}

// ---- WebAuthn -----------------------------------------------------------------------------------

const FLAG_USER_PRESENT = 0x01;
const FLAG_USER_VERIFIED = 0x04;

/** `clientDataJSON`: the browser's own account of what it was asked to sign and by which page. */
function clientDataSays(bytes: Uint8Array, type: "webauthn.create" | "webauthn.get", context: DoorContext): boolean {
  let data: unknown;
  try {
    data = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes));
  } catch {
    return false;
  }
  if (typeof data !== "object" || data === null || Array.isArray(data)) return false;
  const said = data as Record<string, unknown>;
  if (said.type !== type) return false;
  if (typeof said.challenge !== "string" || !sameBytes(utf8(said.challenge), utf8(context.challenge))) return false;
  if (said.origin !== context.origin) return false;
  return said.crossOrigin !== true; // asked for from inside another site's frame: not this app
}

/** `authenticatorData`: for this relay, with the person present and verified (fingerprint, face or the
 * device's lock). */
async function authDataSays(bytes: Uint8Array, context: DoorContext): Promise<boolean> {
  if (bytes.length < 37) return false;
  if (!sameBytes(bytes.subarray(0, 32), await sha256(utf8(context.rp)))) return false;
  const flags = bytes[32];
  return (flags & FLAG_USER_PRESENT) !== 0 && (flags & FLAG_USER_VERIFIED) !== 0;
}

function record(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null && !Array.isArray(value) ? (value as Record<string, unknown>) : null;
}

/** The line the Android app signs. */
function appMessage(mode: "register" | "assert", context: DoorContext): Uint8Array {
  return utf8(`orq-door-1\n${mode}\n${context.rp}\n${context.challenge}`);
}

/** A `register` reply. The key to keep if everything the protocol lists holds; null otherwise.
 *
 * For `webauthn` nothing in a registration is signed (the protocol asks for no attestation), so this is
 * trust on first use: what is checked is that the browser says it made the key for this relay and this
 * challenge, with the person verified, and that the key is of a kind the door takes. For `app` the reply
 * is signed with the new key itself, which proves the app holds it. */
export async function checkRegister(context: DoorContext, reply: unknown): Promise<DoorKey | null> {
  const r = record(reply);
  if (!r) return null;
  if (r.kind === "app") {
    if (typeof r.id !== "string" || !RE_APP_ID.test(r.id)) return null;
    const spki = fromBase64url(r.spki, DOOR_SIZES.spki);
    const sig = fromBase64url(r.sig, DOOR_SIZES.sig);
    if (!spki || !sig) return null;
    if (!(await signed(spki, ES256, sig, appMessage("register", context)))) return null;
    return { id: r.id, kind: "app", alg: ES256, spki: toBase64url(spki) };
  }
  if (r.kind === "webauthn") {
    if (typeof r.id !== "string" || !RE_WEBAUTHN_ID.test(r.id) || !fromBase64url(r.id, DOOR_SIZES.id)) return null;
    if (r.alg !== ES256 && r.alg !== RS256) return null;
    const spki = fromBase64url(r.spki, DOOR_SIZES.spki);
    const authData = fromBase64url(r.auth_data, DOOR_SIZES.authData);
    const clientData = fromBase64url(r.client_data, DOOR_SIZES.clientData);
    if (!spki || !authData || !clientData) return null;
    if (!clientDataSays(clientData, "webauthn.create", context)) return null;
    if (!(await authDataSays(authData, context))) return null;
    if (!(await importKey(spki, r.alg))) return null;
    return { id: r.id, kind: "webauthn", alg: r.alg, spki: toBase64url(spki) };
  }
  return null;
}

/** The id and kind an `assert` reply names, so that the core can look the key up; null if it names none. */
export function assertedKey(reply: unknown): { id: string; kind: DoorKind } | null {
  const r = record(reply);
  if (!r || typeof r.id !== "string") return null;
  if (r.kind === "app") return RE_APP_ID.test(r.id) ? { id: r.id, kind: "app" } : null;
  if (r.kind === "webauthn") return RE_WEBAUTHN_ID.test(r.id) ? { id: r.id, kind: "webauthn" } : null;
  return null;
}

/** An `assert` reply, against the key that was registered under the id it names. */
export async function checkAssert(context: DoorContext, reply: unknown, key: DoorKey): Promise<boolean> {
  const r = record(reply);
  if (!r || r.kind !== key.kind || r.id !== key.id) return false;
  const spki = fromBase64url(key.spki, DOOR_SIZES.spki);
  const sig = fromBase64url(r.sig, DOOR_SIZES.sig);
  if (!spki || !sig) return false;
  if (key.kind === "app") return key.alg === ES256 && signed(spki, ES256, sig, appMessage("assert", context));
  const authData = fromBase64url(r.auth_data, DOOR_SIZES.authData);
  const clientData = fromBase64url(r.client_data, DOOR_SIZES.clientData);
  if (!authData || !clientData) return false;
  if (!clientDataSays(clientData, "webauthn.get", context)) return false;
  if (!(await authDataSays(authData, context))) return false;
  const hash = await sha256(clientData);
  const data = new Uint8Array(authData.length + hash.length);
  data.set(authData, 0);
  data.set(hash, authData.length);
  return signed(spki, key.alg, sig, data);
}
