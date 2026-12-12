/** The relay's HTTP face: every route of the protocol, as a function from a `Request` to a `Response`.
 *
 * Only what the web platform defines is used here (`Request`, `Response`, `ReadableStream`, `URL`), plus
 * `node:fs` for the static files, so the same code answers under `Bun.serve` and, in the tests, under
 * Node with no server at all. The three things only the server can do come in as `Hooks`: upgrading to a
 * WebSocket, telling a request how long it may sit idle, and the client's socket address.
 *
 * Order of the checks, for every request but `/health`: whose address this is (the gateway's word is
 * taken only from the gateway), the home filter, whether the route exists at all, then, for what does
 * not come from the computer, a budget of requests, then who is asking (the computer's token, or the
 * phone's credential), then sizes while reading, then the route's own rules.
 *
 * Whose budget: a request that carries a phone's valid credential spends that device's; any other, its
 * address's. A house is one address, and so are the thousands of people behind a mobile carrier's: what
 * strangers there spend, or fail, is never taken from a phone that has proven who it is. The same goes
 * for the app's file, the voice and the places for new sockets. The computer has a budget of its own.
 *
 * No answer says what serves it: no `Server`, no version, and a route that does not exist gets a 404
 * with nothing in it.
 */

import { readFile, stat } from "node:fs/promises";
import { extname, resolve, sep } from "node:path";
import { APK_TYPE, assetLinks, parseAppMeta } from "./apk.ts";
import type { AppStore } from "./apk.ts";
import { LIMITS, MAX_POLL_S, RE_KEY, RE_SID, VERSION } from "./core.ts";
import type { Device, Fail, Limited, PcStream, Relay } from "./core.ts";
import { DOWNLOAD_TYPE, parseRange, readSlice, SMALL_READ, streamSlice } from "./files.ts";
import type { FileCache } from "./files.ts";
import { canonicalIp } from "./home.ts";
import type { HomeFilter, ProxyTrust } from "./home.ts";
import { Budget, countedAs, retryAfter } from "./limits.ts";
import { validEndpoint } from "./push.ts";

export interface AppDeps {
  core: Relay;
  files: FileCache;
  /** The Android app the relay hands out. */
  apps: AppStore;
  /** The VAPID public key. */
  pushKey: string;
  /** null: no "home only" filter. */
  home: HomeFilter | null;
  /** The same filter for the computer's routes alone; null or absent: none. */
  pcHome?: HomeFilter | null;
  /** The gateway, whose `X-Real-IP` is believed. null: the header is ignored and the socket's address
   * is the client's. */
  proxy: ProxyTrust | null;
  /** The relay's own origin, which `Origin` must equal; null: not checked. */
  origin: string | null;
  /** The voice server's URL; null: no voice. */
  voiceUrl: string | null;
  /** The folder with the web client. */
  webDir: string;
  fetch: typeof fetch;
  /** Milliseconds since 1970: the same clock the core runs on. */
  now: () => number;
  log: (line: string) => void;
}

/** What the WebSocket side gets for each socket it opens. */
export interface SocketData {
  addr: string;
  /** The device whose valid credential came with the upgrade; null: none did. */
  dev: string | null;
  sock: unknown;
}

export interface Hooks {
  /** The client's address as the socket sees it (the gateway's, behind one). */
  address: string | null;
  /** Hand this request over to the WebSocket side. False if it could not be upgraded. */
  upgrade(data: SocketData): boolean;
  /** Seconds this request may go without a byte before the server cuts it; 0: never. */
  timeout(seconds: number): void;
}

export interface App {
  /** `undefined`: the request became a WebSocket. */
  handle(req: Request, hooks: Hooks): Response | undefined | Promise<Response>;
  /** Now and then: forget the budgets nobody is spending. */
  sweep(): void;
}

/** What a page of the web client may do: load its own files and talk to its own relay, and nothing
 * else. No inline script, no foreign anything, no frame around it, and no frame of its own that loads
 * anything (the preview's frame is painted from here and never navigates: web/preview.js). `connect` is
 * where it may connect: itself and, spelled out for the browsers that do not take `'self'` to cover
 * it, its own WebSocket. */
export function staticCsp(origin: string | null): string {
  const socket = origin === null ? "" : ` ${origin.replace(/^http/, "ws")}`;
  return (
    "default-src 'self'; script-src 'self'; style-src 'self'; font-src 'self'; img-src 'self' blob: data:; media-src 'self' blob:; " +
    `connect-src 'self'${socket}; worker-src 'self'; manifest-src 'self'; frame-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'`
  );
}
/** The browser features the client uses, for itself only: the microphone (voice) and the door's keys.
 * The rest of what a page could ask for is off. */
export const PERMISSIONS_POLICY =
  "microphone=(self), publickey-credentials-get=(self), publickey-credentials-create=(self), " +
  "camera=(), geolocation=(), payment=(), usb=(), display-capture=(), accelerometer=(), gyroscope=(), magnetometer=()";
const FILE_CSP = "sandbox; default-src 'none'";
const YEAR_S = 31_536_000;
const VOICE_TYPES: Record<string, string> = { "audio/webm": "webm", "audio/ogg": "ogg", "audio/mp4": "m4a" };
const VOICE_TIMEOUT_MS = 60_000;
/** How long `POST /order` waits for the computer's answer. */
const ORDER_WAIT_S = 20;
const VOICE_AT_ONCE = 2; // each one holds up to 25 MB in memory while it is transcribed
const VOICE_DOWN = "La voz no está disponible ahora.";
/** Seconds a download of the app is told to wait when all the places are taken. */
const APK_BUSY_S = 5;
const VOICE_BUSY = "Hay demasiadas grabaciones a la vez. Prueba de nuevo en unos segundos.";
const VOICE_VOCABULARY = process.env.ORQ_VOICE_PROMPT ||
  "orq, Maestro, ticket, integrar, revisor, autor, rama main, commit, push, Unity, APK, Claude, Fable, Opus, " +
  "Sonnet, Haiku, Gemini, Codex, cotizador.";
/** A stream to a computer that is not being read is cut when this much is waiting (the container has
 * 256 MB for everything). The computer connects again. */
const STREAM_BACKLOG = 4 * 1024 * 1024;
/** The session cookie. `__Host-` makes the browser refuse it unless it is Secure, for `/` and without a
 * Domain: no other subdomain of the hub can plant one or be sent this one. */
const COOKIE = "__Host-orq";
/** Requests a minute (section 12) from one address, or from one device when it shows its credential:
 * everything that is not the computer's; the app's file. The voice is always a device's. */
const HTTP_PER_MINUTE = 240;
const APK_PER_MINUTE = 6;
const VOICE_PER_MINUTE = 20;
/** Downloads of the app that are being sent at one time, in the whole relay: each is up to 64 MB going
 * out as slowly as its reader likes. */
const APK_AT_ONCE = 4;
/** And from the computer, all of its sessions together. Far above what it sends (each session, a batch
 * every 150 ms at the very most): this only stops a token that got out from being used to flood. */
const PC_PER_MINUTE = 6000;

const PC_ROUTES: ReadonlySet<string> = new Set(["/pc/devices", "/pc/open", "/pc/stream", "/pc/send", "/pc/close", "/pc/file", "/pc/app"]);

const STATIC_TYPES: Record<string, string> = {
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".mjs": "text/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".map": "application/json; charset=utf-8",
  ".webmanifest": "application/manifest+json; charset=utf-8",
  ".txt": "text/plain; charset=utf-8",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".jpg": "image/jpeg",
  ".jpeg": "image/jpeg",
  ".gif": "image/gif",
  ".webp": "image/webp",
  ".ico": "image/x-icon",
  ".woff2": "font/woff2",
  ".woff": "font/woff",
  ".ttf": "font/ttf",
  ".wasm": "application/wasm",
  ".mp3": "audio/mpeg",
  ".ogg": "audio/ogg",
  ".wav": "audio/wav",
};

class TooLarge extends Error {}
class BadBody extends Error {}

function json(status: number, body: unknown, extra: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store",
      "X-Content-Type-Options": "nosniff",
      "Referrer-Policy": "no-referrer",
      "Cross-Origin-Resource-Policy": "same-origin",
      ...extra,
    },
  });
}

const refused = (failure: Fail): Response =>
  // 426 is the protocol's "you speak another version"; HTTP wants it to say which one to speak
  json(failure.status, { ok: false, error: failure.error }, failure.status === 426 ? { Upgrade: `orq-rc/${VERSION}` } : {});
const badRequest = (): Response => json(400, { ok: false, error: "bad_request" });
const unauthorized = (): Response => json(401, { ok: false, error: "unauthorized" });
/** The credential is good and its pass is not: back to the door. */
const doorAgain = (): Response => json(401, { ok: false, error: "door" });
const limited = (seconds: number): Response => json(429, { ok: false, error: "rate_limited" }, { "Retry-After": String(seconds) });
const notAllowed = (allow: string): Response => json(405, { ok: false, error: "method_not_allowed" }, { Allow: allow });
/** What is not there: nothing but the status. A route that does not exist, and a thing that a route
 * does not have, look the same from outside. */
const nothing = (): Response => new Response(null, { status: 404, headers: { "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff" } });

const isLimited = (value: unknown): value is Limited => typeof value === "object" && value !== null && "limited" in value;

/** Read a body of at most `limit` bytes. The count is kept while reading: one byte over and the rest is
 * not read at all. A `Content-Length` that already says too much is refused before the first byte. */
async function readBody(req: Request, limit: number): Promise<Uint8Array> {
  const declared = Number(req.headers.get("content-length") ?? "0");
  if (Number.isFinite(declared) && declared > limit) throw new TooLarge();
  if (!req.body) return new Uint8Array(0);
  const reader = req.body.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    total += value.byteLength;
    if (total > limit) {
      await reader.cancel().catch(() => {});
      throw new TooLarge();
    }
    chunks.push(value);
  }
  if (chunks.length === 1) return chunks[0];
  const whole = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    whole.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return whole;
}

async function readJson(req: Request, limit: number): Promise<unknown> {
  const bytes = await readBody(req, limit);
  try {
    return JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes));
  } catch {
    throw new BadBody();
  }
}

function cookie(header: string | null, name: string): string | null {
  for (const part of (header ?? "").split(";")) {
    const at = part.indexOf("=");
    if (at > 0 && part.slice(0, at).trim() === name) return part.slice(at + 1).trim();
  }
  return null;
}

function bearer(req: Request): string | null {
  const match = /^Bearer +(\S+)$/.exec((req.headers.get("authorization") ?? "").trim());
  return match ? match[1] : null;
}

export function createApp(deps: AppDeps): App {
  const { core, files, apps } = deps;
  const webRoot = resolve(deps.webDir);
  const pageCsp = staticCsp(deps.origin);
  // Two tables for each thing: addresses are as many as the internet has, devices as many as were paired.
  const httpBudget = new Budget(HTTP_PER_MINUTE);
  const deviceBudget = new Budget(HTTP_PER_MINUTE);
  const apkBudget = new Budget(APK_PER_MINUTE);
  const deviceApkBudget = new Budget(APK_PER_MINUTE);
  const voiceBudget = new Budget(VOICE_PER_MINUTE);
  const pcBudget = new Budget(PC_PER_MINUTE);
  let voiceBusy = 0;
  let apkBusy = 0;

  /** Whose request this is. The gateway writes the real client address in `X-Real-IP`, but the network
   * the relay listens on is shared with every other container of the hub, and any of them can write
   * that header too. So it is believed only from the gateway (`ORQ_RELAY_PROXY`):
   *
   * - from the gateway: the header is the client, and a request without it is refused (the gateway
   *   always sets it; taking the gateway's own private address for the client would open the home
   *   filter to everybody);
   * - from anyone else, with the header: refused. Nobody but a gateway has a reason to send it, and the
   *   one honest case is the gateway itself just after its address changed: serving that under the
   *   gateway's private address would, again, let everybody in. Its name is looked up again at once;
   * - from anyone else, without it: the socket's address;
   * - with no gateway configured: the header is ignored and the socket's address is the client.
   *
   * "" when the address cannot be read. */
  function clientAddress(req: Request, hooks: Hooks): string | Response {
    const real = req.headers.get("x-real-ip");
    if (deps.proxy) {
      if (deps.proxy.trusts(hooks.address)) {
        const address = canonicalIp(real);
        return address ?? json(400, { ok: false, error: "no_client_address" });
      }
      if (real !== null) {
        deps.proxy.recheck();
        return json(403, { ok: false, error: "untrusted_proxy" });
      }
    }
    // No gateway was configured, yet this request came through one: its socket is the gateway's private
    // address, which the home filter would take for the house and every limit for a single client.
    if (!deps.proxy && real !== null) return json(403, { ok: false, error: "untrusted_proxy" });
    return canonicalIp(hooks.address) ?? "";
  }

  function handle(req: Request, hooks: Hooks): Response | undefined | Promise<Response> {
    let url: URL;
    try {
      url = new URL(req.url);
    } catch {
      return badRequest();
    }
    const path = url.pathname;
    if (path === "/health") return req.method === "GET" ? json(200, { ok: true, v: VERSION }) : notAllowed("GET");

    const address = clientAddress(req, hooks);
    if (address instanceof Response) return address;
    if (deps.home && !deps.home.allows(address)) return json(403, { error: "home_only" });
    const who = address || "desconocida"; // whom failures and requests are counted against (IPv6 by its /64)

    if (path === "/ws") return socket(req, who, hooks); // decided at once: an upgrade cannot wait
    return route(req, url, path, who, hooks).catch((error: unknown) => {
      if (error instanceof TooLarge) return json(413, { ok: false, error: "too_large" });
      if (error instanceof BadBody) return badRequest();
      deps.log(`error al atender ${req.method} ${path}: ${error instanceof Error ? error.message : "desconocido"}`);
      return json(500, { ok: false, error: "internal" });
    });
  }

  function socket(req: Request, who: string, hooks: Hooks): Response | undefined {
    if (req.method !== "GET") return notAllowed("GET");
    if (deps.origin && req.headers.get("origin") !== deps.origin) return json(403, { ok: false, error: "bad_origin" });
    if ((req.headers.get("upgrade") ?? "").toLowerCase() !== "websocket") return json(426, { ok: false, error: "upgrade_required" }, { Upgrade: "websocket" });
    // Nobody is refused here for what its address does: the places for sockets that have not said hello
    // are the core's to hand out (the oldest silent one gives up its own). A browser sends the cookie
    // with the upgrade: if it is good, the socket waits in its device's places, not in its address's.
    const device = core.holds(shown(req));
    return hooks.upgrade({ addr: who, dev: device ? device.id : null, sock: null }) ? undefined : badRequest();
  }

  /** The phone's credential a request shows, good or not: `Authorization`, or else the cookie (never
   * one that another site made the browser send). null: none. */
  function shown(req: Request): string | null {
    return bearer(req) ?? (crossSite(req) ? null : cookie(req.headers.get("cookie"), COOKIE));
  }

  async function route(req: Request, url: URL, path: string, who: string, hooks: Hooks): Promise<Response> {
    // The computer's requests spend nobody's budget: it speaks several times a second, from the same
    // address as every phone in the house. What it must show is its token.
    if (path.startsWith("/pc/")) {
      // Kept at home when told to (`ORQ_RELAY_PC_HOME`), while the phones' routes are open to anybody:
      // from anywhere else these routes are not there. Said before the token is looked at, so that from
      // outside it can be neither guessed at nor told from a route that does not exist; no failure is
      // counted, there was no attempt.
      if (deps.pcHome && !deps.pcHome.allows(who)) return nothing();
      return PC_ROUTES.has(path) ? computer(req, url, path, who, hooks) : nothing();
    }

    // Whose budget this spends. Looking at the credential here refuses nobody and counts nothing: each
    // route still asks for what it needs (and it is there that a wrong one is a failed attempt).
    const credential = shown(req);
    const device = core.holds(credential);
    const wait = device ? deviceBudget.take(device.id, deps.now()) : httpBudget.take(countedAs(who), deps.now());
    if (wait > 0) {
      // no route will look at it now: a wrong credential is still one more failure from that address
      if (credential !== null && !device) core.wrongPhone(who);
      return limited(retryAfter(wait));
    }

    if (path.startsWith("/f/")) return delivery(req, path, who);
    switch (path) {
      case "/session":
        return session(req, who);
      case "/key":
        return houseKey(req, who);
      case "/push/key":
        return req.method === "GET" ? json(200, { key: deps.pushKey }) : notAllowed("GET");
      case "/push/subscribe":
      case "/push/unsubscribe":
        return subscription(req, path, who);
      case "/notices":
        return notices(req, url, who, hooks);
      case "/voice":
        return voice(req, who, hooks);
      case "/order":
        return orderByHttp(req, who, hooks);
      case "/app/version":
        return appVersion(req);
      case "/app/orq.apk":
        return appFile(req, who, device);
      case "/.well-known/assetlinks.json":
        return appLinks(req);
      default:
        // `/app/` and `/pc/` are the relay's own: nothing of the web client is ever served from them
        return path.startsWith("/app/") ? nothing() : page(req, path);
    }
  }

  // ---- the computer ---------------------------------------------------------------------------

  async function computer(req: Request, url: URL, path: string, who: string, hooks: Hooks): Promise<Response> {
    const known = core.authPc(req.headers.get("authorization"), who);
    if (isLimited(known)) return limited(known.limited);
    if (known !== "ok") return unauthorized();
    const wait = pcBudget.take("pc", deps.now());
    if (wait > 0) return limited(retryAfter(wait));

    const method = req.method;
    if (path === "/pc/devices") {
      if (method !== "POST") return notAllowed("POST");
      const done = core.declareDevices(await readJson(req, 256 * 1024));
      return done.ok ? json(200, done) : refused(done);
    }
    if (path === "/pc/open") {
      if (method !== "POST") return notAllowed("POST");
      const done = core.open(await readJson(req, 16 * 1024));
      return done.ok ? json(200, done) : refused(done);
    }
    if (path === "/pc/app") {
      if (method !== "PUT") return notAllowed("PUT");
      return publish(req, url);
    }

    // The rest name their session in the query.
    const sid = url.searchParams.get("sid") ?? "";
    if (!RE_SID.test(sid)) return badRequest();

    if (path === "/pc/stream") {
      if (method !== "GET") return notAllowed("GET");
      return stream(req, sid, hooks);
    }
    if (path === "/pc/send") {
      if (method !== "POST") return notAllowed("POST");
      const done = core.send(sid, await readJson(req, LIMITS.send));
      return done.ok ? json(200, done) : refused(done);
    }
    if (path === "/pc/close") {
      if (method !== "POST") return notAllowed("POST");
      const done = core.close(sid);
      return done.ok ? json(200, done) : refused(done);
    }
    // what is left is `/pc/file`
    const key = url.searchParams.get("key") ?? "";
    if (!RE_KEY.test(key)) return badRequest();
    if (!core.touch(sid)) return json(404, { ok: false, error: "unknown_session" });
    if (method === "GET") return files.lookup(sid, key) ? json(200, { ok: true }) : json(404, { ok: false, error: "not_found" });
    if (method !== "PUT") return notAllowed("GET, PUT");
    const declared = Number(req.headers.get("content-length") ?? "0");
    if (Number.isFinite(declared) && declared > LIMITS.file) throw new TooLarge();
    // Opaque bytes: whatever the request says the file is called or is, is not listened to.
    const stored = await files.put(sid, key, req.body, LIMITS.file);
    if (stored.ok) return json(200, { ok: true, bytes: stored.bytes });
    if (stored.reason === "too_large") throw new TooLarge();
    if (stored.reason === "not_sealed") return json(400, { ok: false, error: "sealed_only" });
    return json(500, { ok: false, error: "internal" });
  }

  /** `PUT /pc/app`: the Android app to hand out. */
  async function publish(req: Request, url: URL): Promise<Response> {
    const meta = parseAppMeta(url.searchParams);
    if (!meta) return badRequest();
    const older = (): Response => json(409, { ok: false, error: "downgrade" });
    if (!apps.accepts(meta.code)) return older(); // said before a byte of it is read
    const declared = Number(req.headers.get("content-length") ?? "0");
    if (Number.isFinite(declared) && declared > LIMITS.app) throw new TooLarge();
    const done = await apps.publish(meta, req.body, LIMITS.app);
    if (done.ok) return json(200, { ok: true, told: core.announceApp() });
    switch (done.reason) {
      case "too_large":
        throw new TooLarge();
      case "downgrade":
        return older();
      case "sha256":
      case "not_apk":
        return json(400, { ok: false, error: done.reason });
      default:
        return json(500, { ok: false, error: "internal" });
    }
  }

  /** `GET /pc/stream`: a response that does not end. Lines are written as things happen; the server is
   * told not to time it out, and the stream's end (either way the runtime reports it) frees the session. */
  function stream(req: Request, sid: string, hooks: Hooks): Response {
    const encoder = new TextEncoder();
    let controller: ReadableStreamDefaultController<Uint8Array> | null = null;
    let gone: (() => void) | null = null;
    let ended = false;
    const end = (): void => {
      if (ended) return;
      ended = true;
      if (gone) gone();
    };
    const body = new ReadableStream<Uint8Array>(
      {
        start(c) {
          controller = c;
        },
        cancel() {
          end(); // the computer hung up
        },
      },
      new ByteLengthQueuingStrategy({ highWaterMark: 64 * 1024 }),
    );
    const out: PcStream = {
      write(line) {
        if (ended || !controller) return;
        try {
          controller.enqueue(encoder.encode(`${line}\n`));
          if ((controller.desiredSize ?? 0) < -STREAM_BACKLOG) {
            // nobody is reading: better a reconnection than a queue without end (erroring drops the queue)
            controller.error(new Error("the computer is not reading its stream"));
            end();
          }
        } catch {
          end();
        }
      },
      close() {
        if (ended) return;
        try {
          controller?.close();
        } catch {
          // closed already
        }
        end();
      },
    };
    const attached = core.stream(sid, out);
    if (!attached.ok) {
      ended = true;
      return refused(attached);
    }
    gone = attached.gone;
    hooks.timeout(0);
    req.signal.addEventListener("abort", end, { once: true });
    return new Response(body, {
      headers: {
        "Content-Type": "application/x-ndjson",
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
        "X-Accel-Buffering": "no", // nginx: pass each line on as it comes
      },
    });
  }

  // ---- the phone ------------------------------------------------------------------------------

  /** A `POST` that carries the cookie must come from the relay's own pages. */
  function foreignOrigin(req: Request): boolean {
    return deps.origin !== null && req.headers.get("origin") !== deps.origin;
  }

  /** A request that carries the cookie must come from the relay's own pages. Browsers say where a
   * request was made from in `Sec-Fetch-Site`: "same-origin" is the app, "none" is the person (an
   * address typed or a bookmark). "same-site" is another subdomain of the hub, which `SameSite=Strict`
   * does not stop, and "cross-site" is anybody. A client that is not a browser sends no such header. */
  function crossSite(req: Request): boolean {
    const site = req.headers.get("sec-fetch-site");
    if (site === null) return false;
    const value = site.trim().toLowerCase();
    return value !== "same-origin" && value !== "none";
  }

  /** Who asks, for what only someone who has passed the door may have: the cookie, with its pass. */
  function phone(req: Request, who: string): Device | Response {
    if (crossSite(req)) return json(403, { ok: false, error: "cross_site" });
    const credential = cookie(req.headers.get("cookie"), COOKIE);
    if (credential === null) return unauthorized();
    const known = core.authSession(credential, who);
    if (isLimited(known)) return limited(known.limited);
    if (known === "unauthorized") return unauthorized();
    return known === "door" ? doorAgain() : known.device;
  }

  /** Who asks, for the two things that are safe in the hands of whoever holds `<D>.<A>` and nothing
   * else, because what they give is sealed: the cookie (with or without a live pass) or, for what is not
   * a browser (the Android app's service), `Authorization`. */
  function holder(req: Request, who: string): Device | Response {
    let credential = bearer(req);
    if (credential === null) {
      if (crossSite(req)) return json(403, { ok: false, error: "cross_site" });
      credential = cookie(req.headers.get("cookie"), COOKIE);
    }
    if (credential === null) return unauthorized();
    const device = core.authPhone(credential, who);
    if (isLimited(device)) return limited(device.limited);
    return device === "unauthorized" ? unauthorized() : device;
  }

  /** `POST /session`: the credential in `Authorization` becomes a cookie the page's script cannot read.
   * It lasts as long as the pass in it. */
  function session(req: Request, who: string): Response {
    if (req.method !== "POST") return notAllowed("POST");
    if (crossSite(req)) return json(403, { ok: false, error: "cross_site" });
    const origin = req.headers.get("origin");
    if (deps.origin !== null && origin !== null && origin !== deps.origin) return json(403, { ok: false, error: "bad_origin" });
    const credential = bearer(req);
    if (credential === null) return unauthorized();
    const known = core.authSession(credential, who);
    if (isLimited(known)) return limited(known.limited);
    if (known === "unauthorized") return unauthorized();
    if (known === "door") return doorAgain();
    // The credential passed: it is 12 hex, a dot and 43 base64url characters, and then perhaps a pass of
    // 43 more. With the door on that pass is part of the cookie; with it off there is none to keep.
    const parts = credential.split(".");
    const value = known.until === null ? `${parts[0]}.${parts[1]}` : credential;
    const life = known.until === null ? YEAR_S : Math.max(1, known.until - Math.floor(deps.now() / 1000));
    return new Response(null, {
      status: 204,
      headers: {
        "Set-Cookie": `${COOKIE}=${value}; Max-Age=${life}; Path=/; HttpOnly; Secure; SameSite=Strict`,
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",
      },
    });
  }

  /** `GET /key`: the key of the house, sealed for this phone. */
  function houseKey(req: Request, who: string): Response {
    if (req.method !== "GET") return notAllowed("GET");
    const device = holder(req, who);
    if (device instanceof Response) return device;
    const key = core.keyFor(device);
    return key ? json(200, { ok: true, ...key }) : nothing();
  }

  /** `GET /f/<sid>/<key>`: a delivery, as the computer sealed it. Whatever it is inside, what leaves
   * here is bytes to keep: never something a browser would show or run as a page of this origin. */
  async function delivery(req: Request, path: string, who: string): Promise<Response> {
    if (req.method !== "GET") return notAllowed("GET");
    const device = phone(req, who);
    if (device instanceof Response) return device;
    const match = /^\/f\/([A-Za-z0-9_-]{8,64})\/([0-9a-f]{64})$/.exec(path);
    if (!match || !core.canSee(device, match[1])) return nothing();
    const file = files.lookup(match[1], match[2]);
    if (!file) return nothing();
    try {
      if (!(await stat(file.path)).isFile()) return nothing();
    } catch {
      return nothing(); // indexed but no longer on disk
    }

    const headers: Record<string, string> = {
      "Content-Type": DOWNLOAD_TYPE,
      "Content-Disposition": "attachment",
      "Content-Security-Policy": FILE_CSP,
      "X-Content-Type-Options": "nosniff",
      "Cache-Control": `private, max-age=${YEAR_S}, immutable`,
      "Cross-Origin-Resource-Policy": "same-origin",
      "Referrer-Policy": "no-referrer",
      "Accept-Ranges": "bytes",
    };
    return slice(req, file.path, file.bytes, headers);
  }

  /** A file, or the part of it a `Range` asks for. `watch`: what to put around the body when it is sent
   * as a stream (it is not called for what fits in one buffer, which is read before this returns). */
  async function slice(
    req: Request, path: string, bytes: number, headers: Record<string, string>,
    watch: (body: ReadableStream<Uint8Array>) => ReadableStream<Uint8Array> = (body) => body,
  ): Promise<Response> {
    const range = parseRange(req.headers.get("range"), bytes);
    if (range === "unsatisfiable") return new Response(null, { status: 416, headers: { ...headers, "Content-Range": `bytes */${bytes}` } });
    const start = range ? range.start : 0;
    const end = range ? range.end : bytes - 1;
    if (range) headers["Content-Range"] = `bytes ${start}-${end}/${bytes}`;
    if (req.method === "HEAD") return new Response(null, { status: range ? 206 : 200, headers });
    // small: one buffer (and a Content-Length); large: read from disk as the phone takes it
    const body = end - start + 1 <= SMALL_READ ? await readSlice(path, start, end) : watch(streamSlice(path, start, end));
    return new Response(body as BodyInit, { status: range ? 206 : 200, headers });
  }

  async function subscription(req: Request, path: string, who: string): Promise<Response> {
    if (req.method !== "POST") return notAllowed("POST");
    if (foreignOrigin(req)) return json(403, { ok: false, error: "bad_origin" });
    const device = phone(req, who);
    if (device instanceof Response) return device;
    const body = await readJson(req, 16 * 1024);
    const sub = typeof body === "object" && body !== null ? (body as Record<string, unknown>) : {};
    if (!validEndpoint(sub.endpoint)) return badRequest();
    if (path === "/push/unsubscribe") {
      core.unsubscribe(device.id, sub.endpoint);
      return json(200, { ok: true });
    }
    // The keys are kept as the browser gave them; with no payload to encrypt, nothing uses them yet.
    const keys = typeof sub.keys === "object" && sub.keys !== null ? (sub.keys as Record<string, unknown>) : {};
    const key = (value: unknown): string => (typeof value === "string" && /^[A-Za-z0-9_+/=-]{1,256}$/.test(value) ? value : "");
    core.subscribe(device.id, sub.endpoint, key(keys.p256dh), key(keys.auth));
    return json(200, { ok: true });
  }

  /** `GET /notices`: the sealed notices that wait for this device. With `?wait=<seconds>` the answer
   * waits for one to come, up to 50 s. */
  async function notices(req: Request, url: URL, who: string, hooks: Hooks): Promise<Response> {
    if (req.method !== "GET") return notAllowed("GET");
    const device = holder(req, who);
    if (device instanceof Response) return device;
    const asked = url.searchParams.get("wait");
    if (asked !== null && !/^[0-9]{1,4}$/.test(asked)) return badRequest();
    const seconds = Math.min(asked === null ? 0 : Number(asked), MAX_POLL_S);
    const poll = core.waitNotices(device.id, seconds);
    if (poll === "busy") return limited(MAX_POLL_S);
    if (seconds > 0) {
      hooks.timeout(seconds + 30); // silent while it waits
      // The phone went away: what waits for it stays waiting, instead of being handed to nobody.
      req.signal.addEventListener("abort", () => poll.cancel(), { once: true });
    }
    return json(200, { notices: await poll.result });
  }

  /** `POST /order`: a signed order from a notice's button, with `Authorization: Bearer <D>.<A>.<pass>`
   * (the door is the same as for the socket: no live pass, no order). The answer carries the computer's
   * first envelope for this device, still sealed, or null if none came in time. */
  async function orderByHttp(req: Request, who: string, hooks: Hooks): Promise<Response> {
    if (req.method !== "POST") return notAllowed("POST");
    const credential = bearer(req);
    if (credential === null) return unauthorized();
    const known = core.authSession(credential, who);
    if (isLimited(known)) return limited(known.limited);
    if (known === "unauthorized") return unauthorized();
    if (known === "door") return doorAgain();
    let frame: unknown;
    try {
      frame = await readJson(req, LIMITS.frame + 1024);
    } catch {
      return badRequest();
    }
    if (typeof frame !== "object" || frame === null) return badRequest();
    hooks.timeout(ORDER_WAIT_S + 15);
    const sent = core.orderByHttp(known.device, frame as Record<string, unknown>, ORDER_WAIT_S * 1000);
    if (!(sent instanceof Promise)) return sent.status === 429 ? limited(5) : refused(sent);
    const { reply } = await sent;
    return json(200, { ok: true, reply });
  }

  /** `POST /voice`: the recording goes to whisper.cpp on the internal network and its text comes back. */
  async function voice(req: Request, who: string, hooks: Hooks): Promise<Response> {
    if (req.method !== "POST") return notAllowed("POST");
    if (foreignOrigin(req)) return json(403, { ok: false, error: "bad_origin" });
    const device = phone(req, who);
    if (device instanceof Response) return device;
    const down = (): Response => json(503, { ok: false, error: VOICE_DOWN });
    if (!deps.voiceUrl) return down();
    const type = (req.headers.get("content-type") ?? "").split(";")[0].trim().toLowerCase();
    const extension = VOICE_TYPES[type];
    if (!extension) return json(415, { ok: false, error: "Ese formato de audio no se admite." });
    const wait = voiceBudget.take(device.id, deps.now()); // the device's, wherever it speaks from
    if (wait > 0) return json(429, { ok: false, error: VOICE_BUSY }, { "Retry-After": String(retryAfter(wait)) });
    if (voiceBusy >= VOICE_AT_ONCE) return json(429, { ok: false, error: VOICE_BUSY }, { "Retry-After": "5" });

    voiceBusy += 1;
    try {
      hooks.timeout(120); // the phone waits in silence while the audio is transcribed
      let audio: Uint8Array;
      try {
        audio = await readBody(req, LIMITS.voice);
      } catch (error) {
        if (error instanceof TooLarge) return json(413, { ok: false, error: "La grabación es demasiado larga." });
        throw error;
      }
      if (audio.byteLength === 0) return json(400, { ok: false, error: "La grabación llegó vacía." });
      const form = new FormData();
      form.append("file", new Blob([audio as BlobPart], { type }), `voz.${extension}`);
      form.append("language", "es");
      form.append("response_format", "json");
      // words Whisper does not expect in Spanish speech: what the person talks about to orq
      form.append("prompt", VOICE_VOCABULARY);
      const started = deps.now();
      try {
        const answer = await deps.fetch(`${deps.voiceUrl}/inference`, {
          method: "POST", body: form, redirect: "manual", signal: AbortSignal.timeout(VOICE_TIMEOUT_MS),
        });
        if (!answer.ok) {
          await answer.body?.cancel().catch(() => {});
          return down();
        }
        const said = (await answer.json()) as { text?: unknown };
        if (typeof said !== "object" || said === null || typeof said.text !== "string") return down();
        return json(200, { ok: true, text: said.text.trim(), ms: Math.max(0, Math.round(deps.now() - started)) });
      } catch {
        deps.log("voz: el servicio no respondió");
        return down();
      }
    } finally {
      voiceBusy -= 1;
    }
  }

  // ---- the Android app ------------------------------------------------------------------------

  /** `GET /app/version`: what is published, so that an installed app knows whether it is behind. */
  function appVersion(req: Request): Response {
    if (req.method !== "GET") return notAllowed("GET");
    const info = apps.current();
    if (!info) return nothing();
    return json(200, { ok: true, code: info.code, name: info.name, bytes: info.bytes, sha256: info.sha256, at: info.at });
  }

  /** `GET /app/orq.apk`: the file, as a download. */
  async function appFile(req: Request, who: string, device: Device | null): Promise<Response> {
    if (req.method !== "GET" && req.method !== "HEAD") return notAllowed("GET, HEAD");
    const info = apps.current();
    const path = apps.path();
    if (!info || !path) return nothing(); // nothing published: a 404 does not cost a download
    if (req.method === "GET") {
      // said first: a download that is told to wait for a place has not spent one of its six (one that
      // will be answered "you have it already" needs no place)
      if (apkBusy >= APK_AT_ONCE && req.headers.get("if-none-match") !== `"${info.sha256}"`) return limited(APK_BUSY_S);
      const wait = device ? deviceApkBudget.take(device.id, deps.now()) : apkBudget.take(countedAs(who), deps.now());
      if (wait > 0) return limited(retryAfter(wait));
    }
    try {
      if (!(await stat(path)).isFile()) return nothing();
    } catch {
      return nothing();
    }
    const headers: Record<string, string> = {
      "Content-Type": APK_TYPE,
      // the version name is letters, digits and `.+_-`: nothing that needs quoting
      "Content-Disposition": `attachment; filename="orq-${info.name}.apk"`,
      "X-Content-Type-Options": "nosniff",
      "Referrer-Policy": "no-referrer",
      // asked again each time, so that a new version is seen at once; unchanged, it costs a 304
      "Cache-Control": "no-cache",
      ETag: `"${info.sha256}"`,
      "Accept-Ranges": "bytes",
    };
    if (req.headers.get("if-none-match") === headers.ETag) return new Response(null, { status: 304, headers });
    if (req.method !== "GET") return slice(req, path, info.bytes, headers);
    // A place is held for as long as the file is going out, and given back however that ends.
    apkBusy += 1;
    let held = true;
    const release = (): void => {
      if (!held) return;
      held = false;
      apkBusy -= 1;
    };
    let streamed = false;
    try {
      return await slice(req, path, info.bytes, headers, (body) => {
        streamed = true;
        return whileSent(body, req.signal, release);
      });
    } finally {
      if (!streamed) release(); // it fitted in one buffer, or there was nothing to send
    }
  }

  /** `body`, with `done` called once when it is over: read to its end, failed, cancelled by whoever was
   * reading, or its request aborted (the phone hung up; the server cut a reader that had stalled). */
  function whileSent(body: ReadableStream<Uint8Array>, signal: AbortSignal, done: () => void): ReadableStream<Uint8Array> {
    const reader = body.getReader();
    const stop = (): void => {
      done();
      void reader.cancel().catch(() => {}); // closes the file
    };
    if (signal.aborted) stop();
    else signal.addEventListener("abort", stop, { once: true });
    return new ReadableStream<Uint8Array>(
      {
        async pull(controller) {
          try {
            const { done: ended, value } = await reader.read();
            if (!ended) return controller.enqueue(value);
            done();
            controller.close();
          } catch (error) {
            done();
            controller.error(error);
          }
        },
        cancel: stop,
      },
      { highWaterMark: 0 }, // nothing is read from disk before it is asked for
    );
  }

  /** `GET /.well-known/assetlinks.json`: Android's proof that links to this relay belong to that app. */
  function appLinks(req: Request): Response {
    if (req.method !== "GET") return notAllowed("GET");
    const info = apps.current();
    if (!info) return nothing();
    return new Response(JSON.stringify(assetLinks(info)), {
      status: 200,
      headers: { "Content-Type": "application/json", "Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff" },
    });
  }

  // ---- the web client -------------------------------------------------------------------------

  /** Where on disk a URL path points, or null if it must not be served: nothing outside the web folder,
   * nothing hidden. The path is rebuilt from its checked pieces; it is never joined as it came. */
  function locate(path: string): string | null {
    let decoded: string;
    try {
      decoded = decodeURIComponent(path);
    } catch {
      return null;
    }
    if (decoded.includes("\0") || decoded.includes("\\")) return null;
    const pieces = decoded.split("/").filter((piece) => piece !== "");
    for (const piece of pieces) if (piece.startsWith(".") || piece.includes(":")) return null; // "..", dotfiles, drives
    const full = pieces.length === 0 ? resolve(webRoot, "index.html") : resolve(webRoot, ...pieces);
    return full.startsWith(webRoot + sep) ? full : null;
  }

  async function page(req: Request, path: string): Promise<Response> {
    const full = locate(path);
    if (!full) return nothing();
    let size: number;
    let modified: number;
    try {
      const info = await stat(full);
      if (!info.isFile()) return nothing();
      size = info.size;
      modified = Math.floor(info.mtimeMs);
    } catch {
      return nothing();
    }
    if (req.method !== "GET" && req.method !== "HEAD") return notAllowed("GET, HEAD");
    const headers: Record<string, string> = {
      "Content-Security-Policy": pageCsp,
      "X-Content-Type-Options": "nosniff",
      "Referrer-Policy": "no-referrer",
      "Permissions-Policy": PERMISSIONS_POLICY,
      // No other site gets a handle on this window, frames it, or loads its files as its own.
      "Cross-Origin-Opener-Policy": "same-origin",
      "Cross-Origin-Resource-Policy": "same-origin",
      "X-Frame-Options": "DENY",
      // Always asked again (index.html and sw.js above all): with the ETag, an unchanged file costs a 304.
      "Cache-Control": "no-cache",
      ETag: `W/"${size.toString(16)}-${modified.toString(16)}"`,
      "Content-Type": STATIC_TYPES[extname(full).toLowerCase()] ?? "application/octet-stream",
    };
    if (req.headers.get("if-none-match") === headers.ETag) return new Response(null, { status: 304, headers });
    if (req.method === "HEAD") return new Response(null, { status: 200, headers });
    try {
      return new Response(await readFile(full), { status: 200, headers });
    } catch {
      return nothing();
    }
  }

  function sweep(): void {
    const now = deps.now();
    for (const budget of [httpBudget, deviceBudget, apkBudget, deviceApkBudget, voiceBudget, pcBudget]) budget.sweep(now);
  }

  return { handle, sweep };
}
