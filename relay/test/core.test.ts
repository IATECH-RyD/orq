import assert from "node:assert/strict";
import { CLOSE_ROTATED, Relay } from "../src/core.ts";
import type { Conn, Device, PcStream, Sock } from "../src/core.ts";
import { openDb } from "../src/store.ts";
import type { Db } from "../src/store.ts";
import { describe, envelope, FakeClock, noticeId, phone, seal, test, VECTORS } from "./harness.ts";
import type { Phone } from "./harness.ts";

/** Everything here runs with the door off: who gets in with what, and where each message goes. The door
 * itself has its own file (`door.test.ts`). */

const TOKEN = "el-token-del-ordenador-0123456789";
const PC = "9f2c41aa07b3";
const SID = `${PC}-5e1d0c77`;
const KID = VECTORS.kid;
const OTHER_PC = "0123456789ab";
const OTHER_SID = `${OTHER_PC}-aaaa1111`;
const ADDR = "203.0.113.7";

type Frame = Record<string, any>;

/** A phone's socket that remembers what it was sent. */
class FakeConn implements Conn {
  frames: Frame[] = [];
  closed: { code: number; reason: string } | null = null;
  send(text: string): void {
    this.frames.push(JSON.parse(text));
  }
  close(code: number, reason: string): void {
    this.closed = { code, reason };
  }
  take(): Frame[] {
    const got = this.frames;
    this.frames = [];
    return got;
  }
}

/** A computer's stream that remembers its lines. */
class FakeStream implements PcStream {
  lines: Frame[] = [];
  closed = false;
  write(line: string): void {
    assert.equal(line.includes("\n"), false);
    this.lines.push(JSON.parse(line));
  }
  close(): void {
    this.closed = true;
  }
  take(): Frame[] {
    const got = this.lines;
    this.lines = [];
    return got;
  }
}

interface World {
  db: Db;
  clock: FakeClock;
  relay: Relay;
  log: string[];
}

async function world(db?: Db, app: { code: number; name: string } | null = null): Promise<World> {
  const clock = new FakeClock();
  const log: string[] = [];
  const store = db ?? (await openDb(":memory:"));
  const relay = new Relay({ db: store, token: TOKEN, clock, voice: true, pushKey: "CLAVE-VAPID", door: null, app: () => app, log: (line) => log.push(line) });
  return { db: store, clock, relay, log };
}

const declare = (w: World, devices: (Phone & { name?: string })[], pairings: (Phone & { expires?: number })[] = [], pc = PC, kid = KID) =>
  w.relay.declareDevices({
    v: 2, pc, kid,
    devices: devices.map((d) => ({ id: d.id, auth: d.hash, name: d.name ?? "Teléfono de prueba", wrap: d.wrap })),
    pairings: pairings.map((p) => ({ id: p.id, auth: p.hash, expires: p.expires ?? w.clock.seconds + 600, wrap: p.wrap })),
  });

const open = (w: World, sid = SID, pc = PC, card: string = VECTORS.card, kid = KID) => w.relay.open({ v: 2, pc, sid, kid, card });

/** Connect a socket and say hello. */
function hello(w: World, who: { id: string; a: string }, extra: Frame = {}, addr = ADDR): { conn: FakeConn; sock: Sock } {
  const conn = new FakeConn();
  const sock = w.relay.connect(conn, addr);
  void w.relay.receive(sock, JSON.stringify({ t: "hello", v: 2, dev: who.id, auth: who.a, ...extra }));
  return { conn, sock };
}

const say = (w: World, sock: Sock, frame: Frame): void => void w.relay.receive(sock, JSON.stringify(frame));

const send = (w: World, msgs: unknown, sid = SID) => w.relay.send(sid, { v: 2, msgs });

/** The computer's heartbeat: an empty batch, every 20 s when it has nothing to say. */
const heartbeat = (w: World, sid = SID) => send(w, [], sid);

/** Let time pass with the computer alive: a heartbeat every 20 s. */
function alive(w: World, ms: number, sid = SID): void {
  for (let left = ms; left > 0; left -= 20_000) {
    w.clock.advance(Math.min(left, 20_000));
    heartbeat(w, sid);
  }
}

const order = (n: number, sid = SID, extra: Frame = {}): Frame => ({ t: "order", sid, n, body: VECTORS.orderBody, sig: VECTORS.orderSig, ...extra });

describe("core: the computer's token", () => {
  test("the right token passes; a wrong one, or none, does not", async () => {
    const w = await world();
    assert.equal(w.relay.authPc(`Bearer ${TOKEN}`, ADDR), "ok");
    assert.equal(w.relay.authPc(`Bearer ${TOKEN}x`, ADDR), "unauthorized");
    assert.equal(w.relay.authPc(`Bearer ${TOKEN.slice(0, -1)}`, ADDR), "unauthorized");
    assert.equal(w.relay.authPc(TOKEN, ADDR), "unauthorized");
    assert.equal(w.relay.authPc("Bearer ", ADDR), "unauthorized");
    assert.equal(w.relay.authPc(null, ADDR), "unauthorized");
  });

  test("ten failures in a minute block that address for whoever comes without the token, and only for it", async () => {
    const w = await world();
    for (let i = 0; i < 10; i++) assert.equal(w.relay.authPc("Bearer no", ADDR), "unauthorized");
    assert.deepEqual(w.relay.authPc("Bearer no", ADDR), { limited: 60 });
    assert.deepEqual(w.relay.authPc(null, ADDR), { limited: 60 });
    assert.equal(w.relay.authPc("Bearer no", "198.51.100.1"), "unauthorized");
    w.clock.advance(30_000);
    assert.deepEqual(w.relay.authPc("Bearer no", ADDR), { limited: 30 }); // insisting does not renew it
    w.clock.advance(30_001);
    assert.equal(w.relay.authPc("Bearer no", ADDR), "unauthorized");
  });

  test("the block never stops the computer itself: the whole house shares its address", async () => {
    const w = await world();
    for (let i = 0; i < 10; i++) w.relay.authPc("Bearer adivino", ADDR);
    assert.deepEqual(w.relay.authPc("Bearer adivino", ADDR), { limited: 60 });
    assert.equal(w.relay.authPc(`Bearer ${TOKEN}`, ADDR), "ok");
    assert.equal(w.relay.authPc(`Bearer ${TOKEN}`, ADDR), "ok");
  });

  test("nine failures are not ten", async () => {
    const w = await world();
    for (let i = 0; i < 9; i++) w.relay.authPc("Bearer no", ADDR);
    w.clock.advance(59_000);
    assert.equal(w.relay.authPc("Bearer no", "198.51.100.1"), "unauthorized");
    w.clock.advance(1_001); // the nine are over a minute old
    assert.equal(w.relay.authPc("Bearer no", ADDR), "unauthorized");
    assert.equal(w.relay.authPc("Bearer no", ADDR), "unauthorized");
  });

  test("who insists waits longer each time: a minute, a quarter of an hour, an hour", async () => {
    const w = await world();
    const burst = (): void => {
      for (let i = 0; i < 10; i++) w.relay.authPc("Bearer no", ADDR);
    };
    burst();
    assert.deepEqual(w.relay.authPc("Bearer no", ADDR), { limited: 60 });
    w.clock.advance(60_000);
    burst();
    assert.deepEqual(w.relay.authPc("Bearer no", ADDR), { limited: 900 });
    w.clock.advance(900_000);
    burst();
    assert.deepEqual(w.relay.authPc("Bearer no", ADDR), { limited: 3600 });
    w.clock.advance(3_600_000 + 30 * 60_000); // half an hour of quiet after the block: not forgotten yet
    burst();
    assert.deepEqual(w.relay.authPc("Bearer no", ADDR), { limited: 3600 });
    w.clock.advance(3_600_000 + 60 * 60_000); // an hour of quiet: it starts again
    burst();
    assert.deepEqual(w.relay.authPc("Bearer no", ADDR), { limited: 60 });
  });

  test("the computer's failures and the phones' are counted apart", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6", "a");
    declare(w, [p]);
    for (let i = 0; i < 10; i++) w.relay.authPhone(`${p.id}.${"z".repeat(43)}`, ADDR);
    assert.deepEqual(w.relay.authPhone(`${p.id}.${"z".repeat(43)}`, ADDR), { limited: 60 });
    assert.equal(w.relay.authPc("Bearer no", ADDR), "unauthorized"); // the computer's count is untouched
    for (let i = 0; i < 10; i++) w.relay.authPc("Bearer no", "198.51.100.5");
    assert.deepEqual(w.relay.authPc("Bearer no", "198.51.100.5"), { limited: 60 });
    assert.equal(w.relay.authPhone(`${p.id}.${"z".repeat(43)}`, "198.51.100.5"), "unauthorized");
  });
});

describe("core: declaring devices", () => {
  test("what is not as the protocol says is refused whole", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6");
    const device = { id: p.id, auth: p.hash, name: "Teléfono de prueba", wrap: VECTORS.wrap };
    const good = { v: 2, pc: PC, kid: KID, devices: [device], pairings: [] };
    const wrong: unknown[] = [
      null, [], "x", { ...good, pc: "9F2C41AA07B3" }, { ...good, pc: "corto" }, { ...good, devices: "no" },
      { ...good, kid: undefined }, { ...good, kid: "5E1D0C77" }, { ...good, kid: "5e1d0c7" }, { ...good, kid: 5 },
      { ...good, devices: [{ ...device, id: "A1B2C3D4E5F6" }] }, { ...good, devices: [{ ...device, auth: "zz" }] },
      { ...good, devices: [{ ...device, id: "a1b2c3d4e5f6'--" }] }, { ...good, devices: [null] },
      { ...good, devices: [{ id: p.id, auth: p.hash, name: "sin envoltura" }] }, { ...good, devices: [{ ...device, wrap: VECTORS.wrap.slice(1) }] },
      { ...good, devices: [{ ...device, wrap: `${VECTORS.wrap.slice(0, 79)}=` }] }, { ...good, devices: [{ ...device, wrap: VECTORS.card }] },
      { ...good, pairings: [{ id: p.id, auth: p.hash, wrap: VECTORS.wrap }] }, { ...good, pairings: [{ id: p.id, auth: p.hash, expires: "mañana", wrap: VECTORS.wrap }] },
      { ...good, pairings: [{ id: p.id, auth: p.hash, expires: 1764300600 }] },
      { ...good, devices: new Array(101).fill(device) },
    ];
    for (const body of wrong) assert.deepEqual(w.relay.declareDevices(body), { ok: false, status: 400, error: "bad_request" }, JSON.stringify(body)?.slice(0, 80));
    assert.deepEqual(w.relay.declareDevices(good), { ok: true, paired: [] });
  });

  test("only version 2 is spoken: the computer is told with a 426", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6");
    const body = { pc: PC, kid: KID, devices: [{ id: p.id, auth: p.hash, name: "Teléfono de prueba", wrap: p.wrap }], pairings: [] };
    for (const v of [1, 3, "2", undefined, null]) {
      assert.deepEqual(w.relay.declareDevices({ ...body, v }), { ok: false, status: 426, error: "version" }, String(v));
      assert.deepEqual(w.relay.open({ v, pc: PC, sid: SID, kid: KID, card: VECTORS.card }), { ok: false, status: 426, error: "version" }, String(v));
    }
    assert.equal(w.db.all("SELECT id FROM devices").length, 0);
    assert.deepEqual(w.relay.declareDevices({ ...body, v: 2 }), { ok: true, paired: [] });
    open(w);
    assert.deepEqual(w.relay.send(SID, { v: 1, msgs: [] }), { ok: false, status: 426, error: "version" });
    assert.deepEqual(w.relay.send(SID, { msgs: [] }), { ok: false, status: 426, error: "version" });
    assert.deepEqual(w.relay.send(SID, { v: 2, msgs: [] }), { ok: true, watchers: 0 });
  });

  test("another computer's device is not taken over", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6");
    assert.equal(declare(w, [p]).ok, true);
    assert.deepEqual(declare(w, [p], [], OTHER_PC), { ok: false, status: 409, error: "conflict" });
    assert.deepEqual(declare(w, [], [p], OTHER_PC), { ok: false, status: 409, error: "conflict" });
    assert.equal(hello(w, p).conn.frames[0].t, "welcome"); // still the first computer's
  });

  test("a device that leaves the list is disconnected at once and loses its subscriptions and notices", async () => {
    const w = await world();
    const stays = await phone("a1b2c3d4e5f6", "a");
    const leaves = await phone("ffffffffffff", "b");
    declare(w, [stays, leaves]);
    open(w);
    const a = hello(w, stays);
    const b = hello(w, leaves);
    w.relay.subscribe(leaves.id, "https://push.ejemplo.net/b", "", "");
    w.relay.subscribe(stays.id, "https://push.ejemplo.net/a", "", "");
    send(w, [{ to: "*", m: envelope("te espera", { as: "notice", id: noticeId(1) }) }]);
    a.conn.take();
    b.conn.take();

    assert.equal(declare(w, [stays]).ok, true);
    assert.deepEqual(b.conn.frames.map((f) => [f.t, f.code]), [["error", "unauthorized"]]);
    assert.ok(b.conn.closed);
    assert.equal(a.conn.closed, null);
    assert.deepEqual(w.relay.endpoints([stays.id, leaves.id]), ["https://push.ejemplo.net/a"]);
    assert.equal(w.relay.takeNotices(leaves.id).length, 0);
    assert.equal(w.relay.takeNotices(stays.id).length, 1);
    assert.equal(hello(w, leaves).conn.frames[0].code, "unauthorized"); // and cannot come back
  });

  test("a device whose credential the computer replaced is disconnected too", async () => {
    const w = await world();
    const before = await phone("a1b2c3d4e5f6", "a");
    const after = await phone("a1b2c3d4e5f6", "b");
    declare(w, [before]);
    const old = hello(w, before);
    declare(w, [after]);
    assert.ok(old.conn.closed);
    assert.equal(hello(w, before).conn.frames[0].t, "error");
    assert.equal(hello(w, after).conn.frames[0].t, "welcome");
  });
});

describe("core: the key of the house", () => {
  test("each phone is given its own sealed copy, in the welcome and when it asks", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6", "a");
    const q = await phone("bbbbbbbbbbbb", "b");
    declare(w, [p, q]);
    assert.deepEqual(hello(w, p).conn.frames[0].key, { pc: PC, kid: KID, wrap: p.wrap });
    assert.deepEqual(hello(w, q).conn.frames[0].key, { pc: PC, kid: KID, wrap: q.wrap });
    assert.deepEqual(w.relay.keyFor(w.relay.authPhone(`${q.id}.${q.a}`, ADDR) as Device), { pc: PC, kid: KID, wrap: q.wrap });
  });

  test("a new kid is a rotation: that computer's phones are closed with 4001, and its picture and notices are dropped", async () => {
    const w = await world();
    const stays = await phone("a1b2c3d4e5f6", "a");
    const revoked = await phone("ffffffffffff", "b");
    const other = await phone("cccccccccccc", "c");
    declare(w, [stays, revoked]);
    declare(w, [other], [], OTHER_PC, "aaaaaaaa");
    open(w);
    open(w, OTHER_SID, OTHER_PC, VECTORS.card, "aaaaaaaa");
    send(w, [{ to: "*", m: envelope("foto", { as: "snapshot" }) }, { to: "*", m: envelope("aviso", { as: "notice", id: noticeId(1) }) }]);
    send(w, [{ to: "*", m: envelope("foto ajena", { as: "snapshot" }) }, { to: "*", m: envelope("aviso ajeno", { as: "notice", id: noticeId(1) }) }], OTHER_SID);
    const a = hello(w, stays);
    const b = hello(w, revoked);
    const c = hello(w, other);
    for (const x of [a, b, c]) x.conn.take();

    // the same kid again: nothing happens
    assert.equal(declare(w, [stays, revoked]).ok, true);
    assert.equal(a.conn.closed, null);
    assert.equal(w.relay.takeNotices(revoked.id).length, 1);

    // the computer revokes one phone: a new key of the house, new copies for those who stay
    const rewrapped = { ...stays, wrap: seal("otra envoltura", 32) };
    assert.equal(rewrapped.wrap.length, 80);
    assert.equal(declare(w, [rewrapped], [], PC, "0badc0de").ok, true);
    assert.deepEqual(b.conn.frames.map((f) => [f.t, f.code]), [["error", "unauthorized"]]); // the one that is out is told so
    assert.deepEqual(a.conn.closed, { code: CLOSE_ROTATED, reason: "rotation" });
    assert.equal(CLOSE_ROTATED, 4001);
    assert.deepEqual(a.conn.frames, []); // no error: nothing is wrong with it, it just has to come back
    assert.equal(c.conn.closed, null); // another computer's phone is not touched

    // what was kept was sealed with the old key: gone
    assert.deepEqual(w.relay.takeNotices(stays.id), []);
    const back = hello(w, stays);
    assert.deepEqual(back.conn.take()[0].key, { pc: PC, kid: "0badc0de", wrap: rewrapped.wrap });
    say(w, back.sock, { t: "attach", sid: SID });
    assert.deepEqual(back.conn.take(), []); // no cached picture
    // and the other computer's are where they were
    assert.equal(w.relay.takeNotices(other.id).length, 1);
    say(w, c.sock, { t: "attach", sid: OTHER_SID });
    assert.equal(c.conn.take()[0].cached, true);
  });

  test("a session opened again with another kid loses its picture", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6");
    declare(w, [p]);
    open(w);
    send(w, [{ to: "*", m: envelope("foto", { as: "snapshot" }) }]);
    const { conn, sock } = hello(w, p);
    conn.take();
    open(w, SID, PC, seal("otra tarjeta"), "0badc0de");
    const list = conn.take();
    assert.deepEqual(list.map((f) => f.t), ["sessions"]);
    assert.deepEqual([list[0].sessions[0].kid, list[0].sessions[0].card], ["0badc0de", seal("otra tarjeta")]);
    say(w, sock, { t: "attach", sid: SID });
    assert.deepEqual(conn.take(), []);
  });
});

describe("core: hello", () => {
  test("a known device is welcomed with what the protocol lists", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6");
    declare(w, [p]);
    open(w);
    const { conn } = hello(w, p);
    assert.deepEqual(conn.frames, [{
      t: "welcome", v: 2, dev: p.id, voice: true, push: "CLAVE-VAPID", door: "off",
      key: { pc: PC, kid: KID, wrap: p.wrap },
      sessions: [{ sid: SID, pc: PC, kid: KID, card: VECTORS.card, online: true, since: w.clock.seconds, seen: w.clock.seconds }],
      wake: false,
    }]);
    assert.equal(conn.closed, null);
  });

  test("with the door off there is no pass, and one that is offered is not looked at", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6");
    declare(w, [p]);
    const { conn } = hello(w, p, { pass: "x".repeat(43) });
    assert.equal(conn.frames[0].t, "welcome");
    assert.equal(conn.frames[0].door, "off");
    assert.equal("pass" in conn.frames[0], false);
    assert.equal("pass_until" in conn.frames[0], false);
    assert.equal(w.relay.guarded, false);
    assert.equal(w.db.all("SELECT hash FROM passes").length, 0);
  });

  test("the welcome says which app is published, when one is", async () => {
    const db = await openDb(":memory:");
    const w = await world(db, { code: 3, name: "0.3.0" });
    const p = await phone("a1b2c3d4e5f6");
    declare(w, [p]);
    assert.deepEqual(hello(w, p).conn.frames[0].app, { code: 3, name: "0.3.0" });
    const none = await world();
    declare(none, [p]);
    assert.equal("app" in hello(none, p).conn.frames[0], false);
  });

  test("a wrong A, an unknown device or a malformed hello: unauthorized, and closed", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6", "a");
    const impostor = await phone("a1b2c3d4e5f6", "z");
    declare(w, [p]);
    for (const who of [impostor, await phone("000000000000"), { id: "A1B2C3D4E5F6", a: p.a }, { id: p.id, a: "corta" }, { id: p.id, a: p.hash }]) {
      const { conn } = hello(w, who);
      assert.deepEqual(conn.frames.map((f) => [f.t, f.code]), [["error", "unauthorized"]], JSON.stringify(who));
      assert.equal(typeof conn.frames[0].text, "string");
      assert.deepEqual(conn.closed, { code: 1008, reason: "unauthorized" });
    }
  });

  test("another version of the protocol is told so", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6");
    declare(w, [p]);
    for (const v of [1, 3, "2", undefined]) {
      const conn = new FakeConn();
      const sock = w.relay.connect(conn, ADDR);
      void w.relay.receive(sock, JSON.stringify({ t: "hello", v, dev: p.id, auth: p.a }));
      assert.deepEqual(conn.frames.map((f) => [f.t, f.code]), [["error", "version"]], String(v));
      assert.ok(conn.closed);
    }
  });

  test("a socket that says nothing for three seconds is closed; one that said hello is not", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6");
    declare(w, [p]);
    const silent = new FakeConn();
    w.relay.connect(silent, ADDR);
    const { conn } = hello(w, p);
    w.clock.advance(2_999);
    assert.equal(silent.closed, null);
    w.clock.advance(1);
    assert.deepEqual(silent.closed, { code: 1008, reason: "sin saludo" });
    assert.deepEqual(silent.frames, []); // no `error` frame: the phone has done nothing wrong that it should stop for
    w.clock.advance(60_000);
    assert.equal(conn.closed, null);
  });

  test("before hello, nothing else is listened to", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6");
    declare(w, [p]);
    open(w);
    for (const first of [{ t: "attach", sid: SID }, order(1), { t: "ping" }, { t: "door", assert: {} }]) {
      const conn = new FakeConn();
      void w.relay.receive(w.relay.connect(conn, ADDR), JSON.stringify(first));
      assert.deepEqual(conn.frames, []);
      assert.ok(conn.closed);
    }
  });

  test("what is not a JSON object closes the socket", async () => {
    const w = await world();
    for (const text of ["", "hola", "[1,2]", "null", "7", '{"sin":"t"}', '{"t":7}']) {
      const conn = new FakeConn();
      void w.relay.receive(w.relay.connect(conn, ADDR), text);
      assert.equal(conn.closed?.code, 1007, text);
    }
  });

  test("ten failed hellos in a minute from one address: whoever guesses there waits, and its real phones still get in", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6", "a");
    const q = await phone("bbbbbbbbbbbb", "b");
    const impostor = await phone("a1b2c3d4e5f6", "z");
    declare(w, [p, q]);
    for (let i = 0; i < 10; i++) assert.equal(hello(w, impostor).conn.frames[0].code, "unauthorized");
    // the address is blocked for who has no good credential: "busy" (try later), never a verdict on the phone
    const guess = hello(w, impostor);
    assert.deepEqual(guess.conn.frames.map((f) => [f.t, f.code]), [["error", "busy"]]);
    assert.deepEqual(w.relay.authPhone(`${p.id}.${"z".repeat(43)}`, ADDR), { limited: 60 });
    assert.deepEqual(w.relay.authSession(`${p.id}.${"z".repeat(43)}`, ADDR), { limited: 60 });
    // the phone it was guessing at, and another one in the same house, are not locked out
    assert.equal(hello(w, p).conn.frames[0].t, "welcome");
    assert.equal(hello(w, q).conn.frames[0].t, "welcome");
    assert.equal((w.relay.authPhone(`${q.id}.${q.a}`, ADDR) as Device).id, q.id);
    assert.equal((w.relay.authSession(`${p.id}.${p.a}`, ADDR) as { device: Device }).device.id, p.id);
    // and so is the computer, which lives at that address too
    assert.equal(w.relay.authPc(`Bearer ${TOKEN}`, ADDR), "ok");
    assert.equal(hello(w, impostor, {}, "198.51.100.1").conn.frames[0].code, "unauthorized"); // elsewhere, a plain no
    w.clock.advance(61_000);
    assert.equal(hello(w, impostor).conn.frames[0].code, "unauthorized");
  });

  test("eight sockets that have not said hello per address: the ninth takes the place of the one that has waited longest", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6");
    declare(w, [p]);
    const silent: FakeConn[] = [];
    const socks: Sock[] = [];
    for (let i = 0; i < 8; i++) {
      silent.push(new FakeConn());
      socks.push(w.relay.connect(silent[i], ADDR));
    }
    const elsewhere = new FakeConn();
    w.relay.connect(elsewhere, "198.51.100.1");
    assert.ok(silent.every((conn) => conn.closed === null));
    // somebody at that address holds all of its places, and a phone there still gets in: it is never
    // the newcomer who is turned away, and never another address that pays
    const { conn } = hello(w, p);
    assert.equal(conn.frames[0].t, "welcome");
    assert.deepEqual(silent[0].closed, { code: 1013, reason: "sin sitio" });
    assert.deepEqual(silent[0].frames, []);
    assert.equal(silent[1].closed, null);
    assert.equal(elsewhere.closed, null);
    // the phone said hello and waits no more: seven are left, and the next one needs nobody's place
    w.relay.connect(new FakeConn(), ADDR);
    assert.equal(silent[1].closed, null);
    w.relay.connect(new FakeConn(), ADDR);
    assert.deepEqual(silent[1].closed, { code: 1013, reason: "sin sitio" });
    // one that left frees its place
    w.relay.disconnect(socks[2]);
    w.relay.connect(new FakeConn(), ADDR);
    assert.equal(silent[3].closed, null);
    w.clock.advance(3_000); // and they all give it up after three seconds
    assert.deepEqual(silent[3].closed, { code: 1008, reason: "sin saludo" });
    assert.equal(conn.closed, null);
  });

  test("a socket that came with its device's credential waits in that device's places, out of the reach of strangers", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6");
    declare(w, [p]);
    // the phone's upgrade carried its cookie; it has not said hello yet
    const mine = new FakeConn();
    const sock = w.relay.connect(mine, ADDR, p.id);
    // its own address fills up and churns, and then so does the whole relay, from everywhere
    for (let i = 0; i < 40; i++) w.relay.connect(new FakeConn(), ADDR);
    for (let i = 0; i < 400; i++) w.relay.connect(new FakeConn(), `198.51.${Math.floor(i / 200)}.${i % 200}`);
    assert.equal(mine.closed, null);
    say(w, sock, { t: "hello", v: 2, dev: p.id, auth: p.a });
    assert.equal(mine.frames[0].t, "welcome");
    // a credential that got out is held to its own device's eight places, wherever it is used from
    const copies: FakeConn[] = [];
    for (let i = 0; i < 9; i++) {
      copies.push(new FakeConn());
      w.relay.connect(copies[i], `192.0.2.${i + 1}`, p.id);
    }
    assert.deepEqual(copies[0].closed, { code: 1013, reason: "sin sitio" });
    assert.equal(copies[1].closed, null);
    // and when nothing but vouched-for sockets wait, it is one of those that makes room
    const w2 = await world();
    const first = new FakeConn();
    w2.relay.connect(first, ADDR, "000000000000");
    for (let i = 1; i < 128; i++) w2.relay.connect(new FakeConn(), ADDR, i.toString(16).padStart(12, "0"));
    assert.equal(first.closed, null);
    w2.relay.connect(new FakeConn(), ADDR);
    assert.deepEqual(first.closed, { code: 1013, reason: "sin sitio" });
  });

  test("when every waiting place is taken, the one that has waited longest makes room", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6");
    declare(w, [p]);
    const silent: FakeConn[] = [];
    for (let i = 0; i < 128; i++) {
      const conn = new FakeConn();
      silent.push(conn);
      w.relay.connect(conn, `198.51.${Math.floor(i / 200)}.${i % 200}`);
      w.clock.advance(10);
    }
    assert.ok(silent.every((conn) => conn.closed === null));
    // the places are full, and a phone still gets in: it is never the newcomer who is turned away
    const { conn } = hello(w, p);
    assert.equal(conn.frames[0].t, "welcome");
    assert.deepEqual(silent[0].closed, { code: 1013, reason: "sin sitio" });
    assert.deepEqual(silent[0].frames, []);
    assert.equal(silent[1].closed, null);
    // the phone left the waiting room when it said hello: the next one in needs nobody's place
    w.relay.connect(new FakeConn(), "203.0.113.200");
    assert.equal(silent[1].closed, null);
    w.relay.connect(new FakeConn(), "203.0.113.201");
    assert.deepEqual(silent[1].closed, { code: 1013, reason: "sin sitio" });
    assert.equal(silent[2].closed, null);
    assert.equal(conn.closed, null); // who said hello is not waiting, and is never the one to go
  });

  test("when the relay's waiting places are all taken, the address that holds the most gives one up, not the phone with its one", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6");
    declare(w, [p]);
    // a phone opens its socket and, before its hello arrives, somebody fills the rest from many addresses
    const mine = new FakeConn();
    const sock = w.relay.connect(mine, ADDR);
    const theirs: FakeConn[][] = [];
    for (let a = 0; a < 127; a++) {
      const from = Math.floor(a / 3); // three from each address, one from the last
      (theirs[from] ??= []).push(new FakeConn());
      w.relay.connect(theirs[from][theirs[from].length - 1], `198.51.100.${from + 1}`);
    }
    assert.equal(mine.closed, null);
    // every newcomer now puts out one of theirs: the oldest of the first address that holds the most
    w.relay.connect(new FakeConn(), "192.0.2.1");
    assert.deepEqual(theirs[0][0].closed, { code: 1013, reason: "sin sitio" });
    assert.equal(theirs[0][1].closed, null);
    w.relay.connect(new FakeConn(), "192.0.2.2");
    assert.deepEqual(theirs[1][0].closed, { code: 1013, reason: "sin sitio" });
    assert.equal(theirs[0][1].closed, null);
    // hundreds more, each from an address of its own: the phone, the oldest of all, is still waiting
    for (let i = 0; i < 80; i++) w.relay.connect(new FakeConn(), `203.0.${Math.floor(i / 200) + 1}.${i % 200}`);
    assert.equal(mine.closed, null);
    assert.equal(theirs.flat().filter((conn) => conn.closed === null).length, 127 - 82);
    say(w, sock, { t: "hello", v: 2, dev: p.id, auth: p.a });
    assert.equal(mine.frames[0].t, "welcome");
  });

  test("an IPv6 network counts as one address: its /64", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6", "a");
    const impostor = await phone("a1b2c3d4e5f6", "z");
    declare(w, [p]);
    // waiting sockets: eight from anywhere in the /64 are that network's eight places
    const waiting: Sock[] = [];
    const conns: FakeConn[] = [];
    for (let i = 0; i < 8; i++) {
      conns.push(new FakeConn());
      waiting.push(w.relay.connect(conns[i], `2001:db8:1:2::${i + 1}`));
    }
    waiting.push(w.relay.connect(new FakeConn(), "2001:db8:1:3::1")); // the network next door has its own
    assert.equal(conns[0].closed, null);
    waiting.push(w.relay.connect(new FakeConn(), "2001:db8:1:2:ffff:ffff:ffff:ffff"));
    assert.deepEqual(conns[0].closed, { code: 1013, reason: "sin sitio" });
    waiting.push(w.relay.connect(new FakeConn(), "2001:0db8:0001:0002:0:0:0:99"));
    assert.deepEqual(conns[1].closed, { code: 1013, reason: "sin sitio" });
    assert.equal(conns[2].closed, null);
    for (const sock of waiting) w.relay.disconnect(sock);

    // failures: one try from each of ten addresses is ten tries from one network
    for (let i = 0; i < 10; i++) hello(w, impostor, {}, `2001:db8:aa:bb:${i + 1}::1`);
    assert.equal(hello(w, impostor, {}, "2001:db8:aa:bb:1234::1").conn.frames[0].code, "busy");
    assert.deepEqual(w.relay.authPhone(`${p.id}.${"z".repeat(43)}`, "2001:db8:aa:bb::7"), { limited: 60 });
    assert.equal(hello(w, impostor, {}, "2001:db8:aa:bc::1").conn.frames[0].code, "unauthorized");
    for (let i = 0; i < 10; i++) w.relay.authPc("Bearer no", `2001:db8:cc:dd:${i + 1}::1`);
    assert.deepEqual(w.relay.authPc("Bearer no", "2001:db8:cc:dd:ffff::1"), { limited: 60 });
    assert.equal(w.relay.authPc("Bearer no", "2001:db8:cc:de::1"), "unauthorized");
    // an IPv4 is still itself, however it is written
    for (let i = 0; i < 10; i++) w.relay.authPc("Bearer no", "::ffff:192.0.2.1");
    assert.deepEqual(w.relay.authPc("Bearer no", "192.0.2.1"), { limited: 60 });
    assert.equal(w.relay.authPc("Bearer no", "192.0.2.2"), "unauthorized");
  });

  test("a flood of failing addresses does not unblock one that is blocked", async () => {
    const w = await world();
    for (let i = 0; i < 10; i++) w.relay.authPc("Bearer no", ADDR);
    assert.deepEqual(w.relay.authPc("Bearer no", ADDR), { limited: 60 });
    // more addresses than the relay remembers, one failure each, right after
    for (let i = 0; i < 10_500; i++) w.relay.authPc("Bearer no", `10.${Math.floor(i / 65536)}.${Math.floor(i / 256) % 256}.${i % 256}`);
    assert.deepEqual(w.relay.authPc("Bearer no", ADDR), { limited: 60 }); // it was the oldest entry, and it is still there
    w.clock.advance(61_000);
    assert.equal(w.relay.authPc("Bearer no", ADDR), "unauthorized");
  });

  test("too many tabs of one phone: busy", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6");
    declare(w, [p]);
    const tabs = [];
    for (let i = 0; i < 8; i++) tabs.push(hello(w, p, {}, `10.0.0.${i + 1}`));
    assert.ok(tabs.every((tab) => tab.conn.frames[0].t === "welcome"));
    const ninth = hello(w, p, {}, "10.0.0.99");
    assert.equal(ninth.conn.frames[0].code, "busy");
    w.relay.disconnect(tabs[0].sock);
    assert.equal(hello(w, p, {}, "10.0.0.99").conn.frames[0].t, "welcome");
  });

  test("the credential for the cookie is the same one, checked the same way", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6", "a");
    declare(w, [p]);
    const device = w.relay.authPhone(`${p.id}.${p.a}`, ADDR) as Device;
    assert.equal(device.id, p.id);
    assert.equal(device.pc, PC);
    // with the door off a pass after it changes nothing, whatever it is
    assert.deepEqual(w.relay.authSession(`${p.id}.${p.a}`, ADDR), { device, until: null });
    assert.deepEqual(w.relay.authSession(`${p.id}.${p.a}.${"x".repeat(43)}`, ADDR), { device, until: null });
    const wrong = [`${p.id}.${"z".repeat(43)}`, `${p.id}.${p.a}x`, `000000000000.${p.a}`, p.a, "", null, `${p.id}.${p.hash}`, `${p.id}.${p.a}.corto`, `${p.id}.${p.a}.`];
    for (const [i, credential] of wrong.entries()) {
      assert.equal(w.relay.authPhone(credential, `198.51.100.${i}`), "unauthorized", String(credential));
      assert.equal(w.relay.authSession(credential, `198.51.101.${i}`), "unauthorized", String(credential));
    }
  });
});

describe("core: pairing", () => {
  test("a pairing becomes a device once, and the computer is told on its stream and in its next declaration", async () => {
    const w = await world();
    const known = await phone("a1b2c3d4e5f6", "a");
    const fresh = await phone("0a1b2c3d4e5f", "b");
    declare(w, [known], [fresh]);
    open(w);
    const stream = new FakeStream();
    w.relay.stream(SID, stream);
    stream.take();

    // not yet a device: without `pair` it is nobody
    assert.equal(hello(w, fresh).conn.frames[0].code, "unauthorized");

    const paired = hello(w, fresh, { pair: true, name: "Android · Chrome" });
    assert.equal(paired.conn.frames[0].t, "welcome");
    assert.equal(paired.conn.frames[0].dev, fresh.id);
    assert.deepEqual(paired.conn.frames[0].key, { pc: PC, kid: KID, wrap: fresh.wrap }); // the copy the pairing carried
    assert.deepEqual(stream.take(), [{ t: "paired", id: fresh.id, name: "Android · Chrome", at: w.clock.seconds }]);

    // the computer declares again before it has moved the pairing: the phone stays, and it is told
    const again = declare(w, [known], [fresh]);
    assert.deepEqual(again, { ok: true, paired: [{ id: fresh.id, name: "Android · Chrome", at: w.clock.seconds }] });
    assert.equal(paired.conn.closed, null);

    // then it lists it as a device: nothing more to tell
    assert.deepEqual(declare(w, [known, fresh]), { ok: true, paired: [] });
    assert.equal(paired.conn.closed, null);
    assert.equal(hello(w, fresh).conn.frames[0].t, "welcome");
  });

  test("the same phone saying `pair` again is let in; anybody else with that id is not", async () => {
    const w = await world();
    const fresh = await phone("0a1b2c3d4e5f", "b");
    const thief = await phone("0a1b2c3d4e5f", "t");
    declare(w, [], [fresh]);
    assert.equal(hello(w, thief, { pair: true }).conn.frames[0].code, "unauthorized");
    assert.equal(hello(w, fresh, { pair: true }).conn.frames[0].t, "welcome");
    assert.equal(hello(w, fresh, { pair: true }).conn.frames[0].t, "welcome"); // its welcome got lost: it tries again
    assert.equal(hello(w, thief, { pair: true }).conn.frames[0].code, "unauthorized");
    assert.equal(w.db.all("SELECT id FROM pairings").length, 0);
    assert.equal(w.db.all("SELECT id FROM devices").length, 1);
  });

  test("an expired pairing says so, and stays unused", async () => {
    const w = await world();
    const fresh = await phone("0a1b2c3d4e5f", "b");
    declare(w, [], [{ ...fresh, expires: w.clock.seconds + 60 }]);
    w.clock.advance(61_000);
    const late = hello(w, fresh, { pair: true });
    assert.deepEqual(late.conn.frames.map((f) => [f.t, f.code]), [["error", "expired"]]);
    assert.ok(late.conn.closed);
    assert.equal(w.db.all("SELECT id FROM devices").length, 0);
    // "expired" is only for who holds the right secret
    const thief = await phone("0a1b2c3d4e5f", "t");
    assert.equal(hello(w, thief, { pair: true }, "198.51.100.3").conn.frames[0].code, "unauthorized");
  });

  test("a pairing the computer withdraws is gone, completed or not", async () => {
    const w = await world();
    const one = await phone("0a1b2c3d4e5f", "b");
    const two = await phone("111111111111", "c");
    declare(w, [], [one, two]);
    const paired = hello(w, one, { pair: true });
    assert.equal(paired.conn.frames[0].t, "welcome");
    declare(w, [], []); // the computer no longer offers either
    assert.ok(paired.conn.closed);
    assert.equal(hello(w, one).conn.frames[0].code, "unauthorized");
    assert.equal(hello(w, two, { pair: true }, "198.51.100.4").conn.frames[0].code, "unauthorized");
  });

  test("the name a phone gives itself is cleaned", async () => {
    const w = await world();
    const fresh = await phone("0a1b2c3d4e5f", "b");
    declare(w, [], [fresh]);
    hello(w, fresh, { pair: true, name: "  Android\u0000\n14 " + "x".repeat(200) });
    const row = w.db.get<{ name: string }>("SELECT name FROM devices WHERE id = ?", fresh.id);
    assert.ok(row);
    assert.equal(row.name.startsWith("Android 14 x"), true);
    assert.equal([...row.name].length, 60);
  });
});

describe("core: sessions and presence", () => {
  test("opening needs a sid that belongs to that computer, its kid and a sealed card", async () => {
    const w = await world();
    assert.deepEqual(open(w), { ok: true, devices: 0 });
    const good = { v: 2, pc: PC, sid: SID, kid: KID, card: VECTORS.card };
    for (const body of [
      { ...good, sid: OTHER_SID }, { ...good, sid: `${PC}_5e1d0c77` }, { ...good, sid: `${PC}-../../etc` }, { ...good, sid: PC },
      { ...good, sid: `${PC}-${"a".repeat(60)}` }, { ...good, pc: "nope" }, { v: 2, sid: SID, kid: KID, card: VECTORS.card }, null,
      { ...good, kid: undefined }, { ...good, kid: "XYZ" }, { ...good, card: undefined }, { ...good, card: "" }, { ...good, card: "corta" },
      { ...good, card: '{"name":"PC de escritorio"}' }, { ...good, card: { name: "PC de escritorio", project: "reservas" } },
      { ...good, card: seal("x", 4000) }, { ...good, card: `${VECTORS.card}==` },
    ]) {
      assert.deepEqual(w.relay.open(body), { ok: false, status: 400, error: "bad_request" }, JSON.stringify(body)?.slice(0, 100));
    }
    // the names the computer used to send in the clear are not kept even if a computer sends them
    assert.equal(w.relay.open({ ...good, name: "PC de escritorio", project: "reservas" }).ok, true);
    assert.deepEqual(Object.keys(w.db.get("SELECT * FROM sessions WHERE sid = ?", SID) ?? {}).sort(), ["card", "kid", "pc", "seen", "sid", "since", "snapshot", "snapshot_at"]);
  });

  test("a new session reaches the phones of that computer as a new list; not those of another", async () => {
    const w = await world();
    const mine = await phone("a1b2c3d4e5f6", "a");
    const theirs = await phone("bbbbbbbbbbbb", "b");
    declare(w, [mine]);
    declare(w, [theirs], [], OTHER_PC);
    const a = hello(w, mine);
    const b = hello(w, theirs);
    assert.deepEqual(a.conn.take()[0].sessions, []);
    b.conn.take();
    open(w);
    const got = a.conn.take();
    assert.deepEqual(got.map((f) => f.t), ["sessions"]);
    assert.deepEqual(got[0].sessions.map((s: Frame) => [s.sid, s.online, s.kid, s.card]), [[SID, true, KID, VECTORS.card]]);
    assert.deepEqual(b.conn.take(), []);
  });

  test("the stream starts with who is watching, pings every 20 s, and a newer one closes the older", async () => {
    const w = await world();
    open(w);
    assert.deepEqual(w.relay.stream(`${PC}-nadie000`, new FakeStream()), { ok: false, status: 404, error: "unknown_session" });
    const first = new FakeStream();
    assert.equal(w.relay.stream(SID, first).ok, true);
    assert.deepEqual(first.take(), [{ t: "watchers", devs: [] }]);
    w.clock.advance(19_999);
    assert.deepEqual(first.lines, []);
    w.clock.advance(1);
    assert.deepEqual(first.take(), [{ t: "ping" }]);
    heartbeat(w);
    alive(w, 40_000);
    assert.deepEqual(first.take(), [{ t: "ping" }, { t: "ping" }]);

    const second = new FakeStream();
    w.relay.stream(SID, second);
    assert.equal(first.closed, true);
    assert.equal(second.closed, false);
    w.clock.advance(20_000);
    assert.deepEqual(first.take(), []); // the old one gets nothing more
    assert.deepEqual(second.take(), [{ t: "watchers", devs: [] }, { t: "ping" }]);
  });

  test("a stream that drops makes the session offline after 5 s; coming back in time is not news", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6");
    declare(w, [p]);
    open(w);
    const { conn } = hello(w, p);
    conn.take();
    let link = w.relay.stream(SID, new FakeStream());
    assert.ok(link.ok);

    link.gone();
    w.clock.advance(4_000);
    link = w.relay.stream(SID, new FakeStream()); // reconnected within the 5 s
    assert.ok(link.ok);
    alive(w, 30_000);
    assert.deepEqual(conn.take(), []);
    const lastWord = w.clock.seconds;

    w.clock.advance(3_000);
    link.gone();
    w.clock.advance(4_999);
    assert.deepEqual(conn.take(), []);
    w.clock.advance(1);
    // `seen` is the last thing the computer said, not the moment its connection was noticed gone
    assert.deepEqual(conn.take(), [{ t: "presence", sid: SID, online: false, since: w.clock.seconds, seen: lastWord }]);

    w.clock.advance(60_000);
    const back = w.relay.stream(SID, new FakeStream());
    assert.ok(back.ok);
    assert.deepEqual(conn.take(), [{ t: "presence", sid: SID, online: true, since: w.clock.seconds, seen: w.clock.seconds }]);
  });

  test("a computer that goes silent for 60 s is offline, even with its stream still open", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6");
    declare(w, [p]);
    open(w);
    const stream = new FakeStream();
    const link = w.relay.stream(SID, stream);
    assert.ok(link.ok);
    const { conn, sock } = hello(w, p);
    say(w, sock, { t: "attach", sid: SID });
    conn.take();
    stream.take();

    // alive: a heartbeat every 20 s, for five minutes. Nothing happens.
    alive(w, 300_000);
    assert.deepEqual(conn.take(), []);
    assert.equal(stream.closed, false);
    assert.equal(stream.take().every((line) => line.t === "ping"), true);
    const lastWord = w.clock.seconds;

    // then the computer loses power. The connection looks open and the relay's pings "arrive":
    // what the relay writes is not a sign of life.
    w.clock.advance(59_999);
    assert.deepEqual(stream.take().map((line) => line.t), ["ping", "ping"]);
    assert.deepEqual(conn.take(), []);
    assert.equal(stream.closed, false);
    w.clock.advance(1);
    assert.deepEqual(conn.take(), [{ t: "presence", sid: SID, online: false, since: w.clock.seconds, seen: lastWord }]);
    assert.equal(stream.closed, true); // and the stale stream is ended
    assert.ok(w.log.some((line) => line.includes("callado")));

    say(w, sock, order(7));
    assert.deepEqual(conn.take(), [{ t: "result", sid: SID, n: 7, ok: false, error: "El ordenador no está conectado." }]);
    assert.deepEqual(stream.take(), []);
    w.clock.advance(120_000);
    assert.deepEqual(stream.take(), []); // no more pings into it
    assert.deepEqual(conn.take(), []);

    // the transport noticing, late, that the old connection is gone changes nothing
    link.gone();
    w.clock.advance(10_000);
    assert.deepEqual(conn.take(), []);

    // a heartbeat alone does not bring it back: orders need a stream to travel on
    heartbeat(w);
    assert.deepEqual(conn.take(), []);
    const again = new FakeStream();
    w.relay.stream(SID, again);
    assert.deepEqual(conn.take().map((f) => [f.t, f.online]), [["presence", true]]);
  });

  test("any authenticated word from the computer is a sign of life, a refused batch too", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6");
    declare(w, [p]);
    open(w);
    const stream = new FakeStream();
    w.relay.stream(SID, stream);
    const { conn } = hello(w, p);
    conn.take();
    w.clock.advance(50_000);
    assert.equal(send(w, "no").ok, false); // malformed, but it is the computer talking
    w.clock.advance(50_000);
    assert.equal(w.relay.touch(SID), true); // it asked about a file
    w.clock.advance(50_000);
    open(w); // it opened the session again
    w.clock.advance(59_999);
    assert.equal(stream.closed, false);
    assert.deepEqual(conn.take(), []);
    w.clock.advance(1);
    assert.equal(stream.closed, true);
    assert.deepEqual(conn.take().map((f) => [f.t, f.online]), [["presence", false]]);
  });

  test("the `gone` of a stream that was replaced changes nothing", async () => {
    const w = await world();
    open(w);
    const old = w.relay.stream(SID, new FakeStream());
    const current = new FakeStream();
    w.relay.stream(SID, current);
    assert.ok(old.ok);
    old.gone();
    w.clock.advance(20_000);
    assert.equal(current.closed, false);
    assert.deepEqual(current.take().map((l) => l.t), ["watchers", "ping"]);
  });

  test("opened but never streamed: offline after 5 s", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6");
    declare(w, [p]);
    const { conn } = hello(w, p);
    conn.take();
    open(w);
    assert.deepEqual(conn.take().map((f) => f.t), ["sessions"]);
    w.clock.advance(5_000);
    assert.deepEqual(conn.take().map((f) => [f.t, f.online]), [["presence", false]]);
  });

  test("close is offline at once, and the stream is let go", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6");
    declare(w, [p]);
    open(w);
    const stream = new FakeStream();
    w.relay.stream(SID, stream);
    const { conn } = hello(w, p);
    conn.take();
    assert.deepEqual(w.relay.close(SID), { ok: true });
    assert.equal(stream.closed, true);
    assert.deepEqual(conn.take().map((f) => [f.t, f.online]), [["presence", false]]);
    w.clock.advance(60_000);
    assert.deepEqual(stream.take().filter((l) => l.t === "ping"), []);
    assert.deepEqual(conn.take(), []);
    assert.deepEqual(w.relay.close(`${PC}-nadie000`), { ok: false, status: 404, error: "unknown_session" });
    assert.deepEqual(open(w), { ok: true, devices: 0 }); // and it can come back
    assert.deepEqual(conn.take().map((f) => [f.t, f.online]), [["presence", true]]);
  });

  test("a session whose card changed is a new list", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6");
    declare(w, [p]);
    open(w);
    const { conn } = hello(w, p);
    conn.take();
    open(w, SID, PC, seal("otro proyecto"));
    const got = conn.take();
    assert.deepEqual(got.map((f) => f.t), ["sessions"]);
    assert.equal(got[0].sessions[0].card, seal("otro proyecto"));
    open(w, SID, PC, seal("otro proyecto")); // the same card again: nothing to tell
    assert.deepEqual(conn.take(), []);
  });

  test("after a restart the sessions are there, offline since they were last heard of", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6");
    declare(w, [p]);
    open(w);
    w.relay.stream(SID, new FakeStream());
    const seen = w.clock.seconds;
    send(w, [{ to: "*", m: { t: "x", as: "snapshot", k: VECTORS.k, c: VECTORS.snapshot } }]);
    w.relay.shutdown();

    const again = await world(w.db);
    again.clock.advance(3_600_000);
    const { conn, sock } = hello(again, p);
    assert.deepEqual(conn.take()[0].sessions, [{ sid: SID, pc: PC, kid: KID, card: VECTORS.card, online: false, since: seen, seen }]);
    say(again, sock, { t: "attach", sid: SID });
    assert.deepEqual(conn.take(), [{ t: "x", as: "snapshot", k: VECTORS.k, c: VECTORS.snapshot, sid: SID, cached: true }]);
  });
});

describe("core: watching a session", () => {
  test("attach: the kept picture marked as cached, and the computer asked for a new one", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6");
    declare(w, [p]);
    open(w);
    const stream = new FakeStream();
    w.relay.stream(SID, stream);
    send(w, [{ to: "*", m: { t: "x", as: "snapshot", k: VECTORS.k, c: VECTORS.snapshot } }]);
    stream.take();
    const { conn, sock } = hello(w, p);
    conn.take();

    say(w, sock, { t: "attach", sid: SID });
    assert.deepEqual(conn.take(), [{ t: "x", as: "snapshot", k: VECTORS.k, c: VECTORS.snapshot, sid: SID, cached: true }]);
    assert.deepEqual(stream.take(), [{ t: "watchers", devs: [p.id] }, { t: "want", what: "snapshot", dev: p.id }]);
    assert.deepEqual(open(w), { ok: true, devices: 1 });

    // attaching again asks again, without announcing the same audience twice
    say(w, sock, { t: "attach", sid: SID });
    assert.deepEqual(stream.take(), [{ t: "want", what: "snapshot", dev: p.id }]);
  });

  test("with no picture and no computer, attach is silent", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6");
    declare(w, [p]);
    open(w);
    const { conn, sock } = hello(w, p);
    conn.take();
    say(w, sock, { t: "attach", sid: SID });
    assert.deepEqual(conn.take(), []);
  });

  test("one session at a time, and the computer knows when its audience changes", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6", "a");
    const q = await phone("bbbbbbbbbbbb", "b");
    declare(w, [p, q]);
    const second = `${PC}-otra0000`;
    open(w);
    open(w, second);
    const one = new FakeStream();
    const two = new FakeStream();
    w.relay.stream(SID, one);
    w.relay.stream(second, two);
    one.take();
    two.take();

    const a = hello(w, p);
    const a2 = hello(w, p); // a second tab of the same phone
    const b = hello(w, q);
    say(w, a.sock, { t: "attach", sid: SID });
    say(w, a2.sock, { t: "attach", sid: SID });
    say(w, b.sock, { t: "attach", sid: SID });
    assert.deepEqual(one.take().filter((l) => l.t === "watchers"), [{ t: "watchers", devs: [p.id] }, { t: "watchers", devs: [p.id, q.id] }]);

    say(w, a.sock, { t: "attach", sid: second }); // the other tab is still watching the first
    assert.deepEqual(one.take(), []);
    assert.deepEqual(two.take(), [{ t: "watchers", devs: [p.id] }, { t: "want", what: "snapshot", dev: p.id }]);

    w.relay.disconnect(a2.sock);
    assert.deepEqual(one.take(), [{ t: "watchers", devs: [q.id] }]);
    w.relay.disconnect(b.sock);
    assert.deepEqual(one.take(), [{ t: "watchers", devs: [] }]);
    w.relay.disconnect(b.sock); // twice is once
    assert.deepEqual(one.take(), []);
  });

  test("a phone cannot watch another computer's session, nor learn that it exists", async () => {
    const w = await world();
    const mine = await phone("a1b2c3d4e5f6", "a");
    declare(w, [mine]);
    open(w);
    open(w, OTHER_SID, OTHER_PC, seal("secreto"));
    const theirs = new FakeStream();
    w.relay.stream(OTHER_SID, theirs);
    send(w, [{ to: "*", m: envelope("de otro", { as: "snapshot" }) }], OTHER_SID);
    theirs.take();
    const { conn, sock } = hello(w, mine);
    assert.deepEqual(conn.take()[0].sessions.map((s: Frame) => s.sid), [SID]);

    for (const sid of [OTHER_SID, `${PC}-noexiste`, "x", 7, null, `${OTHER_PC}-../..`]) {
      say(w, sock, { t: "attach", sid });
      const got = conn.take();
      assert.deepEqual(got.map((f) => f.t), ["sessions"], String(sid)); // the same answer whether it exists or not
      assert.deepEqual(got[0].sessions.map((s: Frame) => s.sid), [SID]);
    }
    assert.equal(conn.closed, null);
    assert.deepEqual(theirs.take(), []);
    send(w, [{ to: "*", m: envelope("ev") }, { to: mine.id, m: envelope("ev") }, { to: mine.id, m: envelope("aviso", { as: "notice", id: noticeId(9) }) }], OTHER_SID);
    assert.deepEqual(conn.take(), []);
    assert.deepEqual(w.relay.takeNotices(mine.id), []); // a notice addressed to a phone that is not that computer's is not kept
    say(w, sock, order(5, OTHER_SID));
    assert.equal(conn.take()[0].ok, false);
    assert.deepEqual(theirs.take(), []);
    assert.equal(w.relay.canSee(w.relay.authPhone(`${mine.id}.${mine.a}`, ADDR) as Device, OTHER_SID), false);
    assert.equal(w.relay.canSee(w.relay.authPhone(`${mine.id}.${mine.a}`, ADDR) as Device, SID), true);
  });
});

describe("core: envelopes from the computer", () => {
  test("to everyone watching or to one device, with the sid added and nothing else touched", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6", "a");
    const q = await phone("bbbbbbbbbbbb", "b");
    const idle = await phone("cccccccccccc", "c");
    declare(w, [p, q, idle]);
    open(w);
    const a = hello(w, p);
    const b = hello(w, q);
    const c = hello(w, idle); // connected, but not watching
    say(w, a.sock, { t: "attach", sid: SID });
    say(w, b.sock, { t: "attach", sid: SID });
    for (const x of [a, b, c]) x.conn.take();

    const sent = send(w, [{ to: "*", m: { t: "x", k: VECTORS.k, c: VECTORS.snapshot } }, { to: p.id, m: envelope("resultado") }]);
    assert.deepEqual(sent, { ok: true, watchers: 2 });
    assert.deepEqual(a.conn.take(), [{ t: "x", k: VECTORS.k, c: VECTORS.snapshot, sid: SID }, { t: "x", k: VECTORS.k, c: seal("resultado"), sid: SID }]);
    assert.deepEqual(b.conn.take(), [{ t: "x", k: VECTORS.k, c: VECTORS.snapshot, sid: SID }]);
    assert.deepEqual(c.conn.take(), []);
  });

  test("the last snapshot is the picture, whoever it was for", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6");
    declare(w, [p]);
    open(w);
    send(w, [{ to: "*", m: envelope("foto 1", { as: "snapshot" }) }, { to: "*", m: envelope("estado") }, { to: p.id, m: envelope("foto 2", { as: "snapshot" }) }]);
    const { conn, sock } = hello(w, p);
    conn.take();
    say(w, sock, { t: "attach", sid: SID });
    assert.deepEqual(conn.take(), [{ t: "x", as: "snapshot", k: VECTORS.k, c: seal("foto 2"), sid: SID, cached: true }]);
    // on disk there is the envelope and nothing else
    const row = w.db.get<{ snapshot: string }>("SELECT snapshot FROM sessions WHERE sid = ?", SID);
    assert.deepEqual(JSON.parse(row?.snapshot ?? "null"), { t: "x", as: "snapshot", k: VECTORS.k, c: seal("foto 2"), sid: SID, cached: true });
  });

  test("anything that is not an envelope refuses the batch: 400 sealed_only, and none of it is delivered", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6");
    declare(w, [p]);
    open(w);
    const { conn, sock } = hello(w, p);
    say(w, sock, { t: "attach", sid: SID });
    conn.take();
    const good = { to: "*", m: envelope("bueno") };
    const c = seal("x");
    const clear: unknown[] = [
      // what version 1 sent: messages anybody could read
      { t: "snapshot", v: 1, project: { name: "reservas" } }, { t: "ev", ev: { kind: "text", summary: "hola" } },
      { t: "notice", id: "n1", event: "awaiting", title: "T-012 te espera", text: "", ticket: "T-012" }, { t: "state", notice: "x" },
      // an envelope with something in the clear next to it
      { t: "x", k: VECTORS.k, c, title: "T-012 te espera" }, { t: "x", k: VECTORS.k, c, sid: SID }, { t: "x", k: VECTORS.k, c, cached: true },
      { t: "x", k: VECTORS.k, c, as: "notice", id: noticeId(1), ticket: "T-012" },
      // shapes
      "texto", null, [], { k: VECTORS.k, c }, { t: "X", k: VECTORS.k, c }, { t: "x", c }, { t: "x", k: VECTORS.k },
      { t: "x", k: "5e1d0c77", c }, { t: "x", k: "5e1d0c77.0f1e2d3c4b5a697", c }, { t: "x", k: "5E1D0C77.0F1E2D3C4B5A6978", c }, { t: "x", k: 7, c },
      { t: "x", k: VECTORS.k, c: "" }, { t: "x", k: VECTORS.k, c: "corto" }, { t: "x", k: VECTORS.k, c: `${c}=` }, { t: "x", k: VECTORS.k, c: `${c.slice(0, -1)}+` },
      { t: "x", k: VECTORS.k, c: `${c.slice(0, -1)}/` }, { t: "x", k: VECTORS.k, c: { cifrado: true } }, { t: "x", k: VECTORS.k, c: seal("x", 3).slice(0, 41) },
      { t: "x", k: VECTORS.k, c, as: "state" }, { t: "x", k: VECTORS.k, c, as: null }, { t: "x", k: VECTORS.k, c, as: "" },
      // a notice needs its opaque id; nothing else has one
      { t: "x", k: VECTORS.k, c, as: "notice" }, { t: "x", k: VECTORS.k, c, as: "notice", id: "awaiting-T-012-1764300000" },
      { t: "x", k: VECTORS.k, c, as: "notice", id: noticeId(1).toUpperCase().replace(/0/g, "A") }, { t: "x", k: VECTORS.k, c, as: "notice", id: noticeId(1).slice(1) },
      { t: "x", k: VECTORS.k, c, as: "notice", id: 7 }, { t: "x", k: VECTORS.k, c, id: noticeId(1) }, { t: "x", k: VECTORS.k, c, as: "snapshot", id: noticeId(1) },
      // what the relay keeps has a ceiling
      { t: "x", k: VECTORS.k, c: seal("grande", 30_000), as: "notice", id: noticeId(2) }, { t: "x", k: VECTORS.k, c: seal("enorme", 1_100_000), as: "snapshot" },
    ];
    for (const m of clear) {
      assert.deepEqual(send(w, [good, { to: "*", m }]), { ok: false, status: 400, error: "sealed_only" }, JSON.stringify(m)?.slice(0, 90));
    }
    assert.deepEqual(conn.take(), []);
    assert.deepEqual(w.relay.takeNotices(p.id), []);
    assert.equal(w.db.get<{ snapshot: string | null }>("SELECT snapshot FROM sessions WHERE sid = ?", SID)?.snapshot, null);

    // the batch itself, when it is not one
    for (const msgs of [[good, { to: "todos", m: envelope("x") }], [good, { m: envelope("x") }], [good, null], [good, "x"], "no", undefined, { to: "*", m: envelope("x") }]) {
      assert.deepEqual(send(w, msgs), { ok: false, status: 400, error: "bad_request" }, JSON.stringify(msgs)?.slice(0, 90));
    }
    assert.deepEqual(conn.take(), []);
    assert.deepEqual(w.relay.send(`${PC}-nadie000`, { v: 2, msgs: [] }), { ok: false, status: 404, error: "unknown_session" });
    assert.deepEqual(send(w, []), { ok: true, watchers: 1 });

    // the real thing, and the sizes the computer does send, pass
    const real = [
      { to: "*", m: { t: "x", k: VECTORS.k, c: VECTORS.snapshot, as: "snapshot" } }, { to: p.id, m: { t: "x", k: VECTORS.k, c: VECTORS.notice, as: "notice", id: VECTORS.noticeId } },
      { to: "*", m: { t: "x", k: VECTORS.k, c: seal("una foto de 700 KB", 700 * 1024), as: "snapshot" } }, { to: "*", m: { t: "x", k: VECTORS.k, c: seal("un mensaje grande", 2_000_000) } },
    ];
    assert.deepEqual(send(w, real), { ok: true, watchers: 1 });
    assert.equal(conn.take().length, 4);
  });
});

describe("core: orders", () => {
  test("an order goes to the computer as it came, with the device that sent it", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6");
    declare(w, [p]);
    open(w);
    const stream = new FakeStream();
    w.relay.stream(SID, stream);
    const { conn, sock } = hello(w, p);
    say(w, sock, { t: "attach", sid: SID });
    conn.take();
    stream.take();

    say(w, sock, order(VECTORS.orderN, SID, { dev: "ffffffffffff" }));
    // `dev` is who the relay knows, not what the frame claims; `body` is sealed and travels untouched
    assert.deepEqual(stream.take(), [{ t: "order", dev: p.id, n: VECTORS.orderN, body: VECTORS.orderBody, sig: VECTORS.orderSig }]);
    assert.deepEqual(conn.take(), []);
  });

  test("without the computer, the answer the protocol gives", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6");
    declare(w, [p]);
    open(w);
    const { conn, sock } = hello(w, p);
    say(w, sock, { t: "attach", sid: SID });
    conn.take();
    say(w, sock, order(42));
    assert.deepEqual(conn.take(), [{ t: "result", sid: SID, n: 42, ok: false, error: "El ordenador no está conectado." }]);
  });

  test("an order for a session the socket is not watching, or a broken one, never reaches the computer", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6");
    declare(w, [p]);
    const second = `${PC}-otra0000`;
    open(w);
    open(w, second);
    const one = new FakeStream();
    const two = new FakeStream();
    w.relay.stream(SID, one);
    w.relay.stream(second, two);
    const { conn, sock } = hello(w, p);
    say(w, sock, order(1)); // not attached yet
    say(w, sock, { t: "attach", sid: SID });
    conn.take();
    one.take();
    two.take();

    say(w, sock, order(2, second));
    say(w, sock, order(3, SID, { body: { op: "say" } }));
    say(w, sock, order(4, SID, { sig: "corta" }));
    say(w, sock, order(5, SID, { sig: undefined }));
    say(w, sock, order(6, SID, { body: '{"op":"say","text":"hola"}' })); // in the clear, as version 1 sent it
    say(w, sock, order(7, SID, { body: "" }));
    const answers = conn.take();
    assert.deepEqual(answers.map((f) => [f.t, f.n, f.ok]), [2, 3, 4, 5, 6, 7].map((n) => ["result", n, false]));
    assert.ok(answers.every((f) => typeof f.error === "string" && f.error.length > 0));
    // without a usable `n` there is nothing to answer to
    for (const n of ["7", 1.5, -1, 0, 2 ** 60, null]) say(w, sock, { ...order(1), n });
    assert.deepEqual(conn.take(), []);
    assert.deepEqual(one.take(), []);
    assert.deepEqual(two.take(), []);
  });

  test("ping is answered; what the relay does not know is ignored", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6");
    declare(w, [p]);
    const { conn, sock } = hello(w, p);
    conn.take();
    say(w, sock, { t: "ping" });
    say(w, sock, { t: "algo-nuevo", x: 1 });
    say(w, sock, { t: "hello", v: 2, dev: p.id, auth: p.a });
    say(w, sock, { t: "door", assert: { kind: "app", id: "0".repeat(16), sig: "AAAA" } }); // it is already in
    assert.deepEqual(conn.take(), [{ t: "ping" }]);
    assert.equal(conn.closed, null);
  });

  test("a socket that floods is closed", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6");
    declare(w, [p]);
    const calm = hello(w, p);
    for (let i = 0; i < 90; i++) say(w, calm.sock, { t: "ping" });
    w.clock.advance(10_000);
    for (let i = 0; i < 90; i++) say(w, calm.sock, { t: "ping" });
    assert.equal(calm.conn.closed, null);

    const loud = hello(w, p);
    for (let i = 0; i < 100; i++) say(w, loud.sock, { t: "ping" });
    assert.deepEqual(loud.conn.closed, { code: 1008, reason: "demasiadas tramas" });

    const heavy = hello(w, p);
    for (let i = 0; i < 10; i++) say(w, heavy.sock, { t: "ping", pad: "x".repeat(250_000) });
    assert.equal(heavy.conn.closed?.code, 1008);

    const huge = hello(w, p);
    say(w, huge.sock, { t: "ping", pad: "x".repeat(300_000) });
    assert.equal(huge.conn.closed?.code, 1009);
  });

  test("after it is closed, a socket is not listened to", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6");
    declare(w, [p]);
    open(w);
    const stream = new FakeStream();
    w.relay.stream(SID, stream);
    const { conn, sock } = hello(w, p);
    say(w, sock, { t: "attach", sid: SID });
    w.relay.disconnect(sock);
    conn.take();
    stream.take();
    say(w, sock, order(9));
    say(w, sock, { t: "ping" });
    assert.deepEqual(conn.take(), []);
    assert.deepEqual(stream.take(), []);
  });
});

describe("core: sealed notices", () => {
  const notice = (n: number, label = "aviso") => ({ to: "*", m: envelope(label, { as: "notice", id: noticeId(n) }) });

  test("a notice waits for every device of that computer, watching or not, and asks for one push each", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6", "a");
    const q = await phone("bbbbbbbbbbbb", "b");
    const other = await phone("cccccccccccc", "c");
    declare(w, [p, q]);
    declare(w, [other], [], OTHER_PC);
    open(w);
    const pushes: string[][] = [];
    w.relay.onNotice = (devs) => pushes.push(devs.sort());
    const a = hello(w, p);
    say(w, a.sock, { t: "attach", sid: SID });
    a.conn.take();

    send(w, [notice(1, "te espera"), notice(2, "falló")]);
    assert.deepEqual(pushes, [[p.id, q.id]]); // one push per device for the whole batch
    // and live, to who is watching: the envelope as it came
    assert.deepEqual(a.conn.take(), [
      { t: "x", as: "notice", id: noticeId(1), k: VECTORS.k, c: seal("te espera"), sid: SID },
      { t: "x", as: "notice", id: noticeId(2), k: VECTORS.k, c: seal("falló"), sid: SID },
    ]);

    // what waits is the envelope: an id that says nothing, and something only the phone can open
    const waiting = w.relay.takeNotices(q.id);
    assert.deepEqual(waiting, [
      { id: noticeId(1), sid: SID, at: w.clock.seconds, k: VECTORS.k, c: seal("te espera") },
      { id: noticeId(2), sid: SID, at: w.clock.seconds, k: VECTORS.k, c: seal("falló") },
    ]);
    assert.deepEqual(w.relay.takeNotices(q.id), []); // handed over once
    assert.equal(w.relay.takeNotices(p.id).length, 2);
    assert.deepEqual(w.relay.takeNotices(other.id), []);
    assert.deepEqual(Object.keys(w.db.get("SELECT * FROM notices LIMIT 1") ?? {}).sort(), ["at", "c", "delivered", "dev", "id", "k", "sid"]);
  });

  test("a notice for one device waits for that one only", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6", "a");
    const q = await phone("bbbbbbbbbbbb", "b");
    declare(w, [p, q]);
    open(w);
    const pushes: string[][] = [];
    w.relay.onNotice = (devs) => pushes.push(devs);
    send(w, [{ to: q.id, m: { t: "x", as: "notice", id: VECTORS.noticeId, k: VECTORS.k, c: VECTORS.notice } }]);
    assert.deepEqual(pushes, [[q.id]]);
    assert.deepEqual(w.relay.takeNotices(p.id), []);
    assert.deepEqual(w.relay.takeNotices(q.id), [{ id: VECTORS.noticeId, sid: SID, at: w.clock.seconds, k: VECTORS.k, c: VECTORS.notice }]);
    send(w, [{ to: "000000000000", m: envelope("a nadie", { as: "notice", id: noticeId(3) }) }]); // no such device: not kept, no push
    assert.equal(pushes.length, 1);
    assert.equal(w.db.all("SELECT id FROM notices WHERE id = ?", noticeId(3)).length, 0);
  });

  test("the same notice sent again is not a new one", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6");
    declare(w, [p]);
    open(w);
    const pushes: string[][] = [];
    w.relay.onNotice = (devs) => pushes.push(devs);
    send(w, [notice(1)]);
    send(w, [notice(1, "el mismo, cerrado otra vez")]); // sealed again, its text differs; its id does not
    assert.equal(pushes.length, 1);
    const got = w.relay.takeNotices(p.id);
    assert.deepEqual(got.map((n) => n.c), [seal("aviso")]);
    send(w, [notice(1)]); // even after it was delivered
    assert.equal(pushes.length, 1);
    assert.equal(w.relay.takeNotices(p.id).length, 0);
  });

  test("old notices are swept, and a device keeps a bounded number of them", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6");
    declare(w, [p]);
    open(w);
    send(w, [notice(1, "viejo")]);
    w.clock.advance(31 * 24 * 3600 * 1000);
    send(w, [notice(2, "nuevo")]);
    w.relay.sweep();
    assert.deepEqual(w.relay.takeNotices(p.id).map((n) => n.id), [noticeId(2)]);

    const many = [];
    for (let i = 100; i < 400; i++) many.push(notice(i));
    send(w, many);
    assert.equal(w.db.all("SELECT id FROM notices WHERE dev = ?", p.id).length, 200);
    const kept = w.relay.takeNotices(p.id);
    assert.equal(kept[kept.length - 1].id, noticeId(399)); // the newest are the ones that stay
  });

  test("waiting for a notice: answered when one comes, or with nothing when the time is up", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6", "a");
    const q = await phone("bbbbbbbbbbbb", "b");
    declare(w, [p, q]);
    open(w);

    // something already waits: no waiting at all
    send(w, [notice(1)]);
    const ready = w.relay.waitNotices(p.id, 50);
    assert.notEqual(ready, "busy");
    assert.deepEqual((await (ready as { result: Promise<unknown[]> }).result).length, 1);
    w.relay.takeNotices(q.id);

    // nothing waits: the answer comes with the notice
    let got: Frame[] | null = null;
    const poll = w.relay.waitNotices(p.id, 50);
    assert.notEqual(poll, "busy");
    void (poll as { result: Promise<Frame[]> }).result.then((list) => {
      got = list;
    });
    w.clock.advance(30_000);
    await Promise.resolve();
    assert.equal(got, null);
    send(w, [{ to: q.id, m: envelope("para el otro", { as: "notice", id: noticeId(2) }) }]); // somebody else's: keeps waiting
    await Promise.resolve();
    assert.equal(got, null);
    send(w, [notice(3, "llegó")]);
    await Promise.resolve();
    assert.deepEqual(got, [{ id: noticeId(3), sid: SID, at: w.clock.seconds, k: VECTORS.k, c: seal("llegó") }]);
    assert.deepEqual(w.relay.takeNotices(p.id), []); // handed over: delivered

    // nothing comes: an empty answer when the time asked for is up, never later than 50 s
    for (const [asked, held] of [[20, 20_000], [50, 50_000], [600, 50_000]]) {
      let late: Frame[] | null = null;
      const idle = w.relay.waitNotices(p.id, asked) as { result: Promise<Frame[]> };
      void idle.result.then((list) => {
        late = list;
      });
      w.clock.advance(held - 1);
      await Promise.resolve();
      assert.equal(late, null, String(asked));
      w.clock.advance(1);
      await Promise.resolve();
      assert.deepEqual(late, [], String(asked));
    }
    assert.deepEqual(await (w.relay.waitNotices(p.id, 0) as { result: Promise<Frame[]> }).result, []); // no wait asked for
  });

  test("a phone that went away is handed nothing: its notices keep waiting", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6");
    declare(w, [p]);
    open(w);
    const poll = w.relay.waitNotices(p.id, 50) as { result: Promise<Frame[]>; cancel(): void };
    poll.cancel();
    assert.deepEqual(await poll.result, []);
    send(w, [notice(1)]);
    assert.equal(w.relay.takeNotices(p.id).length, 1);
    poll.cancel(); // twice is once
  });

  test("a device holds two waits at most; one that is removed has its waits answered", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6", "a");
    const q = await phone("bbbbbbbbbbbb", "b");
    declare(w, [p, q]);
    open(w);
    const first = w.relay.waitNotices(p.id, 50) as { result: Promise<Frame[]> };
    const second = w.relay.waitNotices(p.id, 50) as { result: Promise<Frame[]> };
    assert.equal(w.relay.waitNotices(p.id, 50), "busy");
    assert.notEqual(w.relay.waitNotices(q.id, 50), "busy"); // another device has its own
    send(w, [{ to: p.id, m: envelope("uno", { as: "notice", id: noticeId(1) }) }]);
    // both are answered; the notice is handed over once
    assert.deepEqual([(await first.result).length, (await second.result).length], [1, 0]);
    assert.notEqual(w.relay.waitNotices(p.id, 50), "busy");

    // q's wait is still open. The computer removes q: it is answered, with nothing, at once
    const held = w.relay.waitNotices(q.id, 50) as { result: Promise<Frame[]> };
    declare(w, [p]);
    assert.deepEqual(await held.result, []);
    // and stopping the relay lets go of whatever is still held
    const last = w.relay.waitNotices(p.id, 50) as { result: Promise<Frame[]> };
    w.relay.shutdown();
    assert.deepEqual(await last.result, []);
  });
});

describe("core: push subscriptions", () => {
  test("one row per endpoint, a handful per device, gone when the service says so", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6", "a");
    const q = await phone("bbbbbbbbbbbb", "b");
    declare(w, [p, q]);
    for (let i = 0; i < 10; i++) {
      w.relay.subscribe(p.id, `https://push.ejemplo.net/${i}`, "p256", "auth");
      w.clock.advance(1000);
    }
    assert.deepEqual(w.relay.endpoints([p.id]).sort(), [2, 3, 4, 5, 6, 7, 8, 9].map((i) => `https://push.ejemplo.net/${i}`));
    w.relay.subscribe(q.id, "https://push.ejemplo.net/9", "", ""); // the same browser, paired again as another device
    assert.equal(w.relay.endpoints([p.id]).length, 7);
    assert.deepEqual(w.relay.endpoints([q.id]), ["https://push.ejemplo.net/9"]);
    w.relay.unsubscribe(p.id, "https://push.ejemplo.net/9"); // not its own: nothing happens
    assert.equal(w.relay.endpoints([q.id]).length, 1);
    w.relay.unsubscribe(p.id, "https://push.ejemplo.net/8");
    w.relay.forgetEndpoint("https://push.ejemplo.net/7");
    assert.equal(w.relay.endpoints([p.id, q.id]).length, 6);
  });
});
