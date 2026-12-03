/** The real server, end to end: `Bun.serve` on a port of its own, spoken to over HTTP and WebSocket.
 *
 * This is the part that only exists on Bun (the listening socket, the upgrade, the idle timeout, how a
 * dropped connection is reported, which headers the runtime adds by itself), so these tests run with
 * `bun test` and skip themselves under Node.
 */

import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { mkdir, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { ORIGIN, WebAuthnKey } from "./authenticator.ts";
import { afterAll, beforeAll, bunOnly, describe, isBun, lines, noticeId, phone, sealedFile, tempDir, VECTORS } from "./harness.ts";
import type { Phone } from "./harness.ts";

const TOKEN = "el-token-del-ordenador-0123456789";
const PC = "9f2c41aa07b3";
const SID = `${PC}-5e1d0c77`;
const KID = VECTORS.kid;
const KEY = "c0ffee".repeat(10) + "abcd";

type Json = Record<string, any>;

interface Started {
  base: string;
  ws: string;
  stop(): Promise<void>;
}

/** Start a relay with a data folder and a web folder of its own, on a port the system picks. The door is
 * off unless a test turns it on (it needs the relay's public URL, and then `Origin` is checked too). */
async function start(env: Record<string, string> = {}): Promise<Started> {
  const { startRelay } = await import("../src/server.ts");
  const dir = await tempDir();
  const web = join(dir.path, "web");
  await mkdir(web, { recursive: true });
  await writeFile(join(web, "index.html"), "<!doctype html><title>orq</title>");
  await writeFile(join(dir.path, "fuera.txt"), "fuera de la carpeta web");
  const running = await startRelay({
    env: { ORQ_RELAY_TOKEN: TOKEN, ORQ_RELAY_PORT: "0", ORQ_RELAY_DATA: join(dir.path, "data"), ORQ_RELAY_DOOR: "off", ...env },
    webDir: web,
    log: () => {},
  });
  return {
    base: `http://127.0.0.1:${running.port}`,
    ws: `ws://127.0.0.1:${running.port}/ws`,
    stop: async () => {
      await running.stop();
      await dir.remove();
    },
  };
}

const pc = (relay: Started, method: string, path: string, body?: unknown, extra: RequestInit = {}): Promise<Response> =>
  fetch(relay.base + path, {
    method,
    headers: { Authorization: `Bearer ${TOKEN}`, ...(body === undefined ? {} : { "Content-Type": "application/json" }) },
    body: body === undefined ? undefined : JSON.stringify(body),
    ...extra,
  });

interface Client {
  send(frame: Json): void;
  raw: WebSocket;
  /** The next frame; fails if none comes in `ms`. */
  next(ms?: number): Promise<Json>;
  closed: Promise<{ code: number; reason: string }>;
}

/** A phone: resolves once the socket is open, rejects if the relay would not upgrade it. */
function client(url: string, options?: unknown): Promise<Client> {
  return new Promise((resolve, reject) => {
    // The second argument (headers) is Bun's own extension to the WebSocket constructor.
    const raw: WebSocket = options === undefined ? new WebSocket(url) : new (WebSocket as any)(url, options);
    const queue: Json[] = [];
    const waiting: ((frame: Json) => void)[] = [];
    let done: (value: { code: number; reason: string }) => void = () => {};
    const closed = new Promise<{ code: number; reason: string }>((r) => {
      done = r;
    });
    raw.onmessage = (event) => {
      const frame = JSON.parse(String(event.data)) as Json;
      const waiter = waiting.shift();
      if (waiter) waiter(frame);
      else queue.push(frame);
    };
    raw.onerror = () => {};
    raw.onclose = (event) => {
      done({ code: event.code, reason: event.reason });
      reject(new Error(`closed before it opened (${event.code})`));
    };
    raw.onopen = () =>
      resolve({
        raw,
        closed,
        send: (frame) => raw.send(JSON.stringify(frame)),
        next: (ms = 3000) =>
          new Promise<Json>((got, failed) => {
            const ready = queue.shift();
            if (ready) return got(ready);
            const timer = setTimeout(() => failed(new Error("no frame arrived")), ms);
            waiting.push((frame) => {
              clearTimeout(timer);
              got(frame);
            });
          }),
      });
  });
}

const device = (p: Phone): Json => ({ id: p.id, auth: p.hash, name: "Teléfono de prueba", wrap: p.wrap });
const declare = (relay: Started, list: Json[], pairings: Json[] = [], kid = KID): Promise<Response> =>
  pc(relay, "POST", "/pc/devices", { v: 2, pc: PC, kid, devices: list, pairings });
const open = (relay: Started): Promise<Response> => pc(relay, "POST", "/pc/open", { v: 2, pc: PC, sid: SID, kid: KID, card: VECTORS.card });

/** Declare one phone (and only that one) and open the session. */
async function prepare(relay: Started, id = "a1b2c3d4e5f6"): Promise<Phone> {
  const p = await phone(id);
  assert.equal((await declare(relay, [device(p)])).status, 200);
  assert.equal((await open(relay)).status, 200);
  return p;
}

const hello = (p: Phone, extra: Json = {}): Json => ({ t: "hello", v: 2, dev: p.id, auth: p.a, ...extra });
const snapshot = { t: "x", as: "snapshot", k: VECTORS.k, c: VECTORS.snapshot };
const order = (n: number): Json => ({ t: "order", sid: SID, n, body: VECTORS.orderBody, sig: VECTORS.orderSig });

describe("server (Bun)", () => {
  let relay: Started;

  beforeAll(async () => {
    if (isBun) relay = await start();
  });
  afterAll(async () => {
    if (isBun && relay) await relay.stop();
  });

  bunOnly("health, the web client and its headers, and no way out of the web folder", async () => {
    const health = await fetch(`${relay.base}/health`);
    assert.equal(health.status, 200);
    assert.deepEqual(await health.json(), { ok: true, v: 2 });

    const index = await fetch(`${relay.base}/`);
    assert.equal(index.status, 200);
    assert.equal(index.headers.get("content-type"), "text/html; charset=utf-8");
    assert.equal(index.headers.get("cache-control"), "no-cache");
    assert.equal(index.headers.get("x-content-type-options"), "nosniff");
    assert.equal(index.headers.get("referrer-policy"), "no-referrer");
    assert.equal(index.headers.get("cross-origin-opener-policy"), "same-origin");
    assert.ok((index.headers.get("permissions-policy") ?? "").startsWith("microphone=(self)"));
    assert.ok((index.headers.get("content-security-policy") ?? "").startsWith("default-src 'self'; script-src 'self';"));
    assert.equal(await index.text(), "<!doctype html><title>orq</title>");

    for (const path of ["/..%2Ffuera.txt", "/%2e%2e%2ffuera.txt", "/..%5Cfuera.txt", "/.env", "/no-existe.js"]) {
      const res = await fetch(relay.base + path);
      assert.equal(res.status, 404, path);
      assert.equal(await res.text(), "", path);
    }
  });

  bunOnly("no answer says what serves it: the runtime adds no header of its own", async () => {
    const asked: [string, string, RequestInit][] = [
      ["GET", "/health", {}], ["GET", "/", {}], ["GET", "/no-existe", {}], ["POST", "/", {}], ["GET", "/push/key", {}], ["GET", "/key", {}],
      ["POST", "/session", {}], ["GET", "/app/version", {}], ["POST", "/pc/open", {}], ["GET", "/ws", {}],
      ["POST", "/pc/open", { headers: { Authorization: `Bearer ${TOKEN}` }, body: "{" }],
      ["POST", "/pc/open", { headers: { Authorization: `Bearer ${TOKEN}` }, body: JSON.stringify({ v: 1 }) }],
    ];
    for (const [method, path, init] of asked) {
      const res = await fetch(relay.base + path, { method, ...init });
      const what = `${method} ${path} -> ${res.status}`;
      for (const header of ["server", "x-powered-by", "via", "x-runtime"]) assert.equal(res.headers.get(header), null, `${what}: ${header}`);
      for (const [name, value] of res.headers) assert.equal(/bun|node\.?js/i.test(`${name}: ${value}`), false, `${what}: ${name}: ${value}`);
      const text = await res.text();
      assert.equal(/bun|node\.?js|sqlite/i.test(text), false, `${what}: ${text.slice(0, 80)}`);
    }
    // what is not HTTP as the relay speaks it gets no page from the runtime either
    const odd = await fetch(`${relay.base}/pc/send?sid=${SID}`, { method: "POST", headers: { Authorization: `Bearer ${TOKEN}`, "Content-Type": "application/json" }, body: "\u0000\u0001" });
    assert.equal(/bun/i.test(await odd.text()), false);
  });

  bunOnly("the computer needs its token, and must speak version 2", async () => {
    const none = await fetch(`${relay.base}/pc/open`, { method: "POST", body: "{}" });
    assert.equal(none.status, 401);
    const wrong = await fetch(`${relay.base}/pc/open`, { method: "POST", body: "{}", headers: { Authorization: "Bearer adivino" } });
    assert.equal(wrong.status, 401);
    assert.deepEqual(await wrong.json(), { ok: false, error: "unauthorized" });
    const old = await pc(relay, "POST", "/pc/open", { v: 1, pc: PC, sid: SID, name: "PC de escritorio", project: "reservas" });
    assert.equal(old.status, 426);
    assert.deepEqual(await old.json(), { ok: false, error: "version" });
  });

  bunOnly("a session end to end: stream, hello, attach, order, envelopes, close", async () => {
    const p = await prepare(relay);
    const abort = new AbortController();
    const response = await pc(relay, "GET", `/pc/stream?sid=${SID}`, undefined, { signal: abort.signal });
    assert.equal(response.status, 200);
    assert.equal(response.headers.get("content-type"), "application/x-ndjson");
    const stream = lines(response);
    assert.deepEqual(await stream.next(), { t: "watchers", devs: [] }); // the first line arrives at once: nothing is buffered

    const old = await client(relay.ws);
    old.send({ t: "hello", v: 1, dev: p.id, auth: p.a });
    assert.deepEqual([(await old.next()).code, (await old.closed).code], ["version", 1008]);

    const tab = await client(relay.ws);
    tab.send(hello(p));
    const welcome = await tab.next();
    assert.equal(welcome.t, "welcome");
    assert.equal(welcome.v, 2);
    assert.equal(welcome.dev, p.id);
    assert.equal(welcome.voice, false);
    assert.equal(welcome.door, "off");
    assert.equal("pass" in welcome, false);
    assert.match(welcome.push, /^[A-Za-z0-9_-]{87}$/);
    assert.deepEqual(welcome.key, { pc: PC, kid: KID, wrap: p.wrap });
    assert.deepEqual(welcome.sessions.map((s: Json) => [s.sid, s.pc, s.kid, s.card, s.online]), [[SID, PC, KID, VECTORS.card, true]]);

    tab.send({ t: "attach", sid: SID });
    assert.deepEqual(await stream.next(), { t: "watchers", devs: [p.id] });
    assert.deepEqual(await stream.next(), { t: "want", what: "snapshot", dev: p.id });

    const sent = await pc(relay, "POST", `/pc/send?sid=${SID}`, { v: 2, msgs: [{ to: p.id, m: snapshot }, { to: "*", m: { t: "x", k: VECTORS.k, c: VECTORS.notice } }] });
    assert.deepEqual(await sent.json(), { ok: true, watchers: 1 });
    assert.deepEqual(await tab.next(), { ...snapshot, sid: SID });
    assert.deepEqual(await tab.next(), { t: "x", k: VECTORS.k, c: VECTORS.notice, sid: SID });
    // a message in the clear is not carried
    const clear = await pc(relay, "POST", `/pc/send?sid=${SID}`, { v: 2, msgs: [{ to: "*", m: { t: "ev", ev: { kind: "text", summary: "hola" } } }] });
    assert.equal(clear.status, 400);
    assert.deepEqual(await clear.json(), { ok: false, error: "sealed_only" });

    tab.send(order(VECTORS.orderN));
    assert.deepEqual(await stream.next(), { t: "order", dev: p.id, n: VECTORS.orderN, body: VECTORS.orderBody, sig: VECTORS.orderSig });

    tab.send({ t: "ping" });
    assert.deepEqual(await tab.next(), { t: "ping" });

    // a second tab gets the kept picture, marked as such
    const other = await client(relay.ws);
    other.send(hello(p));
    await other.next();
    other.send({ t: "attach", sid: SID });
    assert.deepEqual(await other.next(), { ...snapshot, sid: SID, cached: true });
    // and the PC is asked for a fresh one: the kept picture may be old
    assert.deepEqual(await stream.next(), { t: "want", what: "snapshot", dev: p.id });
    other.raw.close();

    const closed = await pc(relay, "POST", `/pc/close?sid=${SID}`, {});
    assert.deepEqual(await closed.json(), { ok: true });
    const presence = await tab.next();
    assert.deepEqual([presence.t, presence.sid, presence.online], ["presence", SID, false]);
    await assert.rejects(stream.next(), /ended/); // the relay ended the response

    tab.send(order(VECTORS.orderN + 1));
    assert.deepEqual(await tab.next(), { t: "result", sid: SID, n: VECTORS.orderN + 1, ok: false, error: "El ordenador no está conectado." });
    abort.abort();
    tab.raw.close();
  });

  bunOnly("a computer that drops without saying goodbye is offline five seconds later", async () => {
    const p = await prepare(relay, "bbbbbbbbbbbb");
    const abort = new AbortController();
    const response = await pc(relay, "GET", `/pc/stream?sid=${SID}`, undefined, { signal: abort.signal });
    const stream = lines(response);
    await stream.next();
    const tab = await client(relay.ws);
    tab.send(hello(p));
    assert.equal((await tab.next()).sessions[0].online, true);

    const cut = Date.now();
    abort.abort(); // the connection is gone: Bun has to notice and tell the relay
    const presence = await tab.next(9000);
    assert.deepEqual([presence.t, presence.online], ["presence", false]);
    const waited = Date.now() - cut;
    assert.ok(waited >= 4500 && waited < 8500, `offline after ${waited} ms`);
    tab.raw.close();
  }, 15_000);

  bunOnly("a wrong credential is refused and the socket closed; so is a frame over 256 KB, and a binary one", async () => {
    const p = await prepare(relay, "cccccccccccc");
    const impostor = await client(relay.ws);
    impostor.send({ ...hello(p), auth: "z".repeat(43) });
    const refused = await impostor.next();
    assert.deepEqual([refused.t, refused.code], ["error", "unauthorized"]);
    assert.equal((await impostor.closed).code, 1008);

    const big = await client(relay.ws);
    big.send(hello(p));
    await big.next();
    big.send({ t: "ping", pad: "x".repeat(300 * 1024) });
    assert.equal((await big.closed).code, 1009);

    const binary = await client(relay.ws);
    binary.send(hello(p));
    await binary.next();
    binary.raw.send(new Uint8Array([1, 2, 3]));
    assert.equal((await binary.closed).code, 1003);
  });

  bunOnly("a new key of the house closes that computer's sockets with 4001, and they come back to the new one", async () => {
    const p = await prepare(relay, "abababababab");
    const tab = await client(relay.ws);
    tab.send(hello(p));
    assert.equal((await tab.next()).key.kid, KID);
    assert.equal((await declare(relay, [device(p)], [], "0badc0de")).status, 200);
    const gone = await tab.closed;
    assert.deepEqual([gone.code, gone.reason], [4001, "rotation"]);
    const back = await client(relay.ws);
    back.send(hello(p));
    assert.deepEqual((await back.next()).key, { pc: PC, kid: "0badc0de", wrap: p.wrap });
    back.raw.close();
    assert.equal((await declare(relay, [device(p)])).status, 200); // back to the key the other tests use
  });

  bunOnly("deliveries: opaque bytes uploaded by the computer, read by the phone with its cookie, by ranges too", async () => {
    const p = await prepare(relay, "dddddddddddd");
    const content = sealedFile(Uint8Array.from({ length: 3_000_000 - 38 }, (_, i) => i % 253));
    assert.equal((await pc(relay, "GET", `/pc/file?sid=${SID}&key=${KEY}`)).status, 404);
    const put = await fetch(`${relay.base}/pc/file?sid=${SID}&key=${KEY}`, {
      method: "PUT", body: content, headers: { Authorization: `Bearer ${TOKEN}`, "Content-Type": "application/octet-stream" },
    });
    assert.equal(put.status, 200);
    assert.deepEqual(await put.json(), { ok: true, bytes: content.length });
    assert.equal((await pc(relay, "GET", `/pc/file?sid=${SID}&key=${KEY}`)).status, 200);
    const clear = await fetch(`${relay.base}/pc/file?sid=${SID}&key=${"d".repeat(64)}`, {
      method: "PUT", body: "# Informe en claro\n".repeat(100), headers: { Authorization: `Bearer ${TOKEN}`, "Content-Type": "text/plain" },
    });
    assert.equal(clear.status, 400);
    assert.deepEqual(await clear.json(), { ok: false, error: "sealed_only" });

    const session = await fetch(`${relay.base}/session`, { method: "POST", headers: { Authorization: `Bearer ${p.id}.${p.a}` } });
    assert.equal(session.status, 204);
    assert.equal(session.headers.get("set-cookie"), `__Host-orq=${p.id}.${p.a}; Max-Age=31536000; Path=/; HttpOnly; Secure; SameSite=Strict`);
    const cookie = `__Host-orq=${p.id}.${p.a}`;

    const url = `${relay.base}/f/${SID}/${KEY}`;
    assert.equal((await fetch(url)).status, 401);
    assert.equal((await fetch(url, { headers: { Cookie: cookie, "Sec-Fetch-Site": "same-site" } })).status, 403); // a sibling subdomain
    const whole = await fetch(url, { headers: { Cookie: cookie } });
    assert.equal(whole.status, 200);
    assert.equal(whole.headers.get("content-type"), "application/octet-stream");
    assert.equal(whole.headers.get("content-disposition"), "attachment");
    assert.equal(whole.headers.get("content-security-policy"), "sandbox; default-src 'none'");
    assert.equal(whole.headers.get("x-content-type-options"), "nosniff");
    assert.equal(whole.headers.get("cache-control"), "private, max-age=31536000, immutable");
    assert.deepEqual(new Uint8Array(await whole.arrayBuffer()), content);

    const part = await fetch(url, { headers: { Cookie: cookie, Range: "bytes=100-199" } });
    assert.equal(part.status, 206);
    assert.equal(part.headers.get("content-range"), "bytes 100-199/3000000"); // once, not twice
    assert.equal(part.headers.get("content-length"), "100");
    assert.deepEqual(new Uint8Array(await part.arrayBuffer()), content.subarray(100, 200));

    const rest = await fetch(url, { headers: { Cookie: cookie, Range: "bytes=500000-" } }); // streamed from disk
    assert.equal(rest.status, 206);
    assert.equal(rest.headers.get("content-range"), "bytes 500000-2999999/3000000");
    assert.deepEqual(new Uint8Array(await rest.arrayBuffer()), content.subarray(500_000));

    const beyond = await fetch(url, { headers: { Cookie: cookie, Range: "bytes=3000000-" } });
    assert.equal(beyond.status, 416);
  });

  bunOnly("a body over its route's limit is refused: 8 MB for messages", async () => {
    await prepare(relay, "eeeeeeeeeeee");
    const res = await fetch(`${relay.base}/pc/send?sid=${SID}`, {
      method: "POST", body: new Uint8Array(8 * 1024 * 1024 + 1), headers: { Authorization: `Bearer ${TOKEN}` },
    });
    assert.equal(res.status, 413);
  });

  bunOnly("sealed notices: kept for the phone, handed over once, and a wait is answered when one comes", async () => {
    const p = await prepare(relay, "f0f0f0f0f0f0");
    const auth = { Authorization: `Bearer ${p.id}.${p.a}` };
    const started = Date.now();
    const waiting = fetch(`${relay.base}/notices?wait=20`, { headers: auth });
    await new Promise((resolve) => setTimeout(resolve, 300));
    const sent = await pc(relay, "POST", `/pc/send?sid=${SID}`, { v: 2, msgs: [{ to: p.id, m: { t: "x", as: "notice", id: VECTORS.noticeId, k: VECTORS.k, c: VECTORS.notice } }] });
    assert.equal(sent.status, 200);
    const res = await waiting;
    assert.equal(res.status, 200);
    const body = await res.json();
    assert.deepEqual(body.notices.map((n: Json) => [n.id, n.sid, n.k, n.c]), [[VECTORS.noticeId, SID, VECTORS.k, VECTORS.notice]]);
    assert.ok(Date.now() - started < 5000, "answered when the notice came, not when the wait ran out");
    assert.deepEqual(await (await fetch(`${relay.base}/notices`, { headers: auth })).json(), { notices: [] });

    // a short wait with nothing to hand over ends on time, with an empty list
    const idle = Date.now();
    assert.deepEqual(await (await fetch(`${relay.base}/notices?wait=1`, { headers: auth })).json(), { notices: [] });
    assert.ok(Date.now() - idle >= 900 && Date.now() - idle < 4000);

    // a phone that hangs up while it waits is handed nothing: the notice is still there afterwards
    const abort = new AbortController();
    const dropped = fetch(`${relay.base}/notices?wait=20`, { headers: auth, signal: abort.signal }).catch(() => null);
    await new Promise((resolve) => setTimeout(resolve, 300));
    abort.abort();
    await dropped;
    await new Promise((resolve) => setTimeout(resolve, 300)); // Bun has to notice the connection is gone
    await pc(relay, "POST", `/pc/send?sid=${SID}`, { v: 2, msgs: [{ to: p.id, m: { t: "x", as: "notice", id: noticeId(7), k: VECTORS.k, c: VECTORS.notice } }] });
    assert.equal((await (await fetch(`${relay.base}/notices`, { headers: auth })).json()).notices.length, 1);

    const key = await fetch(`${relay.base}/key`, { headers: auth });
    assert.deepEqual(await key.json(), { ok: true, pc: PC, kid: KID, wrap: p.wrap });
  }, 15_000);

  bunOnly("the Android app: published by the computer, served whole and by ranges, with Android's links", async () => {
    const fresh = await start();
    try {
      for (const path of ["/app/version", "/app/orq.apk", "/.well-known/assetlinks.json"]) assert.equal((await fetch(fresh.base + path)).status, 404, path);
      const apk = new Uint8Array(2_500_000).fill(7);
      apk.set([0x50, 0x4b, 0x03, 0x04], 0);
      const sha256 = createHash("sha256").update(apk).digest("hex");
      const query = (code: number, hash = sha256): string =>
        new URLSearchParams({ code: String(code), name: `0.${code}.0`, package: "tech.novaia.orq", cert: "ab".repeat(32), sha256: hash }).toString();
      const put = (code: number, body: Uint8Array, hash = sha256): Promise<Response> =>
        fetch(`${fresh.base}/pc/app?${query(code, hash)}`, { method: "PUT", body, headers: { Authorization: `Bearer ${TOKEN}`, "Content-Type": "application/octet-stream" } });

      assert.equal((await fetch(`${fresh.base}/pc/app?${query(3)}`, { method: "PUT", body: apk })).status, 401);
      const wrongHash = await put(3, apk, "0".repeat(64));
      assert.deepEqual([wrongHash.status, (await wrongHash.json()).error], [400, "sha256"]);
      const published = await put(3, apk);
      assert.equal(published.status, 200);
      assert.deepEqual(await published.json(), { ok: true, told: 0 });
      const older = await put(2, apk);
      assert.deepEqual([older.status, (await older.json()).error], [409, "downgrade"]);

      const version = await (await fetch(`${fresh.base}/app/version`)).json();
      assert.deepEqual([version.ok, version.code, version.name, version.bytes, version.sha256], [true, 3, "0.3.0", apk.length, sha256]);
      const file = await fetch(`${fresh.base}/app/orq.apk`);
      assert.equal(file.status, 200);
      assert.equal(file.headers.get("content-type"), "application/vnd.android.package-archive");
      assert.equal(file.headers.get("content-disposition"), 'attachment; filename="orq-0.3.0.apk"');
      assert.equal(file.headers.get("x-content-type-options"), "nosniff");
      const got = new Uint8Array(await file.arrayBuffer());
      assert.equal(createHash("sha256").update(got).digest("hex"), sha256);
      const part = await fetch(`${fresh.base}/app/orq.apk`, { headers: { Range: "bytes=0-3" } });
      assert.equal(part.status, 206);
      assert.deepEqual(new Uint8Array(await part.arrayBuffer()), Uint8Array.of(0x50, 0x4b, 0x03, 0x04));

      const links = await fetch(`${fresh.base}/.well-known/assetlinks.json`);
      assert.equal(links.headers.get("content-type"), "application/json");
      const said = await links.json();
      assert.deepEqual([said[0].target.package_name, said[0].target.sha256_cert_fingerprints[0].length], ["tech.novaia.orq", 95]);

      // six downloads a minute for one address (two were spent above)
      for (let i = 0; i < 4; i++) assert.equal((await fetch(`${fresh.base}/app/orq.apk`, { headers: { Range: "bytes=0-0" } })).status, 206);
      const seventh = await fetch(`${fresh.base}/app/orq.apk`);
      assert.equal(seventh.status, 429);
      assert.ok(Number(seventh.headers.get("retry-after")) >= 1);

      const p = await phone("a1b2c3d4e5f6");
      await declare(fresh, [device(p)]);
      const tab = await client(fresh.ws);
      tab.send(hello(p));
      assert.deepEqual((await tab.next()).app, { code: 3, name: "0.3.0" });
      tab.raw.close();
    } finally {
      await fresh.stop();
    }
  }, 20_000);

  bunOnly("with a public URL, a WebSocket from another origin is not upgraded", async () => {
    const strict = await start({ ORQ_RELAY_URL: "https://orq.ejemplo.net" });
    try {
      await assert.rejects(client(strict.ws, { headers: { Origin: "https://otro.ejemplo.net" } }));
      const plain = await fetch(`${strict.base}/ws`, { headers: { Origin: "https://otro.ejemplo.net" } });
      assert.equal(plain.status, 403);
      const ours = await client(strict.ws, { headers: { Origin: "https://orq.ejemplo.net" } });
      ours.raw.close();
      // the page may open its own socket, and no other host's
      const csp = (await fetch(`${strict.base}/`)).headers.get("content-security-policy") ?? "";
      assert.ok(csp.includes("connect-src 'self' wss://orq.ejemplo.net;"), csp);
    } finally {
      await strict.stop();
    }
  });

  bunOnly("the door, over a real socket: pair, register, come back with the pass, come back with the key", async () => {
    const guarded = await start({ ORQ_RELAY_URL: ORIGIN, ORQ_RELAY_DOOR: "on", ORQ_RELAY_DOOR_HOURS: "2" });
    try {
      const from = { headers: { Origin: ORIGIN } };
      const p = await phone("a1b2c3d4e5f6");
      const expires = Math.floor(Date.now() / 1000) + 600;
      assert.equal((await declare(guarded, [], [{ id: p.id, auth: p.hash, expires, wrap: p.wrap }])).status, 200);
      assert.equal((await open(guarded)).status, 200);

      const first = await client(guarded.ws, from);
      first.send(hello(p, { pair: true, name: "Android · Chrome" }));
      const door = await first.next();
      assert.deepEqual([door.t, door.rp, door.origin, door.registered, door.may_register], ["door", "orq.ejemplo.net", ORIGIN, [], true]);
      assert.match(door.challenge, /^[A-Za-z0-9_-]{43}$/);
      const key = await WebAuthnKey.create();
      first.send({ t: "door", ...(await key.register(door.challenge)) });
      const welcome = await first.next();
      assert.deepEqual([welcome.t, welcome.door], ["welcome", "on"]);
      assert.match(welcome.pass, /^[A-Za-z0-9_-]{43}$/);
      const now = Math.floor(Date.now() / 1000);
      assert.ok(Math.abs(welcome.pass_until - (now + 7200)) <= 5, `pass_until ${welcome.pass_until}`);
      first.raw.close();
      assert.equal((await declare(guarded, [device(p)])).status, 200);

      // with the pass: straight in, and the cookie lasts what the pass does
      const second = await client(guarded.ws, from);
      second.send(hello(p, { pass: welcome.pass }));
      const again = await second.next();
      assert.equal(again.t, "welcome");
      assert.equal("pass" in again, false);
      second.raw.close();
      const session = await fetch(`${guarded.base}/session`, { method: "POST", headers: { Authorization: `Bearer ${p.id}.${p.a}.${welcome.pass}`, Origin: ORIGIN } });
      assert.equal(session.status, 204);
      assert.match(session.headers.get("set-cookie") ?? "", new RegExp(`^__Host-orq=${p.id}\\.${p.a}\\.${welcome.pass}; Max-Age=7[0-9]{3}; Path=/; HttpOnly; Secure; SameSite=Strict$`));
      const bare = await fetch(`${guarded.base}/session`, { method: "POST", headers: { Authorization: `Bearer ${p.id}.${p.a}`, Origin: ORIGIN } });
      assert.deepEqual([bare.status, (await bare.json()).error], [401, "door"]);
      assert.equal((await fetch(`${guarded.base}/key`, { headers: { Authorization: `Bearer ${p.id}.${p.a}` } })).status, 200); // sealed: A is enough

      // without it: the door, and a wrong proof closes the socket with the error
      const third = await client(guarded.ws, from);
      third.send(hello(p));
      const asked = await third.next();
      assert.deepEqual([asked.t, asked.registered, asked.may_register], ["door", [{ id: key.id, kind: "webauthn" }], false]);
      third.send({ t: "door", ...(await key.assert(asked.challenge, { flags: 0x01 })) });
      const refused = await third.next();
      assert.deepEqual([refused.t, refused.code], ["error", "door"]);
      assert.equal((await third.closed).code, 1008);

      // the right proof: in, with a new pass
      const fourth = await client(guarded.ws, from);
      fourth.send(hello(p));
      const challenge = (await fourth.next()).challenge;
      fourth.send({ t: "door", ...(await key.assert(challenge)) });
      const back = await fourth.next();
      assert.equal(back.t, "welcome");
      assert.notEqual(back.pass, welcome.pass);
      fourth.raw.close();
    } finally {
      await guarded.stop();
    }
  }, 20_000);

  bunOnly("with the home filter, the client is who the gateway says in X-Real-IP", async () => {
    // these tests reach the relay from 127.0.0.1: here, that is the gateway
    const guarded = await start({ ORQ_RELAY_HOME: "203.0.113.7", ORQ_RELAY_PROXY: "127.0.0.1" });
    try {
      assert.equal((await fetch(`${guarded.base}/`, { headers: { "X-Real-IP": "203.0.113.7" } })).status, 200);
      assert.equal((await fetch(`${guarded.base}/`, { headers: { "X-Real-IP": "10.66.0.3" } })).status, 200);
      const outside = await fetch(`${guarded.base}/`, { headers: { "X-Real-IP": "8.8.8.8" } });
      assert.equal(outside.status, 403);
      assert.deepEqual(await outside.json(), { error: "home_only" });
      const silent = await fetch(`${guarded.base}/`); // the gateway always says whom it asks for
      assert.equal(silent.status, 400);
      assert.equal((await fetch(`${guarded.base}/health`, { headers: { "X-Real-IP": "8.8.8.8" } })).status, 200);
      assert.equal((await fetch(`${guarded.base}/health`)).status, 200);
    } finally {
      await guarded.stop();
    }
  });

  bunOnly("X-Real-IP from who is not the gateway is not believed", async () => {
    const elsewhere = await start({ ORQ_RELAY_HOME: "203.0.113.7", ORQ_RELAY_PROXY: "10.10.0.2" });
    try {
      assert.equal((await fetch(`${elsewhere.base}/`)).status, 200); // loopback, by its socket
      const posing = await fetch(`${elsewhere.base}/`, { headers: { "X-Real-IP": "203.0.113.7" } });
      assert.equal(posing.status, 403);
      assert.deepEqual(await posing.json(), { ok: false, error: "untrusted_proxy" });
    } finally {
      await elsewhere.stop();
    }
    const none = await start({ ORQ_RELAY_HOME: "203.0.113.7" }); // no gateway configured: one that shows up is refused
    try {
      assert.equal((await fetch(`${none.base}/`, { headers: { "X-Real-IP": "8.8.8.8" } })).status, 403);
      assert.equal((await fetch(`${none.base}/`)).status, 200);
    } finally {
      await none.stop();
    }
  });

  bunOnly("without its URL the door has nothing to be the door of: the relay does not start", async () => {
    const { startRelay } = await import("../src/server.ts");
    const dir = await tempDir();
    try {
      await assert.rejects(startRelay({ env: { ORQ_RELAY_TOKEN: TOKEN, ORQ_RELAY_PORT: "0", ORQ_RELAY_DATA: join(dir.path, "data") }, webDir: dir.path, log: () => {} }), /ORQ_RELAY_URL/);
    } finally {
      await dir.remove();
    }
  });

  bunOnly("what the relay learned is still there after a restart", async () => {
    const dir = await tempDir();
    try {
      const { startRelay } = await import("../src/server.ts");
      const env = { ORQ_RELAY_TOKEN: TOKEN, ORQ_RELAY_PORT: "0", ORQ_RELAY_DATA: join(dir.path, "data"), ORQ_RELAY_DOOR: "off" };
      const first = await startRelay({ env, webDir: dir.path, log: () => {} });
      const one: Started = { base: `http://127.0.0.1:${first.port}`, ws: `ws://127.0.0.1:${first.port}/ws`, stop: () => first.stop() };
      const p = await prepare(one);
      await pc(one, "POST", `/pc/send?sid=${SID}`, { v: 2, msgs: [{ to: "*", m: snapshot }] });
      const key = (await (await fetch(`${one.base}/push/key`)).json()).key;
      await first.stop();

      const second = await startRelay({ env, webDir: dir.path, log: () => {} });
      try {
        assert.equal((await (await fetch(`http://127.0.0.1:${second.port}/push/key`)).json()).key, key); // the same VAPID pair
        const tab = await client(`ws://127.0.0.1:${second.port}/ws`);
        tab.send(hello(p));
        const welcome = await tab.next();
        assert.deepEqual(welcome.sessions.map((s: Json) => [s.sid, s.online, s.card]), [[SID, false, VECTORS.card]]);
        assert.deepEqual(welcome.key, { pc: PC, kid: KID, wrap: p.wrap });
        tab.send({ t: "attach", sid: SID });
        assert.deepEqual(await tab.next(), { ...snapshot, sid: SID, cached: true }); // the sealed picture, as it was kept
        tab.raw.close();
      } finally {
        await second.stop();
      }
    } finally {
      await dir.remove();
    }
  });
});
