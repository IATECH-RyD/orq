/** Waking the phone: Web Push with VAPID (RFC 8292), signed with what WebCrypto ships.
 *
 * The push carries **no payload**: the browser's servers (Google's, Mozilla's, Apple's) learn that the
 * relay has something for that phone and nothing else, not even a title. The service worker then asks
 * the relay itself (`GET /notices`). No payload also means no RFC 8291 encryption to implement.
 *
 * The relay identifies itself to those servers with a JWT (ES256) whose `sub` is its own public URL,
 * never an e-mail address.
 */

export interface VapidKeys {
  /** The application server key the browser subscribes with: the P-256 point, 65 bytes, base64url. */
  publicKey: string;
  privateJwk: JsonWebKey;
}

const ALGORITHM = { name: "ECDSA", namedCurve: "P-256" } as const;
/** How long a token says it is good for. The RFC allows up to 24 h. */
const TOKEN_S = 12 * 60 * 60;
/** A cached token is reused until this close to its end. */
const RENEW_S = 60 * 60;
const PUSH_TIMEOUT_MS = 10_000;

export function base64url(bytes: Uint8Array): string {
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

const utf8 = (text: string): Uint8Array => new TextEncoder().encode(text);

/** A new key pair. Done once, the first time the relay starts; the pair is kept in the database. */
export async function generateVapidKeys(): Promise<VapidKeys> {
  const pair = (await crypto.subtle.generateKey(ALGORITHM, true, ["sign", "verify"])) as CryptoKeyPair;
  const point = new Uint8Array(await crypto.subtle.exportKey("raw", pair.publicKey));
  const privateJwk = await crypto.subtle.exportKey("jwk", pair.privateKey);
  return { publicKey: base64url(point), privateJwk };
}

export class Vapid {
  readonly publicKey: string;
  private readonly key: CryptoKey;
  private readonly subject: string | null;
  private readonly tokens = new Map<string, { token: string; exp: number }>();

  private constructor(publicKey: string, key: CryptoKey, subject: string | null) {
    this.publicKey = publicKey;
    this.key = key;
    this.subject = subject;
  }

  /** `subject` is the relay's public https URL; null leaves `sub` out (some push services then refuse). */
  static async load(keys: VapidKeys, subject: string | null): Promise<Vapid> {
    const key = await crypto.subtle.importKey("jwk", keys.privateJwk, ALGORITHM, false, ["sign"]);
    return new Vapid(keys.publicKey, key, subject);
  }

  /** The `Authorization` header for a push to `endpoint`. The token's audience is that server's origin. */
  async authorization(endpoint: string, nowMs: number): Promise<string> {
    const audience = new URL(endpoint).origin;
    const now = Math.floor(nowMs / 1000);
    let cached = this.tokens.get(audience);
    if (!cached || cached.exp - now < RENEW_S) {
      const exp = now + TOKEN_S;
      const claims: Record<string, unknown> = { aud: audience, exp };
      if (this.subject) claims.sub = this.subject;
      const head = base64url(utf8(JSON.stringify({ typ: "JWT", alg: "ES256" })));
      const body = base64url(utf8(JSON.stringify(claims)));
      // WebCrypto signs ECDSA as r||s (64 bytes), which is exactly what JWS wants: no DER to unpack.
      const signature = await crypto.subtle.sign({ name: "ECDSA", hash: "SHA-256" }, this.key, utf8(`${head}.${body}`));
      cached = { token: `${head}.${body}.${base64url(new Uint8Array(signature))}`, exp };
      if (this.tokens.size > 64) this.tokens.clear();
      this.tokens.set(audience, cached);
    }
    return `vapid t=${cached.token}, k=${this.publicKey}`;
  }
}

/** The push services of the browsers: Chrome and the Chromium family (FCM), Firefox, Safari, Edge. */
const PUSH_HOSTS = ["fcm.googleapis.com", "updates.push.services.mozilla.com"];
const PUSH_DOMAINS = [".push.apple.com", ".notify.windows.com"];

/** Is this the endpoint of a browser's push service? The phone supplies it and the relay will POST to
 * it, so only the known services are taken: https, the default port, one of their hosts. Anything else
 * would be a way to make the relay call wherever a phone says, its own network included. */
export function validEndpoint(value: unknown): value is string {
  if (typeof value !== "string" || value.length === 0 || value.length > 2048) return false;
  let url: URL;
  try {
    url = new URL(value);
  } catch {
    return false;
  }
  if (url.protocol !== "https:" || url.username !== "" || url.password !== "" || url.port !== "") return false;
  const host = url.hostname.toLowerCase();
  return PUSH_HOSTS.includes(host) || PUSH_DOMAINS.some((domain) => host.endsWith(domain) && host.length > domain.length);
}

function hostOf(endpoint: string): string {
  try {
    return new URL(endpoint).hostname;
  } catch {
    return "una dirección no válida";
  }
}

export type PushResult = "sent" | "gone" | "failed";

/** One empty push. "gone" means the subscription no longer exists and must be forgotten. */
export async function sendPush(vapid: Vapid, endpoint: string, fetchFn: typeof fetch, nowMs: number): Promise<PushResult> {
  try {
    const response = await fetchFn(endpoint, {
      method: "POST",
      headers: { Authorization: await vapid.authorization(endpoint, nowMs), TTL: "3600", Urgency: "high" },
      redirect: "manual", // the credential goes to the server it was signed for and to no other
      signal: AbortSignal.timeout(PUSH_TIMEOUT_MS),
    });
    await response.body?.cancel().catch(() => {});
    if (response.status === 404 || response.status === 410) return "gone";
    return response.status >= 200 && response.status < 300 ? "sent" : "failed";
  } catch {
    return "failed"; // a notice must never stop the relay
  }
}

export class Pusher {
  private readonly vapid: Vapid;
  private readonly fetchFn: typeof fetch;
  private readonly now: () => number;
  private readonly forget: (endpoint: string) => void;
  private readonly log: (line: string) => void;

  constructor(vapid: Vapid, fetchFn: typeof fetch, now: () => number, forget: (endpoint: string) => void, log: (line: string) => void = () => {}) {
    this.vapid = vapid;
    this.fetchFn = fetchFn;
    this.now = now;
    this.forget = forget;
    this.log = log;
  }

  get publicKey(): string {
    return this.vapid.publicKey;
  }

  /** Push to every endpoint; drop the ones their server says are gone. Never throws. */
  async send(endpoints: string[]): Promise<void> {
    await Promise.all(
      endpoints.map(async (endpoint) => {
        const result = await sendPush(this.vapid, endpoint, this.fetchFn, this.now());
        // the endpoint's path is a capability: only its host goes to the log
        const host = hostOf(endpoint);
        if (result === "gone") {
          this.forget(endpoint);
          this.log(`aviso: ${host} dice que la suscripción ya no existe; se olvida`);
        } else if (result === "failed") {
          this.log(`aviso: no se pudo entregar a ${host}`);
        }
      }),
    );
  }
}
