/** A phone's door keys, for the tests: what a browser's platform authenticator (WebAuthn) and the
 * Android app's key store would produce, made with WebCrypto. The keys, the `authenticatorData`, the
 * `clientDataJSON` and the signatures are real; only the hardware is missing.
 *
 * Every method takes `twist`, which bends one thing at a time, so that each test can be wrong in
 * exactly one way.
 */

export const RP = "orq.ejemplo.net";
export const ORIGIN = "https://orq.ejemplo.net";

const utf8 = (text: string): Uint8Array => new TextEncoder().encode(text);

export function b64u(bytes: Uint8Array): string {
  return Buffer.from(bytes).toString("base64url");
}

export function unb64u(text: string): Uint8Array {
  return new Uint8Array(Buffer.from(text, "base64url"));
}

function join(...parts: Uint8Array[]): Uint8Array {
  const whole = new Uint8Array(parts.reduce((sum, part) => sum + part.length, 0));
  let at = 0;
  for (const part of parts) {
    whole.set(part, at);
    at += part.length;
  }
  return whole;
}

async function sha256(bytes: Uint8Array): Promise<Uint8Array> {
  return new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
}

function derInteger(bytes: Uint8Array): Uint8Array {
  let start = 0;
  while (start < bytes.length - 1 && bytes[start] === 0) start += 1;
  const body = bytes.subarray(start);
  const padded = body[0] & 0x80 ? join(Uint8Array.of(0), body) : body;
  return join(Uint8Array.of(0x02, padded.length), padded);
}

/** `r || s` (what WebCrypto signs) as the DER an authenticator sends. */
export function rawToDer(raw: Uint8Array): Uint8Array {
  const half = raw.length / 2;
  const body = join(derInteger(raw.subarray(0, half)), derInteger(raw.subarray(half)));
  return join(Uint8Array.of(0x30, body.length), body);
}

export interface Twist {
  /** What the browser says it was asked to sign, and by whom. */
  type?: string;
  challenge?: string;
  origin?: string;
  crossOrigin?: boolean;
  /** The relying party the authenticator made the data for. */
  rp?: string;
  /** The flags byte of `authenticatorData` (0x01 present, 0x04 verified, 0x40 with a credential). */
  flags?: number;
  /** Another key signs instead. */
  signer?: DoorKeyPair;
  /** Bend the signature after it is made. */
  signature?: (der: Uint8Array) => Uint8Array;
  /** Any field of the reply, replaced as it leaves. */
  reply?: Record<string, unknown>;
}

type Alg = -7 | -257;

/** A key pair and how to sign with it as its algorithm travels: DER for P-256, the plain number for RSA. */
export class DoorKeyPair {
  readonly alg: Alg;
  readonly spki: string;
  private readonly key: CryptoKey;

  private constructor(alg: Alg, spki: string, key: CryptoKey) {
    this.alg = alg;
    this.spki = spki;
    this.key = key;
  }

  static async p256(curve = "P-256"): Promise<DoorKeyPair> {
    const pair = (await crypto.subtle.generateKey({ name: "ECDSA", namedCurve: curve }, true, ["sign", "verify"])) as CryptoKeyPair;
    return new DoorKeyPair(-7, b64u(new Uint8Array(await crypto.subtle.exportKey("spki", pair.publicKey))), pair.privateKey);
  }

  static async rsa(bits = 2048): Promise<DoorKeyPair> {
    const pair = (await crypto.subtle.generateKey(
      { name: "RSASSA-PKCS1-v1_5", modulusLength: bits, publicExponent: Uint8Array.of(1, 0, 1), hash: "SHA-256" }, true, ["sign", "verify"])) as CryptoKeyPair;
    return new DoorKeyPair(-257, b64u(new Uint8Array(await crypto.subtle.exportKey("spki", pair.publicKey))), pair.privateKey);
  }

  async sign(data: Uint8Array): Promise<Uint8Array> {
    if (this.alg === -257) return new Uint8Array(await crypto.subtle.sign({ name: "RSASSA-PKCS1-v1_5" }, this.key, data));
    return rawToDer(new Uint8Array(await crypto.subtle.sign({ name: "ECDSA", hash: "SHA-256" }, this.key, data)));
  }
}

async function authData(rp: string, flags: number, credential?: Uint8Array): Promise<Uint8Array> {
  const head = join(await sha256(utf8(rp)), Uint8Array.of(flags), Uint8Array.of(0, 0, 0, 7)); // rpIdHash, flags, counter
  if (!credential) return head;
  // attested credential data: AAGUID, the id's length, the id, and a COSE key the relay does not read
  return join(head, new Uint8Array(16), Uint8Array.of(credential.length >> 8, credential.length & 0xff), credential, Uint8Array.of(0xa5, 0x01, 0x02, 0x03, 0x26));
}

function clientData(type: string, challenge: string, twist: Twist): Uint8Array {
  return utf8(JSON.stringify({
    type: twist.type ?? type, challenge: twist.challenge ?? challenge, origin: twist.origin ?? ORIGIN, crossOrigin: twist.crossOrigin ?? false,
  }));
}

/** A browser's passkey on the phone itself. */
export class WebAuthnKey {
  readonly id: string;
  readonly pair: DoorKeyPair;

  private constructor(id: string, pair: DoorKeyPair) {
    this.id = id;
    this.pair = pair;
  }

  static async create(alg: Alg = -7, pair?: DoorKeyPair): Promise<WebAuthnKey> {
    const id = b64u(crypto.getRandomValues(new Uint8Array(32)));
    return new WebAuthnKey(id, pair ?? (alg === -7 ? await DoorKeyPair.p256() : await DoorKeyPair.rsa()));
  }

  /** What `navigator.credentials.create` gives, as the client sends it. */
  async register(challenge: string, twist: Twist = {}): Promise<Record<string, unknown>> {
    const data = await authData(twist.rp ?? RP, twist.flags ?? 0x45, unb64u(this.id));
    return {
      register: {
        kind: "webauthn", id: this.id, alg: this.pair.alg, spki: this.pair.spki,
        auth_data: b64u(data), client_data: b64u(clientData("webauthn.create", challenge, twist)), ...(twist.reply ?? {}),
      },
    };
  }

  /** What `navigator.credentials.get` gives. */
  async assert(challenge: string, twist: Twist = {}): Promise<Record<string, unknown>> {
    const data = await authData(twist.rp ?? RP, twist.flags ?? 0x05);
    const client = clientData("webauthn.get", challenge, twist);
    let signature = await (twist.signer ?? this.pair).sign(join(data, await sha256(client)));
    if (twist.signature) signature = twist.signature(signature);
    return {
      assert: { kind: "webauthn", id: this.id, auth_data: b64u(data), client_data: b64u(client), sig: b64u(signature), ...(twist.reply ?? {}) },
    };
  }
}

/** The Android app's key, in the phone's key store. */
export class AppKey {
  readonly id: string;
  readonly pair: DoorKeyPair;

  private constructor(id: string, pair: DoorKeyPair) {
    this.id = id;
    this.pair = pair;
  }

  static async create(pair?: DoorKeyPair): Promise<AppKey> {
    const id = Buffer.from(crypto.getRandomValues(new Uint8Array(8))).toString("hex");
    return new AppKey(id, pair ?? (await DoorKeyPair.p256()));
  }

  private async sign(mode: string, challenge: string, twist: Twist): Promise<string> {
    const message = utf8(`orq-door-1\n${mode}\n${twist.rp ?? RP}\n${twist.challenge ?? challenge}`);
    let signature = await (twist.signer ?? this.pair).sign(message);
    if (twist.signature) signature = twist.signature(signature);
    return b64u(signature);
  }

  async register(challenge: string, twist: Twist = {}): Promise<Record<string, unknown>> {
    return { register: { kind: "app", id: this.id, spki: this.pair.spki, sig: await this.sign("register", challenge, twist), ...(twist.reply ?? {}) } };
  }

  async assert(challenge: string, twist: Twist = {}): Promise<Record<string, unknown>> {
    return { assert: { kind: "app", id: this.id, sig: await this.sign("assert", challenge, twist), ...(twist.reply ?? {}) } };
  }
}
