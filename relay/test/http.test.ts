import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { mkdir, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { AppStore } from "../src/apk.ts";
import { Relay } from "../src/core.ts";
import type { Conn, Sock } from "../src/core.ts";
import { FileCache } from "../src/files.ts";
import { HomeFilter, ProxyTrust } from "../src/home.ts";
import { createApp, PERMISSIONS_POLICY, staticCsp } from "../src/http.ts";
import type { App, SocketData } from "../src/http.ts";
import { generateVapidKeys, Pusher, Vapid } from "../src/push.ts";
import { openDb } from "../src/store.ts";
import type { Db } from "../src/store.ts";
import { ORIGIN, RP, WebAuthnKey } from "./authenticator.ts";
import { describe, envelope, FakeClock, lines, noticeId, phone, seal, sealedFile, tempDir, test, VECTORS } from "./harness.ts";
import type { Phone } from "./harness.ts";

const TOKEN = "el-token-del-ordenador-0123456789";
const PC = "9f2c41aa07b3";
const SID = `${PC}-5e1d0c77`;
const KID = VECTORS.kid;
const KEY = "c0ffee".repeat(10) + "abcd";
/** The gateway's address on the hub's shared network, and one of its neighbours there. */
const GATEWAY = "10.10.0.2";
const NEIGHBOUR = "10.10.0.9";
/** Who the gateway says is asking, unless a test says otherwise. */
const CLIENT = "198.51.100.77";
const CERT = "ab".repeat(32);

type Json = Record<string, any>;

interface CallInit {
  headers?: Record<string, string>;
  body?: string | Uint8Array | ReadableStream<Uint8Array>;
  /** The socket's peer: the gateway unless said otherwise. When it is the gateway and the test gives no
   * `X-Real-IP`, the call carries one (as every request through the gateway does); `bare` leaves it out. */
  address?: string | null;
  bare?: boolean;
  signal?: AbortSignal;
}

interface World {
  app: App;
  core: Relay;
  apps: AppStore;
  db: Db;
  clock: FakeClock;
  dir: string;
  log: string[];
  upgrades: SocketData[];
  timeouts: number[];
  /** Every outgoing request the relay made (push, voice). */
  outgoing: { url: string; init: RequestInit }[];
  /** The devices the computer has declared so far. */
  declared: Json[];
  call(method: string, path: string, init?: CallInit): Promise<Response>;
  pc(method: string, path: string, body?: unknown, init?: CallInit): Promise<Response>;
  done(): Promise<void>;
}

interface Options {
  origin?: string | null;
  voiceUrl?: string | null;
  home?: HomeFilter | null;
  /** `ORQ_RELAY_PC_HOME`: the same filter, for `/pc/*` alone. */
  pcHome?: HomeFilter | null;
  /** `ORQ_RELAY_PROXY`; by default the gateway's address. null: not set. */
  proxy?: string | null;
  /** The door of section 10. Off unless a test is about it. */
  door?: boolean;
  /** What the outside world answers. */
  answer?: (url: string, init: RequestInit) => Response | Promise<Response>;
}

async function world(options: Options = {}): Promise<World> {
  const dir = await tempDir();
  const db = await openDb(":memory:");
  const clock = new FakeClock();
  const log: string[] = [];
  const outgoing: { url: string; init: RequestInit }[] = [];
  const doFetch = (async (url: string, init: RequestInit = {}) => {
    outgoing.push({ url: String(url), init });
    return options.answer ? options.answer(String(url), init) : new Response(null, { status: 201 });
  }) as unknown as typeof fetch;

  const vapid = await Vapid.load(await generateVapidKeys(), "https://orq.ejemplo.net");
  const apps = new AppStore(join(dir.path, "app"), db, clock.now);
  await apps.init();
  const core = new Relay({
    db, token: TOKEN, clock, voice: Boolean(options.voiceUrl), pushKey: vapid.publicKey,
    door: options.door ? { rp: RP, origin: ORIGIN, hours: 12 } : null, app: () => apps.current(), log: (line) => log.push(line),
  });
  const pusher = new Pusher(vapid, doFetch, clock.now, (endpoint) => core.forgetEndpoint(endpoint), (line) => log.push(line));
  core.onNotice = (devs) => void pusher.send(core.endpoints(devs));
  const files = new FileCache(join(dir.path, "files"), db, 50_000_000, clock.now);
  await files.init();

  const web = join(dir.path, "web");
  await mkdir(join(web, "views"), { recursive: true });
  await mkdir(join(web, "app"), { recursive: true });
  await writeFile(join(web, "index.html"), "<!doctype html><title>orq</title>");
  await writeFile(join(web, "sw.js"), "self.addEventListener('push', () => {});");
  await writeFile(join(web, "views", "esquema.js"), "export const x = 1;");
  await writeFile(join(web, "app", "colado.js"), "un archivo del cliente donde mandan las rutas del relé");
  await writeFile(join(web, "manifest.webmanifest"), "{}");
  await writeFile(join(web, ".env"), "SECRETO=1");
  await writeFile(join(dir.path, "fuera.txt"), "fuera de la carpeta web");
  await writeFile(join(dir.path, "relay.db"), "la base de datos");

  const upgrades: SocketData[] = [];
  const timeouts: number[] = [];
  const app = createApp({
    core, files, apps, pushKey: vapid.publicKey, home: options.home ?? null, pcHome: options.pcHome ?? null,
    origin: options.origin === undefined ? (options.door ? ORIGIN : null) : options.origin,
    proxy: options.proxy === null ? null : new ProxyTrust(options.proxy ?? GATEWAY), voiceUrl: options.voiceUrl ?? null,
    webDir: web, fetch: doFetch, now: clock.now, log: (line) => log.push(line),
  });

  const call = async (method: string, path: string, init: CallInit = {}): Promise<Response> => {
    const address = init.address === undefined ? GATEWAY : init.address;
    const headers: Record<string, string> = { ...(init.headers ?? {}) };
    if (address === GATEWAY && options.proxy !== null && !init.bare && !("X-Real-IP" in headers)) headers["X-Real-IP"] = CLIENT;
    const request = new Request(`http://relay.test${path}`, {
      method, headers, body: init.body, signal: init.signal,
      ...(init.body instanceof ReadableStream ? { duplex: "half" } : {}),
    } as RequestInit);
    const response = await app.handle(request, {
      address,
      upgrade: (data) => {
        upgrades.push(data);
        return true;
      },
      timeout: (seconds) => {
        timeouts.push(seconds);
      },
    });
    return response ?? new Response(null, { status: 299, statusText: "upgraded" }); // 299: stands for "became a WebSocket"
  };
  const pc = (method: string, path: string, body?: unknown, init: CallInit = {}): Promise<Response> =>
    call(method, path, {
      ...init,
      headers: { Authorization: `Bearer ${TOKEN}`, ...(init.headers ?? {}) },
      body: init.body ?? (body === undefined ? undefined : JSON.stringify(body)),
    });

  return {
    app, core, apps, db, clock, dir: dir.path, log, upgrades, timeouts, outgoing, declared: [], call, pc,
    done: async () => {
      core.shutdown();
      db.close();
      await dir.remove();
    },
  };
}

const devices = (pc: string, list: Json[], pairings: Json[] = [], kid = KID): Json => ({ v: 2, pc, kid, devices: list, pairings });
const opening = (sid = SID, pc = PC): Json => ({ v: 2, pc, sid, kid: KID, card: VECTORS.card });
const batch = (...msgs: Json[]): Json => ({ v: 2, msgs });

type Paired = Phone & { cookie: string };

/** With the door off: a computer with one more paired phone, and its session open. */
async function paired(w: World, id = "a1b2c3d4e5f6", seed = "a"): Promise<Paired> {
  const p = await phone(id, seed);
  w.declared.push({ id: p.id, auth: p.hash, name: "Teléfono de prueba", wrap: p.wrap });
  const declared = await w.pc("POST", "/pc/devices", devices(PC, w.declared));
  assert.equal(declared.status, 200);
  const opened = await w.pc("POST", "/pc/open", opening());
  assert.equal(opened.status, 200);
  return { ...p, cookie: `__Host-orq=${p.id}.${p.a}` };
}

/** With the door on: a phone that scans the code, pairs, registers its door key and is let in. What it
 * holds afterwards: its pass, and the cookie made of it. */
async function admitted(w: World, id = "a1b2c3d4e5f6", seed = "a"): Promise<Paired & { pass: string; until: number; key: WebAuthnKey }> {
  const p = await phone(id, seed);
  const offered = await w.pc("POST", "/pc/devices", devices(PC, w.declared, [{ id: p.id, auth: p.hash, expires: w.clock.seconds + 600, wrap: p.wrap }]));
  assert.equal(offered.status, 200);
  const frames: Json[] = [];
  const sock = w.core.connect({ send: (text) => void frames.push(JSON.parse(text)), close: () => {} }, "203.0.113.7");
  void w.core.receive(sock, JSON.stringify({ t: "hello", v: 2, dev: p.id, auth: p.a, pair: true, name: "Teléfono de prueba" }));
  assert.equal(frames[0].t, "door");
  const key = await WebAuthnKey.create();
  await w.core.receive(sock, JSON.stringify({ t: "door", ...(await key.register(frames[0].challenge)) }));
  assert.equal(frames[1].t, "welcome");
  w.core.disconnect(sock);
  w.declared.push({ id: p.id, auth: p.hash, name: "Teléfono de prueba", wrap: p.wrap });
  assert.equal((await w.pc("POST", "/pc/devices", devices(PC, w.declared))).status, 200);
  assert.equal((await w.pc("POST", "/pc/open", opening())).status, 200);
  const pass = frames[1].pass as string;
  return { ...p, pass, until: frames[1].pass_until, key, cookie: `__Host-orq=${p.id}.${p.a}.${pass}` };
}

/** A phone's socket, as the WebSocket side would connect it after an upgrade (door off). */
function socket(w: World, who: { id: string; a: string }): { frames: Json[]; sock: Sock; closed: () => boolean } {
  const frames: Json[] = [];
  let closed = false;
  const conn: Conn = {
    send: (text) => void frames.push(JSON.parse(text)),
    close: () => {
      closed = true;
    },
  };
  const sock = w.core.connect(conn, "203.0.113.7");
  void w.core.receive(sock, JSON.stringify({ t: "hello", v: 2, dev: who.id, auth: who.a }));
  assert.equal(frames.shift()?.t, "welcome");
  return { frames, sock, closed: () => closed };
}

const order = (n: number): string => JSON.stringify({ t: "order", sid: SID, n, body: VECTORS.orderBody, sig: VECTORS.orderSig });
const tick = (): Promise<void> => new Promise((resolve) => setTimeout(resolve, 5));

function fakeApk(bytes = 3000, fill = 1): Uint8Array {
  const apk = new Uint8Array(bytes).fill(fill);
  apk.set([0x50, 0x4b, 0x03, 0x04], 0);
  return apk;
}
const sha256 = (bytes: Uint8Array): string => createHash("sha256").update(bytes).digest("hex");
const appQuery = (apk: Uint8Array, code: number, extra: Record<string, string> = {}): string =>
  new URLSearchParams({ code: String(code), name: `0.${code}.0`, package: "tech.novaia.orq", cert: CERT, sha256: sha256(apk), ...extra }).toString();
const publish = (w: World, apk: Uint8Array, code: number, extra: Record<string, string> = {}): Promise<Response> =>
  w.pc("PUT", `/pc/app?${appQuery(apk, code, extra)}`, undefined, { body: apk, headers: { "Content-Type": "application/octet-stream" } });

/** Nothing in an answer says what serves it. */
function anonymous(res: Response, what: string): void {
  for (const header of ["server", "x-powered-by", "via", "x-runtime", "x-bun-version"]) assert.equal(res.headers.get(header), null, `${what}: ${header}`);
  for (const [name, value] of res.headers) assert.equal(/bun|node\.?js|orq-relay/i.test(`${name}: ${value}`), false, `${what}: ${name}: ${value}`);
}

describe("http: health and the home filter", () => {
  test("health answers anyone, with the protocol's body", async () => {
    const w = await world({ home: new HomeFilter("203.0.113.7", async () => []) });
    try {
      const res = await w.call("GET", "/health", { headers: { "X-Real-IP": "8.8.8.8" } });
      assert.equal(res.status, 200);
      assert.deepEqual(await res.json(), { ok: true, v: 2 });
      assert.equal((await w.call("POST", "/health")).status, 405);
    } finally {
      await w.done();
    }
  });

  test("with the filter on, everything else is 403 home_only for who is not at home", async () => {
    const home = new HomeFilter("casa.ejemplo.net", async () => ["203.0.113.7"]);
    await home.refresh();
    const w = await world({ home });
    try {
      const outside = { "X-Real-IP": "8.8.8.8" };
      const routes = [
        ["GET", "/"], ["GET", "/ws"], ["POST", "/session"], ["GET", "/notices"], ["GET", "/key"], ["GET", "/push/key"], ["POST", "/pc/open"], ["GET", `/f/${SID}/${KEY}`],
        ["POST", "/voice"], ["GET", "/app/version"], ["GET", "/app/orq.apk"], ["GET", "/.well-known/assetlinks.json"], ["PUT", "/pc/app"], ["GET", "/no-existe"],
      ];
      for (const [method, path] of routes) {
        const res = await w.call(method, path, { headers: { ...outside, Authorization: `Bearer ${TOKEN}` } });
        assert.equal(res.status, 403, `${method} ${path}`);
        assert.deepEqual(await res.json(), { error: "home_only" });
      }
      assert.equal(w.upgrades.length, 0);
      // the home's public address (hairpin NAT), the VPN and loopback come in
      for (const address of ["203.0.113.7", "10.66.0.3", "192.168.1.20", "127.0.0.1", "::ffff:203.0.113.7"]) {
        assert.equal((await w.call("GET", "/", { headers: { "X-Real-IP": address } })).status, 200, address);
      }
    } finally {
      await w.done();
    }
  });

  test("X-Real-IP is believed from the gateway and from nobody else", async () => {
    const home = new HomeFilter("casa.ejemplo.net", async () => ["203.0.113.7"]);
    await home.refresh();
    const w = await world({ home });
    try {
      // through the gateway: the header is the client. The gateway's own private address opens nothing.
      assert.equal((await w.call("GET", "/", { headers: { "X-Real-IP": "8.8.8.8" } })).status, 403);
      assert.equal((await w.call("GET", "/", { headers: { "X-Real-IP": "10.66.0.3" } })).status, 200);
      assert.equal((await w.call("GET", "/", { address: `::ffff:${GATEWAY}`, headers: { "X-Real-IP": "203.0.113.7" } })).status, 200);

      // the gateway always says who it is asking for: without that, or with nonsense, no request
      for (const init of [{ bare: true }, { headers: { "X-Real-IP": "no es una dirección" } }, { headers: { "X-Real-IP": "10.0.0.1, 8.8.8.8" } }, { headers: { "X-Real-IP": "" } }]) {
        const res = await w.call("GET", "/", init);
        assert.equal(res.status, 400, JSON.stringify(init));
        assert.deepEqual(await res.json(), { ok: false, error: "no_client_address" });
      }

      // a neighbour on the shared network cannot pass for the gateway, whatever address it claims
      for (const claimed of ["203.0.113.7", "10.66.0.3", "127.0.0.1"]) {
        const res = await w.call("GET", "/", { address: NEIGHBOUR, headers: { "X-Real-IP": claimed } });
        assert.equal(res.status, 403, claimed);
        assert.deepEqual(await res.json(), { ok: false, error: "untrusted_proxy" });
      }
      assert.equal((await w.call("GET", "/", { address: "8.8.8.8", headers: { "X-Real-IP": "203.0.113.7" } })).status, 403);

      // without the header, a peer is who its socket says
      assert.equal((await w.call("GET", "/", { address: NEIGHBOUR })).status, 200);
      assert.equal((await w.call("GET", "/", { address: "127.0.0.1" })).status, 200);
      const outside = await w.call("GET", "/", { address: "8.8.8.8" });
      assert.equal(outside.status, 403);
      assert.deepEqual(await outside.json(), { error: "home_only" });
      assert.equal((await w.call("GET", "/", { address: null })).status, 403);

      // health is for the container's own check: it answers whoever asks, however
      assert.equal((await w.call("GET", "/health", { address: NEIGHBOUR, headers: { "X-Real-IP": "8.8.8.8" } })).status, 200);
      assert.equal((await w.call("GET", "/health", { bare: true })).status, 200);
    } finally {
      await w.done();
    }
  });

  test("with no gateway configured, a request that claims to come through one is refused", async () => {
    const home = new HomeFilter("casa.ejemplo.net", async () => ["203.0.113.7"]);
    await home.refresh();
    const w = await world({ home, proxy: null });
    try {
      assert.equal((await w.call("GET", "/", { address: "8.8.8.8", headers: { "X-Real-IP": "10.66.0.3" } })).status, 403);
      assert.equal((await w.call("GET", "/", { address: "8.8.8.8", headers: { "X-Real-IP": "203.0.113.7" } })).status, 403);
      // from a private address with the header: that is a gateway nobody configured, and serving it as "the
      // house" would let everybody in
      assert.equal((await w.call("GET", "/", { address: "10.66.0.3", headers: { "X-Real-IP": "8.8.8.8" } })).status, 403);
      assert.equal((await w.call("GET", "/", { address: "10.66.0.3" })).status, 200);
      assert.equal((await w.call("GET", "/", { address: "203.0.113.7" })).status, 200);

      // and a made-up header buys nothing: it is refused before anything is tried
      const guess = await w.call("POST", "/pc/open", { address: "10.66.0.3", headers: { "X-Real-IP": "198.51.100.1", Authorization: "Bearer adivino" } });
      assert.equal(guess.status, 403);
    } finally {
      await w.done();
    }
  });

  test("the gateway may be given as a network, or as a name that is followed", async () => {
    const net = await world({ proxy: "10.10.0.0/24" });
    try {
      assert.equal((await net.call("GET", "/", { address: NEIGHBOUR, headers: { "X-Real-IP": "8.8.8.8" } })).status, 200);
      assert.equal((await net.call("GET", "/", { address: "10.10.1.9", headers: { "X-Real-IP": "8.8.8.8" } })).status, 403);
    } finally {
      await net.done();
    }
  });

  test("the computer's routes can stay at home while the rest is open: from outside they are not there", async () => {
    const pcHome = new HomeFilter("casa.ejemplo.net", async () => [CLIENT]);
    await pcHome.refresh();
    const w = await world({ pcHome });
    try {
      const outside = { "X-Real-IP": "8.8.8.8" };
      const p = await paired(w); // the computer speaks from the house
      const absent = await w.call("GET", "/pc/no-existe", { headers: outside });
      // with the token, with a wrong one, with none: the answer of a route that does not exist
      const routes = [["POST", "/pc/devices"], ["POST", "/pc/open"], ["GET", `/pc/stream?sid=${SID}`], ["POST", `/pc/send?sid=${SID}`], ["POST", `/pc/close?sid=${SID}`], ["PUT", `/pc/file?sid=${SID}&key=${KEY}`], ["PUT", "/pc/app"]];
      for (const authorization of [`Bearer ${TOKEN}`, "Bearer adivino", null]) {
        for (const [method, path] of routes) {
          const res = await w.call(method, path, { headers: { ...outside, ...(authorization ? { Authorization: authorization } : {}) }, body: method === "GET" ? undefined : "{}" });
          assert.equal(res.status, 404, `${method} ${path}`);
          assert.equal(await res.text(), "");
          assert.deepEqual([...res.headers].sort(), [...absent.headers].sort());
        }
      }
      // the token was never looked at: a hundred guesses from there are no failed attempts (never a 429)
      for (let i = 0; i < 100; i++) assert.equal((await w.call("POST", "/pc/open", { headers: { ...outside, Authorization: `Bearer adivino-${i}` } })).status, 404);
      // an address that cannot be read is nobody's home
      assert.equal((await w.call("POST", "/pc/open", { address: null, headers: { Authorization: `Bearer ${TOKEN}` }, body: "{}" })).status, 404);
      // the phones' routes are open to that same address
      assert.equal((await w.call("GET", "/", { headers: outside })).status, 200);
      assert.equal((await w.call("GET", "/key", { headers: { ...outside, Cookie: p.cookie } })).status, 200);
      assert.equal((await w.call("GET", "/ws", { headers: { ...outside, Upgrade: "websocket" } })).status, 299);
      // and the computer's are there for the house's public address, the VPN and loopback
      for (const address of [CLIENT, "10.66.0.3", "192.168.1.20", "127.0.0.1"]) {
        assert.equal((await w.pc("POST", "/pc/open", opening(), { headers: { "X-Real-IP": address } })).status, 200, address);
        assert.equal((await w.call("POST", "/pc/open", { headers: { "X-Real-IP": address }, body: "{}" })).status, 401, address);
      }
    } finally {
      await w.done();
    }
  });

  test("without the filter, any network may come in", async () => {
    const w = await world();
    try {
      assert.equal((await w.call("GET", "/", { headers: { "X-Real-IP": "8.8.8.8" } })).status, 200);
    } finally {
      await w.done();
    }
  });
});

describe("http: the computer", () => {
  test("without the token, nothing; ten wrong tokens and whoever guesses from there waits, but not the computer", async () => {
    const w = await world();
    try {
      const from = { "X-Real-IP": "198.51.100.1" };
      const routes: [string, string][] = [
        ["POST", "/pc/devices"], ["POST", "/pc/open"], ["GET", `/pc/stream?sid=${SID}`], ["POST", `/pc/send?sid=${SID}`], ["GET", `/pc/file?sid=${SID}&key=${KEY}`],
        ["PUT", `/pc/file?sid=${SID}&key=${KEY}`], ["POST", `/pc/close?sid=${SID}`], ["PUT", "/pc/app?code=1"],
      ];
      for (const [method, path] of routes) {
        const res = await w.call(method, path, { headers: from });
        assert.equal(res.status, 401, `${method} ${path}`);
        assert.equal((await res.json()).error, "unauthorized");
      }
      for (let i = 0; i < 2; i++) await w.call("POST", "/pc/open", { headers: { ...from, Authorization: "Bearer adivino" } });
      const blocked = await w.call("POST", "/pc/open", { headers: { ...from, Authorization: "Bearer adivino" } });
      assert.equal(blocked.status, 429);
      assert.equal(blocked.headers.get("retry-after"), "60");
      assert.deepEqual(await blocked.json(), { ok: false, error: "rate_limited" });
      assert.equal((await w.call("POST", "/pc/open", { headers: from })).status, 429); // nor without any token
      // the computer of that house, at that same address, is not locked out by whoever was guessing
      assert.equal((await w.pc("POST", "/pc/open", opening(), { headers: from })).status, 200);
      // and from elsewhere a wrong token is just a wrong token
      assert.equal((await w.call("POST", "/pc/open", { headers: { "X-Real-IP": "198.51.100.2", Authorization: "Bearer adivino" } })).status, 401);
    } finally {
      await w.done();
    }
  });

  test("devices and open answer as the protocol says", async () => {
    const w = await world();
    try {
      const p = await phone("a1b2c3d4e5f6");
      const declared = await w.pc("POST", "/pc/devices", devices(PC, [{ id: p.id, auth: p.hash, name: "Teléfono de prueba", wrap: VECTORS.wrap }]));
      assert.equal(declared.status, 200);
      assert.equal(declared.headers.get("content-type"), "application/json; charset=utf-8");
      assert.equal(declared.headers.get("cache-control"), "no-store");
      assert.deepEqual(await declared.json(), { ok: true, paired: [] });
      const opened = await w.pc("POST", "/pc/open", opening());
      assert.deepEqual(await opened.json(), { ok: true, devices: 0 });

      const bad = await w.pc("POST", "/pc/open", { ...opening(), sid: "otro-ordenador-1234" });
      assert.equal(bad.status, 400);
      assert.deepEqual(await bad.json(), { ok: false, error: "bad_request" });
      assert.equal((await w.pc("POST", "/pc/open", undefined, { body: "{no es json" })).status, 400);
      assert.equal((await w.pc("POST", "/pc/open", undefined, { body: new Uint8Array([0xff, 0xfe, 0x00]) })).status, 400);
      assert.equal((await w.pc("GET", "/pc/open")).status, 405);
      assert.equal((await w.pc("POST", "/pc/devices", undefined, { body: "x".repeat(300_000) })).status, 413);
    } finally {
      await w.done();
    }
  });

  test("a computer that speaks version 1 is told so: 426, on every request that says its version", async () => {
    const w = await world();
    try {
      await paired(w);
      const p = await phone("bbbbbbbbbbbb", "b");
      const old: [string, Json][] = [
        ["/pc/devices", { v: 1, pc: PC, name: "PC de escritorio", devices: [{ id: p.id, auth: p.hash, name: "Teléfono de prueba" }], pairings: [] }],
        ["/pc/open", { v: 1, pc: PC, sid: SID, name: "PC de escritorio", project: "reservas" }],
        [`/pc/send?sid=${SID}`, { v: 1, msgs: [{ to: "*", m: { t: "snapshot", v: 1, project: { name: "reservas" } } }] }],
        [`/pc/send?sid=${SID}`, { msgs: [] }],
      ];
      for (const [path, body] of old) {
        const res = await w.pc("POST", path, body);
        assert.equal(res.status, 426, path);
        assert.deepEqual(await res.json(), { ok: false, error: "version" });
        assert.equal(res.headers.get("upgrade"), "orq-rc/2");
      }
      assert.equal(w.db.all("SELECT id FROM devices").length, 1); // nothing of it was taken
    } finally {
      await w.done();
    }
  });

  test("the stream: one JSON object per line, never timed out, and the session lives while it is read", async () => {
    const w = await world();
    try {
      const p = await paired(w);
      const res = await w.pc("GET", `/pc/stream?sid=${SID}`);
      assert.equal(res.status, 200);
      assert.equal(res.headers.get("content-type"), "application/x-ndjson");
      assert.equal(res.headers.get("x-accel-buffering"), "no");
      assert.deepEqual(w.timeouts, [0]); // the server was told this response may stay silent
      const stream = lines(res);
      assert.deepEqual(await stream.next(), { t: "watchers", devs: [] });

      const phoneSocket = socket(w, p);
      void w.core.receive(phoneSocket.sock, JSON.stringify({ t: "attach", sid: SID }));
      assert.deepEqual(await stream.next(), { t: "watchers", devs: [p.id] });
      assert.deepEqual(await stream.next(), { t: "want", what: "snapshot", dev: p.id });
      void w.core.receive(phoneSocket.sock, order(VECTORS.orderN));
      assert.deepEqual(await stream.next(), { t: "order", dev: p.id, n: VECTORS.orderN, body: VECTORS.orderBody, sig: VECTORS.orderSig });
      w.clock.advance(20_000);
      assert.deepEqual(await stream.next(), { t: "ping" });

      // the computer hangs up: five seconds later the phone is told
      await stream.cancel();
      phoneSocket.frames.length = 0;
      w.clock.advance(4_999);
      assert.deepEqual(phoneSocket.frames, []);
      w.clock.advance(1);
      assert.deepEqual(phoneSocket.frames.map((f) => [f.t, f.online]), [["presence", false]]);
    } finally {
      await w.done();
    }
  });

  test("POST /order: a notice's button orders without a socket, behind the same door, and gets the sealed answer", async () => {
    const w = await world({ door: true });
    try {
      const p = await admitted(w);
      const frame = { sid: SID, n: VECTORS.orderN, body: VECTORS.orderBody, sig: VECTORS.orderSig };
      const post = (credential: string | null, body: unknown = frame): Promise<Response> => w.call("POST", "/order", {
        headers: credential === null ? {} : { Authorization: `Bearer ${credential}` }, body: JSON.stringify(body),
      });
      // no credential, a wrong one, and the right one without its pass: refused, the last back to the door
      assert.equal((await post(null)).status, 401);
      assert.equal((await post(`${p.id}.${"z".repeat(43)}.${p.pass}`)).status, 401);
      const door = await post(`${p.id}.${p.a}`);
      assert.equal(door.status, 401);
      assert.deepEqual(await door.json(), { ok: false, error: "door" });
      assert.equal((await w.call("GET", "/order", { headers: { Authorization: `Bearer ${p.id}.${p.a}.${p.pass}` } })).status, 405);
      const credential = `${p.id}.${p.a}.${p.pass}`;
      // what is not an order, and a session this phone does not have
      assert.equal((await post(credential, { ...frame, sig: "x" })).status, 400);
      assert.equal((await post(credential, "texto")).status, 400);
      assert.equal((await post(credential, { ...frame, sid: "otrasesion1" })).status, 404);
      // the computer is not listening yet
      assert.equal((await post(credential)).status, 503);

      const stream = lines(await w.pc("GET", `/pc/stream?sid=${SID}`));
      assert.deepEqual(await stream.next(), { t: "watchers", devs: [] });
      const asked = post(credential);
      assert.deepEqual(await stream.next(), { t: "order", dev: p.id, n: VECTORS.orderN, body: VECTORS.orderBody, sig: VECTORS.orderSig });
      // a second one while the first waits: one at a time
      assert.equal((await post(credential)).status, 429);
      // what goes to everyone or is a picture is not the answer; the first sealed thing for this phone is
      const answer = envelope("respuesta");
      assert.equal((await w.pc("POST", `/pc/send?sid=${SID}`, batch({ to: "*", m: envelope("todos") }, { to: p.id, m: envelope("foto", { as: "snapshot" }) }, { to: p.id, m: answer }))).status, 200);
      const res = await asked;
      assert.equal(res.status, 200);
      const body = await res.json();
      assert.equal(body.ok, true);
      assert.deepEqual(JSON.parse(body.reply), { t: "x", k: answer.k, c: answer.c, sid: SID });

      // nothing comes back in time: sent, with no answer
      const late = post(credential);
      await stream.next();
      w.clock.advance(20_000);
      assert.deepEqual(await (await late).json(), { ok: true, reply: null });
      await stream.cancel();
    } finally {
      await w.done();
    }
  });

  test("the stream also ends when the request is aborted, and a new stream closes the old one", async () => {
    const w = await world();
    try {
      await paired(w);
      const abort = new AbortController();
      const first = await w.pc("GET", `/pc/stream?sid=${SID}`, undefined, { signal: abort.signal });
      const one = lines(first);
      await one.next();
      const second = await w.pc("GET", `/pc/stream?sid=${SID}`);
      const two = lines(second);
      assert.deepEqual(await two.next(), { t: "watchers", devs: [] });
      await assert.rejects(one.next(), /ended/); // closed by the relay, cleanly

      abort.abort(); // the old connection finally drops: it must not take the session with it
      w.clock.advance(20_000);
      assert.deepEqual(await two.next(), { t: "ping" });

      const closed = await w.pc("POST", `/pc/close?sid=${SID}`, {});
      assert.deepEqual(await closed.json(), { ok: true });
      await assert.rejects(two.next(), /ended/);
    } finally {
      await w.done();
    }
  });

  test("a stream nobody reads is dropped at 4 MB, and the session waits for the computer to come back", async () => {
    const w = await world();
    try {
      const p = await paired(w);
      const res = await w.pc("GET", `/pc/stream?sid=${SID}`);
      const reader = (res.body as ReadableStream<Uint8Array>).getReader(); // held, never read
      const tab = socket(w, p);
      void w.core.receive(tab.sock, JSON.stringify({ t: "attach", sid: SID }));
      tab.frames.length = 0;
      const body = seal("una orden larga", 150_000); // 200 KB once sealed
      assert.equal(body.length, 200_038);
      const send = (n: number): void => void w.core.receive(tab.sock, JSON.stringify({ t: "order", sid: SID, n, body, sig: VECTORS.orderSig }));
      for (let n = 1; n <= 20; n++) {
        send(n);
        if (n % 9 === 0) w.clock.advance(10_000); // a person's pace, as far as the relay can tell
      }
      assert.deepEqual(tab.frames, []); // 4 MB waiting: still taken
      send(21);
      send(22); // past the limit: the stream is given up, with what it held
      assert.deepEqual(tab.frames, []);
      send(23);
      assert.deepEqual(tab.frames, [{ t: "result", sid: SID, n: 23, ok: false, error: "El ordenador no está conectado." }]);
      await assert.rejects(reader.read()); // the response ended in an error: the computer will reconnect
      tab.frames.length = 0;
      w.clock.advance(5_000);
      assert.deepEqual(tab.frames.map((f) => [f.t, f.online]), [["presence", false]]);
    } finally {
      await w.done();
    }
  });

  test("a session that was never opened has no stream, takes no messages and holds no files", async () => {
    const w = await world();
    try {
      const unknown = `${PC}-nadie000`;
      for (const [method, path] of [["GET", `/pc/stream?sid=${unknown}`], ["POST", `/pc/send?sid=${unknown}`], ["POST", `/pc/close?sid=${unknown}`], ["GET", `/pc/file?sid=${unknown}&key=${KEY}`], ["PUT", `/pc/file?sid=${unknown}&key=${KEY}`]]) {
        const res = await w.pc(method, path, method === "GET" ? undefined : batch());
        assert.equal(res.status, 404, `${method} ${path}`);
        assert.deepEqual(await res.json(), { ok: false, error: "unknown_session" });
      }
      for (const sid of ["", "corto", "../../etc/passwd", "a".repeat(65), `${PC}-con espacio`]) {
        assert.equal((await w.pc("POST", `/pc/send?sid=${encodeURIComponent(sid)}`, batch())).status, 400, sid);
      }
      assert.deepEqual(w.timeouts, []);
    } finally {
      await w.done();
    }
  });

  test("send: envelopes to who watches, answered with how many; 8 MB at most, counted while reading", async () => {
    const w = await world();
    try {
      const p = await paired(w);
      const phoneSocket = socket(w, p);
      void w.core.receive(phoneSocket.sock, JSON.stringify({ t: "attach", sid: SID }));
      const sent = await w.pc("POST", `/pc/send?sid=${SID}`, batch({ to: "*", m: { t: "x", k: VECTORS.k, c: VECTORS.snapshot } }));
      assert.equal(sent.status, 200);
      assert.deepEqual(await sent.json(), { ok: true, watchers: 1 });
      assert.deepEqual(phoneSocket.frames, [{ t: "x", k: VECTORS.k, c: VECTORS.snapshot, sid: SID }]);

      // a Content-Length that already says too much: refused before a byte is read
      let pulled = 0;
      const unread = new ReadableStream<Uint8Array>({
        pull(controller) {
          pulled += 1;
          controller.enqueue(new Uint8Array(1024));
        },
      });
      const declared = await w.pc("POST", `/pc/send?sid=${SID}`, undefined, { body: unread, headers: { "Content-Length": String(8 * 1024 * 1024 + 1) } });
      assert.equal(declared.status, 413);
      assert.ok(pulled <= 1, `read ${pulled} chunks`);

      // no Content-Length (chunked): cut as soon as the count passes the limit
      let produced = 0;
      let cancelled = false;
      const endless = new ReadableStream<Uint8Array>({
        pull(controller) {
          produced += 1;
          controller.enqueue(new Uint8Array(1024 * 1024));
        },
        cancel() {
          cancelled = true;
        },
      });
      const streamed = await w.pc("POST", `/pc/send?sid=${SID}`, undefined, { body: endless });
      assert.equal(streamed.status, 413);
      assert.deepEqual(await streamed.json(), { ok: false, error: "too_large" });
      assert.equal(cancelled, true);
      assert.ok(produced <= 10, `read ${produced} MB`);
    } finally {
      await w.done();
    }
  });

  test("send: a message in the clear is refused with 400 sealed_only, and nothing of the batch goes out", async () => {
    const w = await world();
    try {
      const p = await paired(w);
      const tab = socket(w, p);
      void w.core.receive(tab.sock, JSON.stringify({ t: "attach", sid: SID }));
      const clear = [
        { t: "state", notice: "12:03  T-012 te espera" }, { t: "notice", id: "n1", event: "awaiting", title: "T-012 te espera", text: "", ticket: "T-012" },
        { t: "x", k: VECTORS.k, c: VECTORS.snapshot, as: "snapshot", project: "reservas" },
      ];
      for (const m of clear) {
        const res = await w.pc("POST", `/pc/send?sid=${SID}`, batch({ to: "*", m: envelope("bueno") }, { to: "*", m }));
        assert.equal(res.status, 400, JSON.stringify(m));
        assert.deepEqual(await res.json(), { ok: false, error: "sealed_only" });
      }
      assert.deepEqual(tab.frames, []);
      assert.equal(w.outgoing.length, 0);
      assert.equal(JSON.stringify(w.db.all("SELECT * FROM sessions")).includes("T-012"), false);
    } finally {
      await w.done();
    }
  });

  test("files: asked for, uploaded as a stream of opaque bytes, and found", async () => {
    const w = await world();
    try {
      await paired(w);
      const missing = await w.pc("GET", `/pc/file?sid=${SID}&key=${KEY}`);
      assert.equal(missing.status, 404);
      const content = new Uint8Array(Buffer.from(VECTORS.file, "base64url"));
      const put = await w.pc("PUT", `/pc/file?sid=${SID}&key=${KEY}`, undefined, {
        body: new ReadableStream<Uint8Array>({
          start(controller) {
            controller.enqueue(content.subarray(0, 10));
            controller.enqueue(content.subarray(10));
            controller.close();
          },
        }),
        // what a computer of version 1 said about the file: not listened to, not kept
        headers: { "Content-Type": "text/html", "X-Orq-Name": encodeURIComponent("informe número 1.html") },
      });
      assert.equal(put.status, 200);
      assert.deepEqual(await put.json(), { ok: true, bytes: content.length });
      const found = await w.pc("GET", `/pc/file?sid=${SID}&key=${KEY}`);
      assert.equal(found.status, 200);
      assert.deepEqual(await found.json(), { ok: true });
      assert.deepEqual(w.db.all("SELECT * FROM files").map((row) => Object.keys(row).sort()), [["bytes", "created", "key", "sid", "used"]]);
      assert.equal(JSON.stringify(w.db.all("SELECT * FROM files")).includes("informe"), false);

      for (const key of ["", "corta", KEY.toUpperCase(), `${KEY.slice(0, 60)}/../x`, `${KEY}0`]) {
        assert.equal((await w.pc("GET", `/pc/file?sid=${SID}&key=${encodeURIComponent(key)}`)).status, 400, key);
        assert.equal((await w.pc("PUT", `/pc/file?sid=${SID}&key=${encodeURIComponent(key)}`, undefined, { body: "x" })).status, 400, key);
      }
      const other = "d".repeat(64);
      const huge = await w.pc("PUT", `/pc/file?sid=${SID}&key=${other}`, undefined, { body: "x", headers: { "Content-Length": String(520 * 1024 * 1024 + 1) } });
      assert.equal(huge.status, 413);
      assert.equal((await w.pc("GET", `/pc/file?sid=${SID}&key=${other}`)).status, 404);
      assert.equal((await w.pc("DELETE", `/pc/file?sid=${SID}&key=${KEY}`)).status, 405);

      // a file that was never encrypted is not stored, whatever it is called
      for (const body of ["# Informe\n\n<script>alert(1)</script>\n".repeat(20), "x", ""]) {
        const clear = await w.pc("PUT", `/pc/file?sid=${SID}&key=${other}`, undefined, { body, headers: { "Content-Type": "application/octet-stream" } });
        assert.equal(clear.status, 400);
        assert.deepEqual(await clear.json(), { ok: false, error: "sealed_only" });
      }
      assert.equal((await w.pc("GET", `/pc/file?sid=${SID}&key=${other}`)).status, 404);
    } finally {
      await w.done();
    }
  });

  test("the computer's requests spend no address's budget, however many they are", async () => {
    const w = await world();
    try {
      await paired(w);
      // seven a second for a minute, from the address the whole house shares
      for (let i = 0; i < 420; i++) {
        const res = await w.pc("POST", `/pc/send?sid=${SID}`, batch());
        assert.equal(res.status, 200, String(i));
      }
      assert.equal((await w.call("GET", "/")).status, 200); // and the phones' budget is whole
    } finally {
      await w.done();
    }
  });
});

describe("http: the Android app", () => {
  test("a phone takes an offline session of its own computer out of the list, never one that is on (2026-12-01)", async () => {
    const w = await world();
    try {
      const p = await paired(w);
      const { frames, sock } = socket(w, p);
      const forgot = (): Json[] => frames.filter((f) => f.t === "forgot");
      await w.core.receive(sock, JSON.stringify({ t: "forget", sid: SID, n: 1 }));
      assert.equal(forgot()[0].ok, false);                                   // it is on: close it first
      assert.match(String(forgot()[0].error), /abierta/);
      assert.equal((await w.pc("POST", `/pc/close?sid=${SID}`, {})).status, 200);
      await tick();
      await w.core.receive(sock, JSON.stringify({ t: "forget", sid: `${PC}-ffffffff`, n: 2 }));
      assert.equal(forgot()[1].ok, false);                                   // not a session it knows
      await w.core.receive(sock, JSON.stringify({ t: "forget", sid: SID, n: 3 }));
      assert.deepEqual(forgot()[2], { t: "forgot", n: 3, ok: true });
      const lists = frames.filter((f) => f.t === "sessions");
      assert.deepEqual(lists[lists.length - 1].sessions, []);               // every phone of the computer hears it
      // and if orq opens there again, it is back
      assert.equal((await w.pc("POST", "/pc/open", opening())).status, 200);
      await tick();
      const again = frames.filter((f) => f.t === "sessions");
      assert.equal(again[again.length - 1].sessions.length, 1);
    } finally {
      await w.done();
    }
  });

  test("a phone connected when the computer publishes a new app hears it at once (2026-12-01)", async () => {
    const w = await world();
    try {
      const p = await paired(w);
      const { frames } = socket(w, p);
      const put = await publish(w, fakeApk(3000), 3);
      assert.deepEqual(await put.json(), { ok: true, told: 1 });
      assert.deepEqual(frames.filter((f) => f.t === "app"), [{ t: "app", app: { code: 3, name: "0.3.0" } }]);
    } finally {
      await w.done();
    }
  });

  test("until one is published there is none: 404, and no welcome.app", async () => {
    const w = await world();
    try {
      const p = await paired(w);
      for (const path of ["/app/version", "/app/orq.apk", "/.well-known/assetlinks.json"]) {
        const res = await w.call("GET", path);
        assert.equal(res.status, 404, path);
        assert.equal(await res.text(), "");
      }
      const frames: Json[] = [];
      const sock = w.core.connect({ send: (text) => void frames.push(JSON.parse(text)), close: () => {} }, "203.0.113.7");
      void w.core.receive(sock, JSON.stringify({ t: "hello", v: 2, dev: p.id, auth: p.a }));
      assert.equal("app" in frames[0], false);
    } finally {
      await w.done();
    }
  });

  test("published by the computer, it is served to anyone: its version, the file as a download, and Android's links", async () => {
    const w = await world();
    try {
      const p = await paired(w);
      const apk = fakeApk(3000);
      const put = await publish(w, apk, 3);
      assert.equal(put.status, 200);
      assert.deepEqual(await put.json(), { ok: true, told: 0 });

      const version = await w.call("GET", "/app/version");
      assert.equal(version.status, 200);
      assert.deepEqual(await version.json(), { ok: true, code: 3, name: "0.3.0", bytes: 3000, sha256: sha256(apk), at: w.clock.seconds });
      assert.equal(version.headers.get("cache-control"), "no-store");

      const file = await w.call("GET", "/app/orq.apk");
      assert.equal(file.status, 200);
      assert.equal(file.headers.get("content-type"), "application/vnd.android.package-archive");
      assert.equal(file.headers.get("content-disposition"), 'attachment; filename="orq-0.3.0.apk"');
      assert.equal(file.headers.get("x-content-type-options"), "nosniff");
      assert.equal(file.headers.get("cache-control"), "no-cache");
      assert.equal(file.headers.get("accept-ranges"), "bytes");
      assert.equal(file.headers.get("etag"), `"${sha256(apk)}"`);
      assert.deepEqual(new Uint8Array(await file.arrayBuffer()), apk);

      const head = await w.call("HEAD", "/app/orq.apk");
      assert.equal(head.status, 200);
      assert.equal(await head.text(), "");
      const part = await w.call("GET", "/app/orq.apk", { headers: { Range: "bytes=1000-1999" } });
      assert.equal(part.status, 206);
      assert.equal(part.headers.get("content-range"), "bytes 1000-1999/3000");
      assert.deepEqual(new Uint8Array(await part.arrayBuffer()), apk.subarray(1000, 2000));
      const same = await w.call("GET", "/app/orq.apk", { headers: { "If-None-Match": `"${sha256(apk)}"` } });
      assert.equal(same.status, 304);

      const links = await w.call("GET", "/.well-known/assetlinks.json");
      assert.equal(links.status, 200);
      assert.equal(links.headers.get("content-type"), "application/json");
      assert.deepEqual(await links.json(), [{
        relation: ["delegate_permission/common.handle_all_urls"],
        target: { namespace: "android_app", package_name: "tech.novaia.orq", sha256_cert_fingerprints: [new Array(32).fill("AB").join(":")] },
      }]);

      // no cookie, no token, any network: they are public
      for (const path of ["/app/version", "/app/orq.apk", "/.well-known/assetlinks.json"]) {
        assert.equal((await w.call("GET", path, { headers: { "X-Real-IP": "8.8.8.8", "Sec-Fetch-Site": "cross-site" } })).status, 200, path);
        assert.equal((await w.call("POST", path)).status, 405, path);
      }
      // and the phones are told at their next welcome
      const frames: Json[] = [];
      const sock = w.core.connect({ send: (text) => void frames.push(JSON.parse(text)), close: () => {} }, "203.0.113.7");
      void w.core.receive(sock, JSON.stringify({ t: "hello", v: 2, dev: p.id, auth: p.a }));
      assert.deepEqual(frames[0].app, { code: 3, name: "0.3.0" });
      // nothing else lives under /app/, not even a file of the web client that ended up there
      for (const path of ["/app/", "/app/colado.js", "/app/orq.apk/", "/app/version.json", "/app/..%2Findex.html"]) assert.equal((await w.call("GET", path)).status, 404, path);
    } finally {
      await w.done();
    }
  });

  test("four downloads of the app are sent at one time in the whole relay, and a place is free again however one ends", async () => {
    const w = await world();
    try {
      const apk = fakeApk(3 * 1024 * 1024); // too large for one buffer: sent as it is read
      await publish(w, apk, 3);
      let from = 0;
      const get = (init: CallInit = {}): Promise<Response> =>
        w.call("GET", "/app/orq.apk", { ...init, headers: { "X-Real-IP": `198.51.100.${++from}`, ...(init.headers ?? {}) } });
      const hangUp = new AbortController();
      const open = [await get(), await get(), await get({ signal: hangUp.signal }), await get()];
      assert.deepEqual(open.map((res) => res.status), [200, 200, 200, 200]);
      const fifth = await get({ headers: { "X-Real-IP": "198.51.100.200" } });
      assert.equal(fifth.status, 429);
      assert.equal(fifth.headers.get("retry-after"), "5");
      assert.deepEqual(await fifth.json(), { ok: false, error: "rate_limited" });
      // what is not a download in flight needs no place: asking which version there is, a HEAD, an unchanged file
      assert.equal((await w.call("GET", "/app/version")).status, 200);
      assert.equal((await w.call("HEAD", "/app/orq.apk")).status, 200);
      assert.equal((await get({ headers: { "If-None-Match": open[0].headers.get("etag") as string } })).status, 304);
      // one is read to its end, one is dropped by its reader, one's phone hangs up: three places
      assert.equal(sha256(new Uint8Array(await open[0].arrayBuffer())), sha256(apk));
      await (open[1].body as ReadableStream<Uint8Array>).cancel();
      hangUp.abort();
      await tick();
      const again = [await get(), await get(), await get()];
      assert.deepEqual(again.map((res) => res.status), [200, 200, 200]);
      assert.equal((await get()).status, 429);
      // being told to wait cost that address none of its six a minute
      for (const res of [...again, open[3]]) await (res.body as ReadableStream<Uint8Array>).cancel();
      for (let i = 0; i < 6; i++) {
        const res = await get({ headers: { "X-Real-IP": "198.51.100.200", Range: "bytes=0-3" } }); // a small part: read at once, no place kept
        assert.equal(res.status, 206, String(i));
      }
      assert.equal((await get({ headers: { "X-Real-IP": "198.51.100.200" } })).headers.get("retry-after"), "60");
    } finally {
      await w.done();
    }
  });

  test("only the computer publishes, only what it announced, and never an older version", async () => {
    const w = await world();
    try {
      const three = fakeApk(3000, 3);
      const two = fakeApk(2000, 2);
      const four = fakeApk(4000, 4);
      assert.equal((await w.call("PUT", `/pc/app?${appQuery(three, 3)}`, { body: three })).status, 401);
      assert.equal((await w.pc("POST", `/pc/app?${appQuery(three, 3)}`, undefined, { body: three })).status, 405);
      assert.equal((await publish(w, three, 3)).status, 200);

      const older = await publish(w, two, 2);
      assert.equal(older.status, 409);
      assert.deepEqual(await older.json(), { ok: false, error: "downgrade" });

      const altered = await w.pc("PUT", `/pc/app?${appQuery(four, 4)}`, undefined, { body: fakeApk(4000, 9) });
      assert.equal(altered.status, 400);
      assert.deepEqual(await altered.json(), { ok: false, error: "sha256" });
      const page = new TextEncoder().encode("<html>no soy un APK</html>");
      const notApk = await publish(w, page, 4);
      assert.equal(notApk.status, 400);
      assert.deepEqual(await notApk.json(), { ok: false, error: "not_apk" });

      for (const extra of [{ code: "cuatro" }, { code: "0" }, { name: "../x" }, { package: "orq" }, { cert: "corto" }, { sha256: "zz" }]) {
        const res = await publish(w, four, 4, extra);
        assert.equal(res.status, 400, JSON.stringify(extra));
        assert.deepEqual(await res.json(), { ok: false, error: "bad_request" });
      }
      const huge = await w.pc("PUT", `/pc/app?${appQuery(four, 4)}`, undefined, { body: "x", headers: { "Content-Length": String(64 * 1024 * 1024 + 1) } });
      assert.equal(huge.status, 413);

      // after all that, what is served is still version 3, whole
      assert.equal((await (await w.call("GET", "/app/version")).json()).code, 3);
      assert.deepEqual(new Uint8Array(await (await w.call("GET", "/app/orq.apk")).arrayBuffer()), three);
      // a newer one replaces it
      assert.equal((await publish(w, four, 4)).status, 200);
      const file = await w.call("GET", "/app/orq.apk");
      assert.equal(file.headers.get("content-disposition"), 'attachment; filename="orq-0.4.0.apk"');
      assert.deepEqual(new Uint8Array(await file.arrayBuffer()), four);
    } finally {
      await w.done();
    }
  });

  test("the file is given six times a minute to one address", async () => {
    const w = await world();
    try {
      const apk = fakeApk(3000);
      await publish(w, apk, 3);
      for (let i = 0; i < 6; i++) assert.equal((await w.call("GET", "/app/orq.apk")).status, 200, String(i));
      w.clock.advance(20_000);
      const seventh = await w.call("GET", "/app/orq.apk");
      assert.equal(seventh.status, 429);
      assert.equal(seventh.headers.get("retry-after"), "40");
      assert.deepEqual(await seventh.json(), { ok: false, error: "rate_limited" });
      assert.equal((await w.call("GET", "/app/version")).status, 200); // asking which version there is costs nothing of it
      assert.equal((await w.call("GET", "/app/orq.apk", { headers: { "X-Real-IP": "198.51.100.78" } })).status, 200); // another address
      w.clock.advance(40_000);
      assert.equal((await w.call("GET", "/app/orq.apk")).status, 200);
    } finally {
      await w.done();
    }
  });
});

describe("http: the phone's session", () => {
  test("with the door off, POST /session turns the credential into a cookie for a year", async () => {
    const w = await world({ origin: ORIGIN });
    try {
      const p = await paired(w);
      const res = await w.call("POST", "/session", { headers: { Authorization: `Bearer ${p.id}.${p.a}`, Origin: ORIGIN } });
      assert.equal(res.status, 204);
      assert.equal(res.headers.get("set-cookie"), `__Host-orq=${p.id}.${p.a}; Max-Age=31536000; Path=/; HttpOnly; Secure; SameSite=Strict`);
      assert.equal(res.headers.get("cache-control"), "no-store");
      // a pass that a client still carries from when the door was on is not put in the cookie
      const stale = await w.call("POST", "/session", { headers: { Authorization: `Bearer ${p.id}.${p.a}.${"x".repeat(43)}`, Origin: ORIGIN } });
      assert.equal(stale.headers.get("set-cookie"), `__Host-orq=${p.id}.${p.a}; Max-Age=31536000; Path=/; HttpOnly; Secure; SameSite=Strict`);
      // a client that is not a browser sends no Origin: the credential in the header is enough
      assert.equal((await w.call("POST", "/session", { headers: { Authorization: `Bearer ${p.id}.${p.a}` } })).status, 204);
      assert.equal((await w.call("POST", "/session", { headers: { Authorization: `Bearer ${p.id}.${p.a}`, Origin: "https://otro.ejemplo.net" } })).status, 403);
      assert.equal((await w.call("GET", "/session", { headers: { Authorization: `Bearer ${p.id}.${p.a}` } })).status, 405);
    } finally {
      await w.done();
    }
  });

  test("with the door on, the cookie carries the pass and lasts what the pass has left", async () => {
    const w = await world({ door: true });
    try {
      const p = await admitted(w);
      assert.equal(p.until, w.clock.seconds + 12 * 3600);
      w.clock.advance(3_600_000);
      const res = await w.call("POST", "/session", { headers: { Authorization: `Bearer ${p.id}.${p.a}.${p.pass}`, Origin: ORIGIN } });
      assert.equal(res.status, 204);
      assert.equal(res.headers.get("set-cookie"), `__Host-orq=${p.id}.${p.a}.${p.pass}; Max-Age=${11 * 3600}; Path=/; HttpOnly; Secure; SameSite=Strict`);

      // A alone is not enough: the phone is sent back to the door
      const noPass = await w.call("POST", "/session", { headers: { Authorization: `Bearer ${p.id}.${p.a}`, Origin: ORIGIN } });
      assert.equal(noPass.status, 401);
      assert.deepEqual(await noPass.json(), { ok: false, error: "door" });
      assert.equal(noPass.headers.get("set-cookie"), null);
      for (const pass of ["x".repeat(43), p.pass.slice(0, 42) + (p.pass.endsWith("A") ? "B" : "A")]) {
        const res2 = await w.call("POST", "/session", { headers: { Authorization: `Bearer ${p.id}.${p.a}.${pass}`, Origin: ORIGIN } });
        assert.deepEqual([res2.status, (await res2.json()).error], [401, "door"]);
      }
      // the pass of another phone of the same house
      const q = await admitted(w, "bbbbbbbbbbbb", "b");
      const borrowed = await w.call("POST", "/session", { headers: { Authorization: `Bearer ${p.id}.${p.a}.${q.pass}`, Origin: ORIGIN } });
      assert.deepEqual([borrowed.status, (await borrowed.json()).error], [401, "door"]);
      // a good pass does not make up for a wrong A
      const wrong = await w.call("POST", "/session", { headers: { Authorization: `Bearer ${p.id}.${"z".repeat(43)}.${p.pass}`, Origin: ORIGIN } });
      assert.deepEqual([wrong.status, (await wrong.json()).error], [401, "unauthorized"]);

      // one second before it expires the cookie lasts that second; then, the door
      w.clock.advance(11 * 3_600_000 - 1000);
      const last = await w.call("POST", "/session", { headers: { Authorization: `Bearer ${p.id}.${p.a}.${p.pass}`, Origin: ORIGIN } });
      assert.match(last.headers.get("set-cookie") ?? "", /; Max-Age=1; /);
      w.clock.advance(1000);
      const expired = await w.call("POST", "/session", { headers: { Authorization: `Bearer ${p.id}.${p.a}.${p.pass}`, Origin: ORIGIN } });
      assert.deepEqual([expired.status, (await expired.json()).error], [401, "door"]);
    } finally {
      await w.done();
    }
  });

  test("with the door on, every route behind the cookie wants a live pass in it; the two sealed ones do not", async () => {
    const w = await world({ door: true, voiceUrl: "http://orq-voz:8080", answer: () => Response.json({ text: "hola" }) });
    try {
      const p = await admitted(w);
      const q = await admitted(w, "bbbbbbbbbbbb", "b");
      assert.equal((await w.pc("PUT", `/pc/file?sid=${SID}&key=${KEY}`, undefined, { body: sealedFile(10) })).status, 200);
      const subscription = JSON.stringify({ endpoint: "https://fcm.googleapis.com/fcm/send/abc", keys: {} });
      const guarded: [string, string, CallInit][] = [
        ["GET", `/f/${SID}/${KEY}`, {}],
        ["POST", "/voice", { body: new Uint8Array(64), headers: { "Content-Type": "audio/webm" } }],
        ["POST", "/push/subscribe", { body: subscription }],
        ["POST", "/push/unsubscribe", { body: subscription }],
      ];
      const stale: [string, string][] = [
        ["no pass", `__Host-orq=${p.id}.${p.a}`], ["a pass nobody was given", `__Host-orq=${p.id}.${p.a}.${"x".repeat(43)}`], ["another phone's pass", `__Host-orq=${p.id}.${p.a}.${q.pass}`],
      ];
      for (const [method, path, init] of guarded) {
        for (const [why, cookie] of stale) {
          const res = await w.call(method, path, { ...init, headers: { Cookie: cookie, Origin: ORIGIN, ...(init.headers ?? {}) } });
          assert.equal(res.status, 401, `${method} ${path}: ${why}`);
          assert.deepEqual(await res.json(), { ok: false, error: "door" });
        }
        const ok = await w.call(method, path, { ...init, headers: { Cookie: p.cookie, Origin: ORIGIN, ...(init.headers ?? {}) } });
        assert.equal(ok.status, 200, `${method} ${path}`);
        await ok.arrayBuffer();
      }
      assert.equal(w.outgoing.length, 1); // one recording reached the voice service: the one with the pass
      // what is sealed is given to whoever holds A: with it the phone can do nothing but look at ciphertext
      for (const [why, cookie] of stale) {
        assert.equal((await w.call("GET", "/key", { headers: { Cookie: cookie } })).status, 200, why);
        assert.equal((await w.call("GET", "/notices", { headers: { Cookie: cookie } })).status, 200, why);
      }

      // twelve hours later the pass has expired, for every route at once
      w.clock.advance(12 * 3_600_000);
      for (const [method, path, init] of guarded) {
        const res = await w.call(method, path, { ...init, headers: { Cookie: p.cookie, Origin: ORIGIN, ...(init.headers ?? {}) } });
        assert.deepEqual([res.status, (await res.json()).error], [401, "door"], `${method} ${path}`);
      }
      assert.equal((await w.call("GET", "/key", { headers: { Cookie: p.cookie } })).status, 200);
    } finally {
      await w.done();
    }
  });

  test("a wrong credential gets no cookie; ten of them and whoever guesses from there waits, but not the phones of that house", async () => {
    const w = await world();
    try {
      const p = await paired(w);
      const q = await paired(w, "bbbbbbbbbbbb", "b");
      const from = { "X-Real-IP": "198.51.100.9" };
      for (const credential of [`${p.id}.${"z".repeat(43)}`, `000000000000.${p.a}`, p.a, `${p.id}.${p.a}; Path=/x`, ""]) {
        const res = await w.call("POST", "/session", { headers: { ...from, Authorization: `Bearer ${credential}` } });
        assert.equal(res.status, 401, credential);
        assert.equal(res.headers.get("set-cookie"), null);
      }
      // (the last two are no credential at all, and not counted: three failures so far)
      for (let i = 0; i < 7; i++) await w.call("GET", `/f/${SID}/${KEY}`, { headers: { ...from, Cookie: `__Host-orq=${p.id}.${"y".repeat(43)}` } });
      const guess = await w.call("POST", "/session", { headers: { ...from, Authorization: `Bearer ${p.id}.${"z".repeat(43)}` } });
      assert.equal(guess.status, 429);
      assert.equal(guess.headers.get("retry-after"), "60");
      for (const [method, path] of [["GET", `/f/${SID}/${KEY}`], ["GET", "/key"], ["GET", "/notices"], ["POST", "/voice"], ["POST", "/push/subscribe"]]) {
        const res = await w.call(method, path, { headers: { ...from, Cookie: `__Host-orq=${p.id}.${"y".repeat(43)}` } });
        assert.equal(res.status, 429, `${method} ${path}`);
      }
      // the phone it was guessing at, and the one next to it, at that same address: served
      assert.equal((await w.call("POST", "/session", { headers: { ...from, Authorization: `Bearer ${p.id}.${p.a}` } })).status, 204);
      assert.equal((await w.call("GET", "/key", { headers: { ...from, Cookie: q.cookie } })).status, 200);
      assert.equal((await w.call("GET", "/notices", { headers: { ...from, Authorization: `Bearer ${q.id}.${q.a}` } })).status, 200);
      // a socket may still be opened from there (whether it gets in is decided by its hello), and so may the computer
      assert.equal((await w.call("GET", "/ws", { headers: { ...from, Upgrade: "websocket" } })).status, 299);
      assert.equal((await w.pc("POST", "/pc/open", opening(), { headers: from })).status, 200);
      // the phones' failures are not the computer's: a wrong token from there is still just wrong
      assert.equal((await w.call("POST", "/pc/open", { headers: { ...from, Authorization: "Bearer adivino" } })).status, 401);
    } finally {
      await w.done();
    }
  });

  test("the WebSocket door: its Origin, an Upgrade header, and the client's address handed on", async () => {
    const w = await world({ origin: ORIGIN });
    try {
      assert.equal((await w.call("GET", "/ws", { headers: { Upgrade: "websocket", Origin: "https://otro.ejemplo.net" } })).status, 403);
      assert.equal((await w.call("GET", "/ws", { headers: { Upgrade: "websocket" } })).status, 403);
      assert.equal((await w.call("GET", "/ws", { headers: { Origin: ORIGIN } })).status, 426);
      assert.equal((await w.call("POST", "/ws", { headers: { Upgrade: "websocket", Origin: ORIGIN } })).status, 405);
      assert.equal(w.upgrades.length, 0);
      const res = await w.call("GET", "/ws", { headers: { Upgrade: "WebSocket", Origin: ORIGIN, "X-Real-IP": "203.0.113.7" } });
      assert.equal(res.status, 299);
      assert.deepEqual(w.upgrades, [{ addr: "203.0.113.7", dev: null, sock: null }]);
    } finally {
      await w.done();
    }
  });

  test("an upgrade is never refused for what its address does, and one that carries a good credential is its device's", async () => {
    const w = await world();
    try {
      const p = await paired(w);
      // somebody at that address holds its eight places for sockets that have not said hello
      for (let i = 0; i < 8; i++) w.core.connect({ send: () => {}, close: () => {} }, CLIENT);
      const upgrade = (headers: Record<string, string> = {}): Promise<Response> => w.call("GET", "/ws", { headers: { Upgrade: "websocket", ...headers } });
      assert.equal((await upgrade()).status, 299); // the core makes room: the oldest silent one goes
      assert.equal((await upgrade({ Cookie: p.cookie })).status, 299);
      assert.equal((await upgrade({ Authorization: `Bearer ${p.id}.${p.a}` })).status, 299);
      // a credential that is not good, or that another site made the browser send, vouches for nobody
      assert.equal((await upgrade({ Cookie: `__Host-orq=${p.id}.${"z".repeat(43)}` })).status, 299);
      assert.equal((await upgrade({ Cookie: `__Host-orq=000000000000.${p.a}` })).status, 299);
      assert.equal((await upgrade({ Cookie: p.cookie, "Sec-Fetch-Site": "same-site" })).status, 299);
      assert.deepEqual(w.upgrades.map((data) => data.dev), [null, p.id, p.id, null, null, null]);
      // looking at the credential there counted nothing against the address
      for (let i = 0; i < 20; i++) await upgrade({ Cookie: `__Host-orq=${p.id}.${"z".repeat(43)}` });
      assert.equal((await w.call("POST", "/session", { headers: { Authorization: `Bearer ${p.id}.${"z".repeat(43)}` } })).status, 401);
    } finally {
      await w.done();
    }
  });

  test("with no public URL set, Origin is not checked", async () => {
    const w = await world();
    try {
      assert.equal((await w.call("GET", "/ws", { headers: { Upgrade: "websocket", Origin: "http://localhost:8000" } })).status, 299);
    } finally {
      await w.done();
    }
  });
});

describe("http: the key of the house and the sealed notices", () => {
  test("GET /key gives the phone its sealed copy, by cookie or by Authorization", async () => {
    const w = await world({ origin: ORIGIN });
    try {
      const p = await paired(w);
      const q = await paired(w, "bbbbbbbbbbbb", "b");
      const expected = { ok: true, pc: PC, kid: KID, wrap: p.wrap };
      const byCookie = await w.call("GET", "/key", { headers: { Cookie: p.cookie } });
      assert.equal(byCookie.status, 200);
      assert.deepEqual(await byCookie.json(), expected);
      assert.equal(byCookie.headers.get("cache-control"), "no-store");
      assert.deepEqual(await (await w.call("GET", "/key", { headers: { Authorization: `Bearer ${p.id}.${p.a}` } })).json(), expected);
      assert.deepEqual(await (await w.call("GET", "/key", { headers: { Authorization: `Bearer ${q.id}.${q.a}` } })).json(), { ok: true, pc: PC, kid: KID, wrap: q.wrap });

      assert.equal((await w.call("GET", "/key")).status, 401);
      assert.equal((await w.call("GET", "/key", { headers: { Authorization: `Bearer ${p.id}.${q.a}` } })).status, 401);
      assert.equal((await w.call("GET", "/key", { headers: { Cookie: `__Host-orq=${p.id}.${"z".repeat(43)}` } })).status, 401);
      assert.equal((await w.call("GET", "/key", { headers: { Authorization: `Bearer ${TOKEN}` } })).status, 401); // the computer's token is not a phone
      assert.equal((await w.call("POST", "/key", { headers: { Cookie: p.cookie, Origin: ORIGIN } })).status, 405);
      // the cookie from another site's page: no. (An Authorization header is something no other site can make a browser send.)
      const foreign = await w.call("GET", "/key", { headers: { Cookie: p.cookie, "Sec-Fetch-Site": "same-site" } });
      assert.equal(foreign.status, 403);
      assert.deepEqual(await foreign.json(), { ok: false, error: "cross_site" });
    } finally {
      await w.done();
    }
  });

  test("a notice wakes the phone with an empty, signed push, and waits, sealed, to be asked for", async () => {
    const w = await world({ origin: ORIGIN });
    try {
      const p = await paired(w);
      const key = await w.call("GET", "/push/key");
      const publicKey = (await key.json()).key as string;
      assert.match(publicKey, /^[A-Za-z0-9_-]{87}$/);

      const subscription = { endpoint: "https://fcm.googleapis.com/fcm/send/abc", expirationTime: null, keys: { p256dh: "BPubKey_-", auth: "c2VjcmV0" } };
      const post = (path: string, body: unknown, headers: Record<string, string>): Promise<Response> =>
        w.call("POST", path, { body: JSON.stringify(body), headers: { "Content-Type": "application/json", ...headers } });
      assert.equal((await post("/push/subscribe", subscription, { Origin: ORIGIN })).status, 401);
      assert.equal((await post("/push/subscribe", subscription, { Cookie: p.cookie, Origin: "https://otro.ejemplo.net" })).status, 403);
      assert.equal((await post("/push/subscribe", subscription, { Cookie: p.cookie })).status, 403); // a POST with the cookie always says where it comes from
      assert.equal((await post("/push/subscribe", { ...subscription, endpoint: "http://10.0.0.5/interno" }, { Cookie: p.cookie, Origin: ORIGIN })).status, 400);
      const subscribed = await post("/push/subscribe", subscription, { Cookie: p.cookie, Origin: ORIGIN });
      assert.equal(subscribed.status, 200);
      assert.deepEqual(await subscribed.json(), { ok: true });

      const notice = { t: "x", as: "notice", id: VECTORS.noticeId, k: VECTORS.k, c: VECTORS.notice };
      await w.pc("POST", `/pc/send?sid=${SID}`, batch({ to: "*", m: notice }));
      await tick();
      assert.equal(w.outgoing.length, 1);
      const push = w.outgoing[0];
      assert.equal(push.url, subscription.endpoint);
      assert.equal(push.init.method, "POST");
      assert.equal(push.init.body, undefined); // not even the sealed notice goes through the browser's servers
      const headers = push.init.headers as Record<string, string>;
      assert.equal(headers.TTL, "3600");
      assert.equal(headers.Urgency, "high");
      assert.ok(headers.Authorization.startsWith("vapid t=") && headers.Authorization.endsWith(`, k=${publicKey}`));

      assert.equal((await w.call("GET", "/notices")).status, 401);
      const waiting = await w.call("GET", "/notices", { headers: { Cookie: p.cookie } });
      assert.deepEqual(await waiting.json(), { notices: [{ id: VECTORS.noticeId, sid: SID, at: w.clock.seconds, k: VECTORS.k, c: VECTORS.notice }] });
      assert.deepEqual(await (await w.call("GET", "/notices", { headers: { Cookie: p.cookie } })).json(), { notices: [] });
      // the relay holds the envelope and nothing it could read of it
      assert.deepEqual(w.db.all("SELECT id, k, c FROM notices"), [{ id: VECTORS.noticeId, k: VECTORS.k, c: VECTORS.notice }]);

      const unsubscribed = await post("/push/unsubscribe", subscription, { Cookie: p.cookie, Origin: ORIGIN });
      assert.equal(unsubscribed.status, 200);
      await w.pc("POST", `/pc/send?sid=${SID}`, batch({ to: "*", m: { ...notice, id: noticeId(2) } }));
      await tick();
      assert.equal(w.outgoing.length, 1);
    } finally {
      await w.done();
    }
  });

  test("a subscription the push service no longer knows (404, 410) is dropped", async () => {
    const w = await world({ answer: (url) => new Response(null, { status: url.endsWith("/muerta") ? 410 : 201 }) });
    try {
      const p = await paired(w);
      for (const name of ["viva", "muerta"]) {
        const res = await w.call("POST", "/push/subscribe", { body: JSON.stringify({ endpoint: `https://fcm.googleapis.com/fcm/send/${name}`, keys: {} }), headers: { Cookie: p.cookie } });
        assert.equal(res.status, 200);
      }
      await w.pc("POST", `/pc/send?sid=${SID}`, batch({ to: "*", m: envelope("aviso", { as: "notice", id: noticeId(1) }) }));
      await tick();
      assert.equal(w.outgoing.length, 2);
      assert.deepEqual(w.core.endpoints([p.id]), ["https://fcm.googleapis.com/fcm/send/viva"]);
      assert.ok(w.log.every((line) => !line.includes("/fcm/send/")));
    } finally {
      await w.done();
    }
  });

  test("GET /notices?wait= holds the answer until a notice comes, as the Android app listens", async () => {
    const w = await world({ door: true });
    try {
      const p = await admitted(w);
      const auth = { Authorization: `Bearer ${p.id}.${p.a}` }; // the app's service: no cookie, no pass
      const poll = w.call("GET", "/notices?wait=50", { headers: auth });
      let answered: Response | null = null;
      void poll.then((res) => {
        answered = res;
      });
      w.clock.advance(30_000);
      await tick();
      assert.equal(answered, null);
      assert.deepEqual(w.timeouts, [80]); // the connection may stay silent that long
      await w.pc("POST", `/pc/send?sid=${SID}`, batch({ to: p.id, m: { t: "x", as: "notice", id: VECTORS.noticeId, k: VECTORS.k, c: VECTORS.notice } }));
      const res = await poll;
      assert.equal(res.status, 200);
      assert.deepEqual(await res.json(), { notices: [{ id: VECTORS.noticeId, sid: SID, at: w.clock.seconds, k: VECTORS.k, c: VECTORS.notice }] });

      // nothing comes: an empty list when the wait is over, at 50 s whatever was asked
      for (const [asked, held] of [["20", 20_000], ["50", 50_000], ["9999", 50_000]] as [string, number][]) {
        let done: Response | null = null;
        const idle = w.call("GET", `/notices?wait=${asked}`, { headers: auth });
        void idle.then((r) => {
          done = r;
        });
        w.clock.advance(held - 1);
        await tick();
        assert.equal(done, null, asked);
        w.clock.advance(1);
        assert.deepEqual(await (await idle).json(), { notices: [] }, asked);
      }
      // without `wait`, or with 0, the answer is immediate
      assert.deepEqual(await (await w.call("GET", "/notices", { headers: auth })).json(), { notices: [] });
      assert.deepEqual(await (await w.call("GET", "/notices?wait=0", { headers: auth })).json(), { notices: [] });
      for (const wrong of ["", "-1", "1.5", "mucho", "50s", "99999"]) assert.equal((await w.call("GET", `/notices?wait=${wrong}`, { headers: auth })).status, 400, wrong);
      assert.equal((await w.call("GET", "/notices?wait=50", { headers: { Authorization: `Bearer ${p.id}.${"z".repeat(43)}` } })).status, 401);
    } finally {
      await w.done();
    }
  });

  test("a wait whose phone went away hands nothing over, and a device holds two waits at most", async () => {
    const w = await world();
    try {
      const p = await paired(w);
      const auth = { Authorization: `Bearer ${p.id}.${p.a}` };
      const abort = new AbortController();
      const gone = w.call("GET", "/notices?wait=50", { headers: auth, signal: abort.signal });
      await tick();
      abort.abort(); // the phone lost its connection while it waited
      assert.deepEqual(await (await gone).json(), { notices: [] });
      await w.pc("POST", `/pc/send?sid=${SID}`, batch({ to: "*", m: envelope("llegó tarde", { as: "notice", id: noticeId(1) }) }));
      // it was not handed to the connection that was no longer there: it is still waiting
      assert.equal((await (await w.call("GET", "/notices", { headers: auth })).json()).notices.length, 1);

      const first = w.call("GET", "/notices?wait=50", { headers: auth });
      const second = w.call("GET", "/notices?wait=50", { headers: auth });
      await tick();
      const third = await w.call("GET", "/notices?wait=50", { headers: auth });
      assert.equal(third.status, 429);
      assert.equal(third.headers.get("retry-after"), "50");
      assert.equal((await w.call("GET", "/notices", { headers: auth })).status, 200); // asking without waiting is always answered
      w.clock.advance(50_000);
      assert.deepEqual([(await first).status, (await second).status], [200, 200]);
    } finally {
      await w.done();
    }
  });
});

describe("http: requests that carry the cookie", () => {
  test("a request made by another site, sibling subdomains included, is refused on every such route", async () => {
    const w = await world({ origin: ORIGIN, voiceUrl: "http://orq-voz:8080", answer: () => Response.json({ text: "hola" }) });
    try {
      const p = await paired(w);
      const put = await w.pc("PUT", `/pc/file?sid=${SID}&key=${KEY}`, undefined, { body: sealedFile(4) });
      assert.equal(put.status, 200);
      await w.pc("POST", `/pc/send?sid=${SID}`, batch({ to: "*", m: envelope("aviso", { as: "notice", id: noticeId(1) }) }));
      const subscription = JSON.stringify({ endpoint: "https://fcm.googleapis.com/fcm/send/abc", keys: {} });
      const routes: [string, string, CallInit][] = [
        ["GET", `/f/${SID}/${KEY}`, {}],
        ["GET", "/notices", {}],
        ["GET", "/key", {}],
        ["POST", "/voice", { body: new Uint8Array(64), headers: { "Content-Type": "audio/webm" } }],
        ["POST", "/push/subscribe", { body: subscription }],
        ["POST", "/push/unsubscribe", { body: subscription }],
        ["POST", "/session", { headers: { Authorization: `Bearer ${p.id}.${p.a}` } }],
      ];
      for (const [method, path, init] of routes) {
        const base = { Cookie: p.cookie, Origin: ORIGIN, ...(init.headers ?? {}) };
        for (const site of ["same-site", "cross-site", "Same-Site", "otra-cosa"]) {
          // even with the right Origin: what the browser says about the request itself wins
          const res = await w.call(method, path, { ...init, headers: { ...base, "Sec-Fetch-Site": site } });
          assert.equal(res.status, 403, `${method} ${path} ${site}`);
          assert.deepEqual(await res.json(), { ok: false, error: "cross_site" });
        }
      }
      assert.equal(w.outgoing.length, 0); // nothing reached the voice service
      assert.deepEqual(w.core.endpoints([p.id]), []);
      // refused before the notices were handed over: they are still waiting
      for (const [method, path, init] of routes) {
        const base = { Cookie: p.cookie, Origin: ORIGIN, ...(init.headers ?? {}) };
        for (const site of ["same-origin", "none"]) {
          const res = await w.call(method, path, { ...init, headers: { ...base, "Sec-Fetch-Site": site } });
          assert.ok(res.status === 200 || res.status === 204, `${method} ${path} ${site}: ${res.status}`);
          await res.arrayBuffer();
        }
      }
    } finally {
      await w.done();
    }
  });
});

describe("http: deliveries", () => {
  async function withFile(w: World, content: Uint8Array, key = KEY, headers: Record<string, string> = {}): Promise<void> {
    const put = await w.pc("PUT", `/pc/file?sid=${SID}&key=${key}`, undefined, { body: content, headers });
    assert.equal(put.status, 200);
  }

  test("a delivery leaves as opaque bytes to keep, with every header of section 6, whatever the computer called it", async () => {
    const w = await world();
    try {
      const p = await paired(w);
      const said: Record<string, string>[] = [
        {}, { "Content-Type": "application/octet-stream" }, { "Content-Type": "text/html", "X-Orq-Name": "p%C3%A1gina.html" }, { "Content-Type": "image/svg+xml" },
        { "Content-Type": "video/mp4", "X-Orq-Name": "nivel2.mp4" }, { "Content-Type": "application/pdf" },
      ];
      for (const [i, headers] of said.entries()) {
        const key = String(i).repeat(64);
        const content = sealedFile(new TextEncoder().encode("<html><script>alert(document.cookie)</script></html>"));
        await withFile(w, content, key, headers);
        const res = await w.call("GET", `/f/${SID}/${key}`, { headers: { Cookie: `otra=1; ${p.cookie}; mas=2` } });
        assert.equal(res.status, 200);
        assert.equal(res.headers.get("content-type"), "application/octet-stream", JSON.stringify(headers));
        assert.equal(res.headers.get("content-disposition"), "attachment");
        assert.equal(res.headers.get("content-security-policy"), "sandbox; default-src 'none'");
        assert.equal(res.headers.get("x-content-type-options"), "nosniff");
        assert.equal(res.headers.get("cache-control"), "private, max-age=31536000, immutable");
        assert.equal(res.headers.get("accept-ranges"), "bytes");
        assert.deepEqual(new Uint8Array(await res.arrayBuffer()), content);
      }
    } finally {
      await w.done();
    }
  });

  test("ranges: a part, the tail, the rest, and what cannot be", async () => {
    const w = await world();
    try {
      const p = await paired(w);
      const content = sealedFile(Uint8Array.from({ length: 3_000_000 - 38 }, (_, i) => i % 253));
      await withFile(w, content);
      const get = (range: string): Promise<Response> => w.call("GET", `/f/${SID}/${KEY}`, { headers: { Cookie: p.cookie, Range: range } });

      const part = await get("bytes=100-199");
      assert.equal(part.status, 206);
      assert.equal(part.headers.get("content-range"), "bytes 100-199/3000000");
      assert.equal(part.headers.get("content-type"), "application/octet-stream");
      assert.equal(part.headers.get("content-disposition"), "attachment");
      assert.equal(part.headers.get("content-security-policy"), "sandbox; default-src 'none'");
      assert.deepEqual(new Uint8Array(await part.arrayBuffer()), content.subarray(100, 200));

      const tail = await get("bytes=-10");
      assert.equal(tail.headers.get("content-range"), "bytes 2999990-2999999/3000000");
      assert.deepEqual(new Uint8Array(await tail.arrayBuffer()), content.subarray(2_999_990));

      const rest = await get("bytes=500000-"); // large: streamed from disk
      assert.equal(rest.status, 206);
      assert.equal(rest.headers.get("content-range"), "bytes 500000-2999999/3000000");
      assert.deepEqual(new Uint8Array(await rest.arrayBuffer()), content.subarray(500_000));

      const beyond = await get("bytes=3000000-");
      assert.equal(beyond.status, 416);
      assert.equal(beyond.headers.get("content-range"), "bytes */3000000");

      const whole = await w.call("GET", `/f/${SID}/${KEY}`, { headers: { Cookie: p.cookie } });
      assert.equal(whole.status, 200);
      assert.equal(whole.headers.get("content-range"), null);
      assert.deepEqual(new Uint8Array(await whole.arrayBuffer()), content);
    } finally {
      await w.done();
    }
  });

  test("only with the cookie, only the sessions of the computer that paired the phone, and nothing outside the cache", async () => {
    const w = await world();
    try {
      const p = await paired(w);
      await withFile(w, sealedFile(3));
      const url = `/f/${SID}/${KEY}`;
      assert.equal((await w.call("GET", url)).status, 401);
      assert.equal((await w.call("GET", url, { headers: { Cookie: `__Host-orq=${p.id}.${"z".repeat(43)}` } })).status, 401);
      assert.equal((await w.call("GET", url, { headers: { Cookie: `orq=${p.id}.${p.a}` } })).status, 401); // only under its `__Host-` name
      assert.equal((await w.call("GET", url, { headers: { Authorization: `Bearer ${p.id}.${p.a}` } })).status, 401); // the header is not the cookie
      assert.equal((await w.call("POST", url, { headers: { Cookie: p.cookie } })).status, 405);

      // a phone of another computer, properly paired there
      const otherPc = "0123456789ab";
      const q = await phone("bbbbbbbbbbbb", "b");
      await w.pc("POST", "/pc/devices", devices(otherPc, [{ id: q.id, auth: q.hash, name: "Otro", wrap: q.wrap }], [], "aaaaaaaa"));
      const stranger = await w.call("GET", url, { headers: { Cookie: `__Host-orq=${q.id}.${q.a}` } });
      assert.equal(stranger.status, 404);
      assert.equal(await stranger.text(), "");
      assert.equal((await w.call("GET", url, { headers: { Cookie: p.cookie } })).status, 200);

      for (const path of [`/f/${SID}/${"e".repeat(64)}`, `/f/${SID}/..%2F..%2Frelay.db`, `/f/${SID}/${KEY}/extra`, `/f/${PC}-nadie000/${KEY}`, `/f/..%2F..%2F/${KEY}`, `/f/${SID}`, "/f/"]) {
        const res = await w.call("GET", path, { headers: { Cookie: p.cookie } });
        assert.equal(res.status, 404, path);
        assert.equal(await res.text(), "", path);
      }
    } finally {
      await w.done();
    }
  });
});

describe("http: voice", () => {
  const audio = new Uint8Array(2048).fill(7);

  test("the recording goes to whisper.cpp as the protocol says, and its text comes back", async () => {
    const w = await world({
      origin: ORIGIN,
      voiceUrl: "http://orq-voz:8080",
      answer: () => {
        w.clock.advance(1840);
        return Response.json({ text: " aprueba el ticket doce \n" });
      },
    });
    try {
      const p = await paired(w);
      const res = await w.call("POST", "/voice", { body: audio, headers: { Cookie: p.cookie, Origin: ORIGIN, "Content-Type": "audio/webm;codecs=opus" } });
      assert.equal(res.status, 200);
      assert.deepEqual(await res.json(), { ok: true, text: "aprueba el ticket doce", ms: 1840 });
      assert.deepEqual(w.timeouts, [120]); // the phone's connection may stay silent while the audio is transcribed
      assert.equal(w.outgoing.length, 1);
      assert.equal(w.outgoing[0].url, "http://orq-voz:8080/inference");
      assert.equal(w.outgoing[0].init.method, "POST");
      const form = w.outgoing[0].init.body as FormData;
      assert.equal(form.get("language"), "es");
      assert.equal(form.get("response_format"), "json");
      const file = form.get("file") as File;
      assert.equal(file.name, "voz.webm");
      assert.equal(file.type, "audio/webm");
      assert.deepEqual(new Uint8Array(await file.arrayBuffer()), audio);
    } finally {
      await w.done();
    }
  });

  test("no voice service, or one that fails: the 503 of the protocol", async () => {
    const down = { ok: false, error: "La voz no está disponible ahora." };
    const none = await world();
    try {
      const p = await paired(none);
      const res = await none.call("POST", "/voice", { body: audio, headers: { Cookie: p.cookie, "Content-Type": "audio/webm" } });
      assert.equal(res.status, 503);
      assert.deepEqual(await res.json(), down);
      assert.equal(none.outgoing.length, 0);
    } finally {
      await none.done();
    }
    const answers: (() => Response | Promise<Response>)[] = [
      () => new Response("fallo", { status: 500 }),
      () => new Response("no es json", { status: 200 }),
      () => Response.json({ error: "no pude" }),
      () => new Response(null, { status: 302, headers: { Location: "http://otro/" } }),
      () => Promise.reject(new Error("sin conexión")),
    ];
    for (const answer of answers) {
      const w = await world({ voiceUrl: "http://orq-voz:8080", answer });
      try {
        const p = await paired(w);
        const res = await w.call("POST", "/voice", { body: audio, headers: { Cookie: p.cookie, "Content-Type": "audio/ogg" } });
        assert.equal(res.status, 503);
        assert.deepEqual(await res.json(), down);
      } finally {
        await w.done();
      }
    }
  });

  test("only the phone, only audio, only from the relay's pages, and 25 MB at most", async () => {
    const w = await world({ origin: ORIGIN, voiceUrl: "http://orq-voz:8080", answer: () => Response.json({ text: "hola" }) });
    try {
      const p = await paired(w);
      const base = { Cookie: p.cookie, Origin: ORIGIN, "Content-Type": "audio/webm" };
      assert.equal((await w.call("POST", "/voice", { body: audio, headers: { Origin: ORIGIN, "Content-Type": "audio/webm" } })).status, 401);
      assert.equal((await w.call("POST", "/voice", { body: audio, headers: { ...base, Origin: "https://otro.ejemplo.net" } })).status, 403);
      assert.equal((await w.call("POST", "/voice", { body: audio, headers: { ...base, "Content-Type": "application/x-msdownload" } })).status, 415);
      assert.equal((await w.call("POST", "/voice", { headers: base })).status, 400);
      assert.equal((await w.call("GET", "/voice", { headers: base })).status, 405);

      const declared = await w.call("POST", "/voice", { body: audio, headers: { ...base, "Content-Length": String(25 * 1024 * 1024 + 1) } });
      assert.equal(declared.status, 413);
      let produced = 0;
      const endless = new ReadableStream<Uint8Array>({
        pull(controller) {
          produced += 1;
          controller.enqueue(new Uint8Array(1024 * 1024));
        },
      });
      const streamed = await w.call("POST", "/voice", { body: endless, headers: base });
      assert.equal(streamed.status, 413);
      assert.equal((await streamed.json()).ok, false);
      assert.ok(produced <= 27, `read ${produced} MB`);
      assert.equal(w.outgoing.length, 0); // none of these reached the voice service
    } finally {
      await w.done();
    }
  });

  test("twenty recordings a minute from one device, wherever it is, and two at a time in the whole relay", async () => {
    let release: (() => void)[] = [];
    const w = await world({
      voiceUrl: "http://orq-voz:8080",
      answer: () => new Promise<Response>((resolve) => release.push(() => resolve(Response.json({ text: "hola" })))),
    });
    try {
      const p = await paired(w);
      const q = await paired(w, "bbbbbbbbbbbb", "b");
      const speak = (who: Paired, from = CLIENT): Promise<Response> =>
        w.call("POST", "/voice", { body: audio, headers: { Cookie: who.cookie, "Content-Type": "audio/webm", "X-Real-IP": from } });

      // two are being transcribed: a third, whoever it is from, is asked to wait a little
      const one = speak(p);
      const two = speak(q, "198.51.100.78");
      await tick();
      assert.equal(release.length, 2);
      const third = await speak(p, "198.51.100.79");
      assert.equal(third.status, 429);
      assert.equal(third.headers.get("retry-after"), "5");
      assert.equal(typeof (await third.json()).error, "string");
      for (const done of release) done();
      assert.deepEqual([(await one).status, (await two).status], [200, 200]);

      // one device, one after another: the twenty-first of the minute waits for the minute to end
      release = [];
      const finish = async (pending: Promise<Response>): Promise<Response> => {
        await tick();
        for (const done of release.splice(0)) done();
        return pending;
      };
      for (let i = 2; i < 20; i++) assert.equal((await finish(speak(p))).status, 200, String(i)); // with the two above (one was told to wait): twenty
      w.clock.advance(45_000);
      const over = await speak(p);
      assert.equal(over.status, 429);
      assert.equal(over.headers.get("retry-after"), "15");
      assert.equal((await speak(p, "198.51.100.80")).status, 429); // moving to another address buys nothing
      assert.equal((await finish(speak(q))).status, 200); // the phone next to it, at the same address, has its own
      w.clock.advance(15_000);
      assert.equal((await finish(speak(p))).status, 200);
    } finally {
      await w.done();
    }
  });
});

describe("http: the web client", () => {
  test("the app's files, with the headers that keep anything foreign from running, framing or listening", async () => {
    const w = await world({ origin: ORIGIN });
    try {
      const csp =
        "default-src 'self'; script-src 'self'; style-src 'self'; font-src 'self'; img-src 'self' blob: data:; media-src 'self' blob:; " +
        "connect-src 'self' wss://orq.ejemplo.net; worker-src 'self'; manifest-src 'self'; frame-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'";
      assert.equal(staticCsp(ORIGIN), csp);
      const index = await w.call("GET", "/");
      assert.equal(index.status, 200);
      assert.equal(index.headers.get("content-type"), "text/html; charset=utf-8");
      assert.equal(index.headers.get("content-security-policy"), csp);
      assert.equal(index.headers.get("x-content-type-options"), "nosniff");
      assert.equal(index.headers.get("referrer-policy"), "no-referrer");
      assert.equal(index.headers.get("permissions-policy"), PERMISSIONS_POLICY);
      assert.equal(index.headers.get("cross-origin-opener-policy"), "same-origin");
      assert.equal(index.headers.get("cross-origin-resource-policy"), "same-origin");
      assert.equal(index.headers.get("x-frame-options"), "DENY");
      assert.equal(index.headers.get("cache-control"), "no-cache");
      assert.equal(index.headers.get("strict-transport-security"), null); // the gateway's to say: it is where TLS ends
      assert.equal(await index.text(), "<!doctype html><title>orq</title>");

      const worker = await w.call("GET", "/sw.js");
      assert.equal(worker.headers.get("content-type"), "text/javascript; charset=utf-8");
      assert.equal(worker.headers.get("cache-control"), "no-cache");
      assert.equal(worker.headers.get("content-security-policy"), csp);
      assert.equal((await w.call("GET", "/index.html")).status, 200);
      assert.equal((await w.call("GET", "/views/esquema.js")).status, 200);
      assert.equal((await w.call("GET", "/manifest.webmanifest")).headers.get("content-type"), "application/manifest+json; charset=utf-8");

      const head = await w.call("HEAD", "/sw.js");
      assert.equal(head.status, 200);
      assert.equal(await head.text(), "");
      assert.equal((await w.call("POST", "/")).status, 405);
    } finally {
      await w.done();
    }
  });

  test("what the policy lets through is exactly what the client uses", () => {
    const csp = staticCsp("https://orq.ejemplo.net");
    const directives = new Map(csp.split("; ").map((part) => [part.split(" ")[0], part.split(" ").slice(1)]));
    assert.deepEqual(directives.get("default-src"), ["'self'"]);
    assert.deepEqual(directives.get("script-src"), ["'self'"]);
    assert.deepEqual(directives.get("style-src"), ["'self'"]);
    assert.deepEqual(directives.get("font-src"), ["'self'"]);
    assert.deepEqual(directives.get("img-src"), ["'self'", "blob:", "data:"]);
    assert.deepEqual(directives.get("media-src"), ["'self'", "blob:"]);
    assert.deepEqual(directives.get("connect-src"), ["'self'", "wss://orq.ejemplo.net"]); // its own socket, and no other host's
    assert.deepEqual(directives.get("frame-ancestors"), ["'none'"]);
    // the preview's frame (relay/web/preview.js) never loads an address: nothing may navigate it (T-042)
    assert.deepEqual(directives.get("frame-src"), ["'none'"]);
    assert.deepEqual(directives.get("base-uri"), ["'none'"]);
    assert.deepEqual(directives.get("form-action"), ["'none'"]);
    assert.deepEqual(directives.get("object-src"), ["'none'"]);
    for (const banned of ["unsafe-inline", "unsafe-eval", "*", "http:", "https:", "ws:", "wss:"]) {
      assert.equal(csp.split(/[ ;]/).includes(banned) || csp.includes(`'${banned}'`), false, banned);
    }
    assert.ok(staticCsp("http://localhost:8000").includes("connect-src 'self' ws://localhost:8000;"));
    assert.ok(staticCsp(null).includes("connect-src 'self';")); // no public URL: only what `'self'` covers

    const allowed = new Map(PERMISSIONS_POLICY.split(", ").map((part) => part.split("=") as [string, string]));
    assert.equal(allowed.get("microphone"), "(self)");
    assert.equal(allowed.get("publickey-credentials-get"), "(self)");
    assert.equal(allowed.get("publickey-credentials-create"), "(self)");
    for (const [feature, list] of allowed) if (!["microphone", "publickey-credentials-get", "publickey-credentials-create"].includes(feature)) assert.equal(list, "()", feature);
    for (const off of ["camera", "geolocation", "payment", "usb"]) assert.equal(allowed.get(off), "()", off);
  });

  test("an unchanged file costs a 304", async () => {
    const w = await world();
    try {
      const first = await w.call("GET", "/sw.js");
      const etag = first.headers.get("etag") as string;
      assert.match(etag, /^W\/"[0-9a-f]+-[0-9a-f]+"$/);
      const again = await w.call("GET", "/sw.js", { headers: { "If-None-Match": etag } });
      assert.equal(again.status, 304);
      assert.equal(await again.text(), "");
      assert.equal((await w.call("GET", "/sw.js", { headers: { "If-None-Match": 'W/"otro"' } })).status, 200);
    } finally {
      await w.done();
    }
  });

  test("nothing outside the web folder, nothing hidden, no folders: a 404 with nothing in it", async () => {
    const w = await world();
    try {
      const paths = [
        "/..%2Ffuera.txt", "/..%2f..%2frelay.db", "/%2e%2e%2ffuera.txt", "/views/..%2F..%2Ffuera.txt", "/views%2F..%2F..%2Ffuera.txt",
        "/..%5Cfuera.txt", "/%5C..%5Cfuera.txt", "/views/%2e%2e/%2e%2e/fuera.txt", "/....//fuera.txt", "/.env", "/views/.oculto", "/%2Eenv",
        "/fuera.txt", "/relay.db", "/views", "/views/", "/no-existe.js", "/index.html%00.js", "/C:%5CWindows%5Cwin.ini", "/c:/windows/win.ini", "/%E0%A4%A",
        "/.well-known/security.txt", "/.well-known/", "/.git/config", "/wp-login.php", "/admin", "/api/v1/users", "/pc", "/pc/", "/pc/otra", "/f", "/session/x", "/key/x",
      ];
      for (const method of ["GET", "HEAD", "POST", "DELETE"]) {
        for (const path of paths) {
          const res = await w.call(method, path, { headers: { "X-Real-IP": `198.51.100.${method.length}` } });
          assert.equal(res.status, 404, `${method} ${path}`);
          assert.equal(await res.text(), "", `${method} ${path}`); // not a word: neither what is missing nor what is serving
          assert.equal(res.headers.get("content-type"), null, `${method} ${path}`);
          assert.equal(res.headers.get("x-content-type-options"), "nosniff");
          anonymous(res, `${method} ${path}`);
        }
      }
      // a route of the computer that does not exist is as absent with the token as without it
      assert.equal((await w.pc("POST", "/pc/otra", {})).status, 404);
    } finally {
      await w.done();
    }
  });
});

describe("http: limits", () => {
  test("240 requests a minute from one address for who shows no credential; then 429 until the minute ends", async () => {
    const w = await world();
    try {
      await paired(w);
      const paths = ["/", "/sw.js", "/push/key", "/no-existe", "/app/version", "/key", "/notices"];
      for (let i = 0; i < 240; i++) {
        const res = await w.call("GET", paths[i % paths.length]);
        assert.notEqual(res.status, 429, String(i));
      }
      w.clock.advance(12_500);
      for (const [method, path] of [["GET", "/"], ["GET", "/no-existe"], ["GET", "/key"], ["POST", "/session"], ["GET", `/f/${SID}/${KEY}`], ["GET", "/app/orq.apk"], ["POST", "/voice"]]) {
        const res = await w.call(method, path);
        assert.equal(res.status, 429, `${method} ${path}`);
        assert.equal(res.headers.get("retry-after"), "48");
        assert.deepEqual(await res.json(), { ok: false, error: "rate_limited" });
      }
      // it is about that address only,
      assert.equal((await w.call("GET", "/", { headers: { "X-Real-IP": "198.51.100.78" } })).status, 200);
      // never about the computer, which shares it,
      assert.equal((await w.pc("POST", `/pc/send?sid=${SID}`, batch())).status, 200);
      // nor about the health check or an upgrade to a socket, which have limits of their own
      assert.equal((await w.call("GET", "/health")).status, 200);
      assert.equal((await w.call("GET", "/ws", { headers: { Upgrade: "websocket" } })).status, 299);
      w.clock.advance(47_500);
      assert.equal((await w.call("GET", "/")).status, 200);
    } finally {
      await w.done();
    }
  });

  test("what strangers at its address spend is never taken from a phone that shows its credential", async () => {
    const w = await world({ door: true, voiceUrl: "http://orq-voz:8080", answer: () => Response.json({ text: "hola" }) });
    try {
      const p = await admitted(w);
      await w.pc("PUT", `/pc/file?sid=${SID}&key=${KEY}`, undefined, { body: sealedFile(4) });
      await publish(w, fakeApk(), 3);
      // a mobile carrier's address: somebody there scans the relay, and downloads the app over and over
      for (let i = 0; i < 6; i++) assert.equal((await w.call("GET", "/app/orq.apk")).status, 200);
      for (let i = 0; i < 300; i++) await w.call("GET", `/escaneo-${i}.php`);
      assert.equal((await w.call("GET", "/")).status, 429);
      assert.equal((await w.call("GET", "/key")).status, 429);
      // the phone, from that same address, with its cookie or with `Authorization`: everything it does
      const origin = { Origin: ORIGIN };
      const asked: [string, string, CallInit, number][] = [
        ["GET", "/", { headers: { Cookie: p.cookie } }, 200],
        ["GET", "/sw.js", { headers: { Cookie: p.cookie } }, 200],
        ["POST", "/session", { headers: { ...origin, Authorization: `Bearer ${p.id}.${p.a}.${p.pass}` } }, 204],
        ["GET", "/key", { headers: { Cookie: p.cookie } }, 200],
        ["GET", "/key", { headers: { Authorization: `Bearer ${p.id}.${p.a}` } }, 200],
        ["GET", "/notices", { headers: { Authorization: `Bearer ${p.id}.${p.a}` } }, 200],
        ["GET", `/f/${SID}/${KEY}`, { headers: { Cookie: p.cookie } }, 200],
        ["GET", "/push/key", { headers: { Cookie: p.cookie } }, 200],
        ["GET", "/app/version", { headers: { Cookie: p.cookie } }, 200],
        ["GET", "/app/orq.apk", { headers: { Cookie: p.cookie } }, 200],
        ["POST", "/voice", { headers: { ...origin, Cookie: p.cookie, "Content-Type": "audio/webm" }, body: new Uint8Array(64) }, 200],
        ["GET", "/ws", { headers: { ...origin, Cookie: p.cookie, Upgrade: "websocket" } }, 299],
      ];
      for (const [method, path, init, status] of asked) assert.equal((await w.call(method, path, init)).status, status, `${method} ${path}`);
      // a pass that expired does not make it a stranger: it is still that device, and is sent to the door
      w.clock.advance(1_000);
      const stale = await w.call("GET", `/f/${SID}/${KEY}`, { headers: { Cookie: `__Host-orq=${p.id}.${p.a}.${"p".repeat(43)}` } });
      assert.equal(stale.status, 401);
      assert.deepEqual(await stale.json(), { ok: false, error: "door" });
      // what does not buy a place: a credential that is not good, none at all, or a cookie another site sent
      for (const headers of [{ Cookie: `__Host-orq=${p.id}.${"z".repeat(43)}` }, { Authorization: `Bearer 000000000000.${p.a}` }, { Cookie: p.cookie, "Sec-Fetch-Site": "cross-site" }]) {
        const res = await w.call("GET", "/key", { headers });
        assert.equal(res.status, 429, JSON.stringify(headers));
        assert.deepEqual(await res.json(), { ok: false, error: "rate_limited" });
      }
    } finally {
      await w.done();
    }
  });

  test("a wrong credential from an address that has spent its budget is refused all the same, and still counts as a failure", async () => {
    const w = await world();
    try {
      const p = await paired(w);
      const wrong = { Cookie: `__Host-orq=${p.id}.${"z".repeat(43)}` };
      for (let i = 0; i < 240; i++) await w.call("GET", "/no-existe");
      w.clock.advance(55_000);
      // refused by the budget before any route looks at them: ten guesses, each a failed attempt
      for (let i = 0; i < 10; i++) {
        const res = await w.call("GET", "/key", { headers: wrong });
        assert.equal(res.status, 429);
        assert.equal(res.headers.get("retry-after"), "5");
      }
      w.clock.advance(6_000); // a new minute for the budget; the block for guessing has 54 s left
      const guess = await w.call("GET", "/key", { headers: wrong });
      assert.equal(guess.status, 429);
      assert.equal(guess.headers.get("retry-after"), "54");
      assert.equal((await w.call("GET", "/")).status, 200); // the block is for who brings a bad credential, nobody else
      assert.equal((await w.call("GET", "/key", { headers: { Cookie: p.cookie } })).status, 200);
      // without the guessing there is no block (no credential at all is nobody's guess, as on any route):
      // the budget alone forgets with its minute
      const v = await world();
      try {
        for (let i = 0; i < 250; i++) await v.call("GET", "/key");
        v.clock.advance(60_000);
        assert.equal((await v.call("GET", "/key", { headers: wrong })).status, 401);
      } finally {
        await v.done();
      }
    } finally {
      await w.done();
    }
  });

  test("a credential has its own budget, which no address gives back: 240 a minute per device, six downloads of the app", async () => {
    const w = await world();
    try {
      const p = await paired(w);
      const q = await paired(w, "bbbbbbbbbbbb", "b");
      await publish(w, fakeApk(), 3);
      // a credential that got out, used from a different address each time
      for (let i = 0; i < 240; i++) {
        const res = await w.call("GET", "/key", { headers: { Cookie: p.cookie, "X-Real-IP": `203.0.${Math.floor(i / 200)}.${i % 200}` } });
        assert.equal(res.status, 200, String(i));
      }
      w.clock.advance(20_000);
      for (const headers of [{ Cookie: p.cookie }, { Authorization: `Bearer ${p.id}.${p.a}` }, { Cookie: p.cookie, "X-Real-IP": "192.0.2.200" }]) {
        const res = await w.call("GET", "/key", { headers });
        assert.equal(res.status, 429);
        assert.equal(res.headers.get("retry-after"), "40");
      }
      // it spent nothing of anybody else's: not the addresses it came from, not the phone next to it
      assert.equal((await w.call("GET", "/", { headers: { "X-Real-IP": "203.0.0.0" } })).status, 200);
      assert.equal((await w.call("GET", "/key", { headers: { Cookie: q.cookie } })).status, 200);
      // the app's file: six for the device, and six more for nobody in particular at that address
      for (let i = 0; i < 6; i++) assert.equal((await w.call("GET", "/app/orq.apk", { headers: { Cookie: q.cookie, "X-Real-IP": `192.0.2.${i + 1}` } })).status, 200);
      assert.equal((await w.call("GET", "/app/orq.apk", { headers: { Cookie: q.cookie } })).status, 429);
      for (let i = 0; i < 6; i++) assert.equal((await w.call("GET", "/app/orq.apk")).status, 200);
      assert.equal((await w.call("GET", "/app/orq.apk")).status, 429);
      w.clock.advance(40_000);
      assert.equal((await w.call("GET", "/key", { headers: { Cookie: p.cookie } })).status, 200);
    } finally {
      await w.done();
    }
  });

  test("the computer has a budget too, far above what it sends, that only its token spends", async () => {
    const w = await world();
    try {
      await paired(w);
      for (let i = 0; i < 300; i++) await w.call("POST", `/pc/send?sid=${SID}`, { headers: { Authorization: `Bearer adivino-${i}` }, body: "{}" });
      for (let i = 0; i < 6000 - 2; i++) assert.equal((await w.pc("GET", `/pc/file?sid=${SID}&key=${KEY}`)).status, 404, String(i)); // `paired` made two
      w.clock.advance(30_000);
      const over = await w.pc("POST", `/pc/send?sid=${SID}`, batch());
      assert.equal(over.status, 429);
      assert.equal(over.headers.get("retry-after"), "30");
      assert.equal((await w.call("GET", "/")).status, 200); // the phones' budgets are other budgets
      w.clock.advance(30_000);
      assert.equal((await w.pc("POST", `/pc/send?sid=${SID}`, batch())).status, 200);
    } finally {
      await w.done();
    }
  });

  test("an IPv6 network spends one budget: its /64", async () => {
    const w = await world();
    try {
      for (let i = 0; i < 240; i++) assert.equal((await w.call("GET", "/", { headers: { "X-Real-IP": `2001:db8:1:2::${(i + 1).toString(16)}` } })).status, 200);
      assert.equal((await w.call("GET", "/", { headers: { "X-Real-IP": "2001:db8:1:2:ffff::1" } })).status, 429);
      assert.equal((await w.call("GET", "/", { headers: { "X-Real-IP": "2001:db8:1:3::1" } })).status, 200);
    } finally {
      await w.done();
    }
  });

  test("a phone hammering wrong credentials does not stop the computer nor the other phones at its address", async () => {
    const w = await world({ voiceUrl: "http://orq-voz:8080", answer: () => Response.json({ text: "hola" }) });
    try {
      const p = await paired(w);
      const q = await paired(w, "bbbbbbbbbbbb", "b");
      const stream = lines(await w.pc("GET", `/pc/stream?sid=${SID}`));
      await stream.next();
      // somebody at the house's address, with p's id and no idea of its A, tries a hundred times
      let refused = 0;
      for (let i = 0; i < 100; i++) {
        const res = await w.call("POST", "/session", { headers: { Authorization: `Bearer ${p.id}.${String(i).padStart(43, "x")}` } });
        assert.ok(res.status === 401 || res.status === 429);
        if (res.status === 429) refused += 1;
      }
      assert.equal(refused, 90); // ten were looked at; the rest were told to wait
      // the computer goes on as if nothing
      assert.equal((await w.pc("POST", `/pc/send?sid=${SID}`, batch({ to: "*", m: envelope("sigue") }))).status, 200);
      assert.equal((await w.pc("POST", "/pc/devices", devices(PC, w.declared))).status, 200);
      // the phone that was being guessed at, and the other one, with their real credentials: in
      assert.equal((await w.call("POST", "/session", { headers: { Authorization: `Bearer ${p.id}.${p.a}` } })).status, 204);
      assert.equal((await w.call("GET", "/key", { headers: { Cookie: q.cookie } })).status, 200);
      assert.equal((await w.call("POST", "/voice", { body: new Uint8Array(64), headers: { Cookie: q.cookie, "Content-Type": "audio/webm" } })).status, 200);
      const tab = socket(w, q); // a hello from the same address: welcome
      void w.core.receive(tab.sock, JSON.stringify({ t: "attach", sid: SID }));
      assert.deepEqual(await stream.next(), { t: "watchers", devs: [q.id] });
      await stream.cancel();
    } finally {
      await w.done();
    }
  });

  test("no answer says what serves it", async () => {
    const w = await world({ origin: ORIGIN, voiceUrl: "http://orq-voz:8080" });
    try {
      const p = await paired(w);
      await w.pc("PUT", `/pc/file?sid=${SID}&key=${KEY}`, undefined, { body: sealedFile(4) });
      await publish(w, fakeApk(), 3);
      const asked: [string, string, CallInit][] = [
        ["GET", "/health", {}], ["GET", "/", {}], ["GET", "/no-existe", {}], ["POST", "/", {}], ["GET", "/push/key", {}], ["GET", "/key", {}],
        ["GET", "/key", { headers: { Cookie: p.cookie } }], ["GET", "/notices", { headers: { Cookie: p.cookie } }], ["GET", `/f/${SID}/${KEY}`, { headers: { Cookie: p.cookie } }],
        ["POST", "/session", { headers: { Authorization: `Bearer ${p.id}.${p.a}` } }], ["POST", "/session", {}], ["GET", "/app/version", {}], ["GET", "/app/orq.apk", {}],
        ["GET", "/.well-known/assetlinks.json", {}], ["POST", "/pc/open", {}], ["POST", "/pc/open", { headers: { Authorization: `Bearer ${TOKEN}` }, body: "{" }],
        ["POST", "/pc/open", { headers: { Authorization: `Bearer ${TOKEN}` }, body: JSON.stringify({ v: 1 }) }], ["GET", "/ws", {}], ["POST", "/voice", { headers: { Cookie: p.cookie } }],
        ["GET", "/", { bare: true }], ["GET", "/", { address: NEIGHBOUR, headers: { "X-Real-IP": "8.8.8.8" } }],
      ];
      const seen = new Set<number>();
      for (const [method, path, init] of asked) {
        const res = await w.call(method, path, init);
        seen.add(res.status);
        anonymous(res, `${method} ${path} -> ${res.status}`);
        const text = await res.text();
        assert.equal(/\bbun\b|node\.?js|sqlite|stack|at .*\.ts:\d+/i.test(text), false, `${method} ${path}: ${text.slice(0, 80)}`);
      }
      for (const status of [200, 204, 400, 401, 403, 404, 405, 426]) assert.ok(seen.has(status), `no ${status} among ${[...seen].join(", ")}`);
    } finally {
      await w.done();
    }
  });
});
