import assert from "node:assert/strict";
import { CLOSE_EXPIRED, Relay, sha256hex } from "../src/core.ts";
import type { Conn, Device, Sock } from "../src/core.ts";
import { acceptableSpki, derToRaw, ES256, fromBase64url, inspectSpki, RS256, toBase64url } from "../src/door.ts";
import { openDb } from "../src/store.ts";
import type { Db } from "../src/store.ts";
import { AppKey, b64u, DoorKeyPair, ORIGIN, rawToDer, RP, unb64u, WebAuthnKey } from "./authenticator.ts";
import type { Twist } from "./authenticator.ts";
import { describe, FakeClock, phone, test, VECTORS } from "./harness.ts";
import type { Phone } from "./harness.ts";

const TOKEN = "el-token-del-ordenador-0123456789";
const PC = "9f2c41aa07b3";
const SID = `${PC}-5e1d0c77`;
const KID = VECTORS.kid;
const ADDR = "203.0.113.7";

type Frame = Record<string, any>;
type AnyKey = WebAuthnKey | AppKey;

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

interface World {
  db: Db;
  clock: FakeClock;
  relay: Relay;
  log: string[];
  /** What the computer has declared, so that a test can add to it. */
  devices: Phone[];
  pairings: Phone[];
}

async function world(options: { hours?: number; random?: (bytes: number) => Uint8Array; db?: Db } = {}): Promise<World> {
  const clock = new FakeClock();
  const log: string[] = [];
  const db = options.db ?? (await openDb(":memory:"));
  const relay = new Relay({
    db, token: TOKEN, clock, voice: false, pushKey: "CLAVE-VAPID", door: { rp: RP, origin: ORIGIN, hours: options.hours ?? 12 },
    random: options.random, log: (line) => log.push(line),
  });
  return { db, clock, relay, log, devices: [], pairings: [] };
}

function declare(w: World): void {
  const done = w.relay.declareDevices({
    v: 2, pc: PC, kid: KID,
    devices: w.devices.map((d) => ({ id: d.id, auth: d.hash, name: "Teléfono de prueba", wrap: d.wrap })),
    pairings: w.pairings.map((p) => ({ id: p.id, auth: p.hash, expires: w.clock.seconds + 600, wrap: p.wrap })),
  });
  assert.equal(done.ok, true);
}

/** Connect and say hello: what comes back is the door, a welcome or an error. */
function knock(w: World, who: { id: string; a: string }, extra: Frame = {}, addr = ADDR): { conn: FakeConn; sock: Sock; first: Frame } {
  const conn = new FakeConn();
  const sock = w.relay.connect(conn, addr);
  void w.relay.receive(sock, JSON.stringify({ t: "hello", v: 2, dev: who.id, auth: who.a, ...extra }));
  assert.equal(conn.frames.length, 1);
  return { conn, sock, first: conn.take()[0] };
}

/** Answer the door, and wait for the relay to have checked the answer. */
async function answer(w: World, sock: Sock, reply: Record<string, unknown>): Promise<void> {
  await w.relay.receive(sock, JSON.stringify({ t: "door", ...reply }));
}

let serial = 0;
/** A phone nobody has seen: scans the code, pairs, and stands at the door for the first time. */
async function newcomer(w: World, addr = ADDR): Promise<{ p: Phone; conn: FakeConn; sock: Sock; door: Frame }> {
  serial += 1;
  const p = await phone(serial.toString(16).padStart(12, "0"), String.fromCharCode(97 + (serial % 26)));
  w.pairings.push(p);
  declare(w);
  const { conn, sock, first } = knock(w, p, { pair: true, name: "Android · Chrome" }, addr);
  assert.equal(first.t, "door");
  // the computer hears of the pairing and lists the phone as a device
  w.pairings = w.pairings.filter((other) => other !== p);
  w.devices.push(p);
  declare(w);
  return { p, conn, sock, door: first };
}

/** A phone with its door key registered, and the pass that earned it. */
async function registered(w: World, key: AnyKey, addr = ADDR): Promise<{ p: Phone; pass: string }> {
  const fresh = await newcomer(w, addr);
  await answer(w, fresh.sock, await key.register(fresh.door.challenge));
  const welcome = fresh.conn.take();
  assert.deepEqual(welcome.map((f) => f.t), ["welcome"]);
  w.relay.disconnect(fresh.sock); // the tab is closed: the phone keeps its pass
  return { p: fresh.p, pass: welcome[0].pass };
}

/** Come back without a pass and answer the door with `key`, bent by `twist`. The frames that followed. */
async function comeBack(w: World, p: Phone, key: AnyKey, twist: Twist = {}, addr = ADDR): Promise<{ frames: Frame[]; conn: FakeConn; door: Frame }> {
  const { conn, sock, first } = knock(w, p, {}, addr);
  assert.equal(first.t, "door", JSON.stringify(first));
  await answer(w, sock, await key.assert(first.challenge, twist));
  const frames = conn.take();
  w.relay.disconnect(sock); // and the tab is closed again
  return { frames, conn, door: first };
}

const refusedAtDoor = (frames: Frame[], conn: FakeConn, why: string): void => {
  assert.deepEqual(frames.map((f) => [f.t, f.code]), [["error", "door"]], why);
  assert.equal(typeof frames[0].text, "string");
  assert.deepEqual(conn.closed, { code: 1008, reason: "door" }, why);
};

// ---- the pieces ---------------------------------------------------------------------------------

describe("door: signatures in DER", () => {
  test("r and s come out as 32 bytes each, however short or long they were written", () => {
    const cases: [number[], number[]][] = [
      [[0x01], [0x02]], // tiny numbers: padded on the left
      [[0x7f, ...new Array(31).fill(0xab)], [0x80, ...new Array(31).fill(0xcd)]], // s has its top bit set: DER puts a zero in front
      [[0xff, ...new Array(31).fill(0xff)], [0xff, ...new Array(31).fill(0x01)]],
      [[0x12, 0x34], new Array(32).fill(0x11)],
    ];
    for (const [r, s] of cases) {
      const raw = new Uint8Array(64);
      raw.set(r, 32 - r.length);
      raw.set(s, 64 - s.length);
      const der = rawToDer(raw);
      assert.deepEqual(derToRaw(der), raw, Buffer.from(der).toString("hex"));
    }
  });

  test("a real signature survives the round trip and still verifies", async () => {
    const pair = (await crypto.subtle.generateKey({ name: "ECDSA", namedCurve: "P-256" }, true, ["sign", "verify"])) as CryptoKeyPair;
    const data = new TextEncoder().encode("orq-door-1\nassert\norq.ejemplo.net\nreto");
    for (let i = 0; i < 40; i++) {
      const raw = new Uint8Array(await crypto.subtle.sign({ name: "ECDSA", hash: "SHA-256" }, pair.privateKey, data));
      const back = derToRaw(rawToDer(raw));
      assert.ok(back);
      assert.deepEqual(back, raw);
      assert.equal(await crypto.subtle.verify({ name: "ECDSA", hash: "SHA-256" }, pair.publicKey, back, data), true);
    }
  });

  test("anything that is not exactly one such sequence is refused, not repaired", () => {
    const hex = (text: string): Uint8Array => new Uint8Array(Buffer.from(text.replace(/\s/g, ""), "hex"));
    const r = "11".repeat(32);
    const good = `3044 0220${r} 0220${r}`;
    assert.ok(derToRaw(hex(good)));
    const bad: [string, string][] = [
      ["empty", ""],
      ["only the tag", "30"],
      ["not a sequence", `3144 0220${r} 0220${r}`],
      ["a byte after the end", `${good} 00`],
      ["a length longer than what is there", `3045 0220${r} 0220${r}`],
      ["a length shorter than what is there", `3043 0220${r} 0220${r}`],
      ["the long form for a short length", `308144 0220${r} 0220${r}`],
      ["an indefinite length", `3080 0220${r} 0220${r} 0000`],
      ["one number only", `3022 0220${r}`],
      ["three numbers", `3066 0220${r} 0220${r} 0220${r}`],
      ["r is not an integer", `3044 0420${r} 0220${r}`],
      ["s is not an integer", `3044 0220${r} 0320${r}`],
      ["r is negative", `3044 0220 ff${"11".repeat(31)} 0220${r}`],
      ["r has a zero in front that it does not need", `3045 0221 00${r} 0220${r}`],
      ["r is zero", `3025 020100 0220${r}`],
      ["r is empty", `3024 0200 0220${r}`],
      ["s is longer than the curve", `3046 0220${r} 0222 0080${r}`],
      ["s is 33 bytes without being a sign byte", `3045 0220${r} 0221 01${r}`],
      ["r runs past the sequence", `3044 0240${r} 0220${r}`],
      ["r || s, not DER at all", `${r}${r}`],
    ];
    for (const [why, text] of bad) assert.equal(derToRaw(hex(text)), null, why);
  });
});

describe("door: base64url, read strictly", () => {
  test("one spelling per value, nothing else in it, and never more than asked", () => {
    assert.deepEqual(fromBase64url("AQID", 10), Uint8Array.of(1, 2, 3));
    assert.deepEqual(fromBase64url("AQ", 10), Uint8Array.of(1));
    assert.deepEqual(fromBase64url(toBase64url(new Uint8Array(1023).fill(0xfb)), 1023)?.length, 1023);
    for (const wrong of ["", "AQ==", "AR", "AQI+", "AQI/", "A", "AQIDB", "AQ ID", "AQ\nID", "ÁQID", 7, null, undefined, ["AQID"]]) {
      assert.equal(fromBase64url(wrong, 10), null, JSON.stringify(wrong));
    }
    assert.equal(fromBase64url(toBase64url(new Uint8Array(11)), 10), null);
    assert.equal(fromBase64url("A".repeat(5_000_000), 10), null); // refused by its length, before it is decoded
  });
});

describe("door: which public keys are taken", () => {
  const der = (text: string): Uint8Array => new Uint8Array(Buffer.from(text, "hex"));
  /** DER, by hand, to build the keys no honest generator makes. */
  const tlv = (tag: number, content: Uint8Array): Uint8Array => {
    const length = content.length < 0x80 ? [content.length] : content.length < 0x100 ? [0x81, content.length] : [0x82, content.length >> 8, content.length & 0xff];
    return Uint8Array.from([tag, ...length, ...content]);
  };
  const int = (bytes: Uint8Array): Uint8Array => tlv(0x02, bytes[0] & 0x80 ? Uint8Array.from([0, ...bytes]) : bytes);
  const rsaSpki = (n: Uint8Array, e: Uint8Array): Uint8Array => {
    const key = tlv(0x30, Uint8Array.from([...int(n), ...int(e)]));
    return tlv(0x30, Uint8Array.from([...der("300d06092a864886f70d0101010500"), ...tlv(0x03, Uint8Array.from([0, ...key]))]));
  };

  test("P-256, and RSA from 2048 bits: each only for its own algorithm", async () => {
    const p256 = unb64u((await DoorKeyPair.p256()).spki);
    const rsa = unb64u((await DoorKeyPair.rsa(2048)).spki);
    assert.deepEqual(inspectSpki(p256), { type: "P-256" });
    assert.deepEqual(inspectSpki(rsa), { type: "RSA", bits: 2048 });
    assert.equal(acceptableSpki(p256, ES256), true);
    assert.equal(acceptableSpki(rsa, RS256), true);
    assert.equal(acceptableSpki(p256, RS256), false);
    assert.equal(acceptableSpki(rsa, ES256), false);
    assert.deepEqual(inspectSpki(unb64u((await DoorKeyPair.rsa(3072)).spki)), { type: "RSA", bits: 3072 });
    // the builder above makes what the runtime makes: what follows is then about the keys, not the builder
    const n = rsa.subarray(rsa.length - 5 - 256, rsa.length - 5);
    assert.deepEqual(rsaSpki(n, Uint8Array.of(1, 0, 1)), rsa);
  });

  test("a short RSA key, another curve, another algorithm: no", async () => {
    const weak = unb64u((await DoorKeyPair.rsa(1024)).spki);
    assert.deepEqual(inspectSpki(weak), { type: "RSA", bits: 1024 });
    assert.equal(acceptableSpki(weak, RS256), false);
    const almost = rsaSpki(Uint8Array.from([0x7f, ...new Array(254).fill(0xff), 0xfd]), Uint8Array.of(1, 0, 1)); // 2047 bits
    assert.deepEqual(inspectSpki(almost), { type: "RSA", bits: 2047 });
    assert.equal(acceptableSpki(almost, RS256), false);

    for (const curve of ["P-384", "P-521"]) {
      const other = unb64u((await DoorKeyPair.p256(curve)).spki);
      assert.equal(inspectSpki(other), null, curve);
      assert.equal(acceptableSpki(other, ES256), false, curve);
    }
    const ed25519 = der(`302a300506032b6570032100${"ab".repeat(32)}`);
    assert.equal(inspectSpki(ed25519), null);
    const secp256k1 = der(`3056301006072a8648ce3d020106052b8104000a03420004${"11".repeat(64)}`);
    assert.equal(inspectSpki(secp256k1), null);
    // RSA-PSS says RSA too, with another name: not the plain key the door verifies with
    const n = new Uint8Array(256).fill(0xc3);
    n[255] = 0xc1;
    const pss = Uint8Array.from(rsaSpki(n, Uint8Array.of(1, 0, 1)));
    assert.deepEqual(inspectSpki(pss), { type: "RSA", bits: 2048 });
    assert.equal(pss[16], 0x01); // the last number of the algorithm's name: 1.2.840.113549.1.1.1
    pss[16] = 0x0a; // …1.1.10 is RSASSA-PSS
    assert.equal(inspectSpki(pss), null);
  });

  test("a key with a byte out of place is not a key", async () => {
    const p256 = unb64u((await DoorKeyPair.p256()).spki);
    const rsa = unb64u((await DoorKeyPair.rsa(2048)).spki);
    const n = new Uint8Array(256).fill(0xc3);
    n[255] = 0xc1; // odd, like any modulus
    assert.deepEqual(inspectSpki(rsaSpki(n, Uint8Array.of(1, 0, 1))), { type: "RSA", bits: 2048 });
    const compressed = Uint8Array.from(p256);
    compressed[26] = 0x02; // says "compressed point" and is not one
    const cases: [string, Uint8Array][] = [
      ["empty", new Uint8Array(0)],
      ["a P-256 key cut short", p256.subarray(0, 90)],
      ["a P-256 key with a byte to spare", Uint8Array.from([...p256, 0])],
      ["a P-256 key that says compressed", compressed],
      ["an RSA key cut short", rsa.subarray(0, rsa.length - 1)],
      ["an RSA key with a byte to spare", Uint8Array.from([...rsa, 0])],
      ["an exponent of 3", rsaSpki(n, Uint8Array.of(3))],
      ["an even exponent", rsaSpki(n, Uint8Array.of(1, 0, 0))],
      ["an exponent of five bytes", rsaSpki(n, Uint8Array.of(1, 0, 0, 0, 1))],
      ["an even modulus", rsaSpki(new Uint8Array(256).fill(0xc2), Uint8Array.of(1, 0, 1))],
      ["random bytes", crypto.getRandomValues(new Uint8Array(91))],
      ["just a sequence", der("3000")],
    ];
    for (const [why, spki] of cases) assert.equal(inspectSpki(spki), null, why);
    assert.equal(acceptableSpki(rsaSpki(Uint8Array.from([0x80, ...new Array(1022).fill(0xff), 0xfd]), Uint8Array.of(1, 0, 1)), RS256), true); // 8192 bits
    assert.equal(acceptableSpki(rsaSpki(Uint8Array.from([0x01, ...new Array(1023).fill(0xff), 0xfd]), Uint8Array.of(1, 0, 1)), RS256), false); // 8193: no
  });
});

// ---- the door, as a phone meets it --------------------------------------------------------------

describe("door: a new phone", () => {
  test("after pairing it is challenged, registers its key, and is in with a pass", async () => {
    const w = await world();
    const key = await WebAuthnKey.create();
    const { p, conn, sock, door } = await newcomer(w);
    assert.deepEqual(Object.keys(door).sort(), ["challenge", "may_register", "origin", "registered", "rp", "t"]);
    assert.match(door.challenge, /^[A-Za-z0-9_-]{43}$/);
    assert.deepEqual([door.rp, door.origin, door.registered, door.may_register], [RP, ORIGIN, [], true]);
    assert.equal(conn.closed, null);

    await answer(w, sock, await key.register(door.challenge));
    const frames = conn.take();
    assert.deepEqual(frames.map((f) => f.t), ["welcome"]);
    const welcome = frames[0];
    assert.equal(welcome.door, "on");
    assert.match(welcome.pass, /^[A-Za-z0-9_-]{43}$/);
    assert.equal(welcome.pass_until, w.clock.seconds + 12 * 3600);
    assert.deepEqual(welcome.key, { pc: PC, kid: KID, wrap: p.wrap });
    assert.equal(conn.closed, null);

    // what is kept: the public half of the key, and of the pass only its SHA-256
    assert.deepEqual(w.db.all("SELECT dev, id, kind, alg, spki FROM door_keys"), [{ dev: p.id, id: key.id, kind: "webauthn", alg: -7, spki: key.pair.spki }]);
    assert.deepEqual(w.db.all("SELECT hash, dev, expires FROM passes"), [{ hash: sha256hex(welcome.pass), dev: p.id, expires: welcome.pass_until }]);
    const everything = JSON.stringify([w.db.all("SELECT * FROM passes"), w.db.all("SELECT * FROM devices"), w.db.all("SELECT * FROM door_keys")]);
    assert.equal(everything.includes(welcome.pass), false);
    assert.equal(everything.includes(p.a), false);
  });

  test("with a live pass there is no door; without one, the registered key is asked for", async () => {
    const w = await world();
    const key = await WebAuthnKey.create();
    const { p, pass } = await registered(w, key);

    const again = knock(w, p, { pass });
    assert.equal(again.first.t, "welcome");
    assert.equal(again.first.door, "on");
    assert.equal("pass" in again.first, false); // a pass is only given on passing the door
    assert.equal("pass_until" in again.first, false);

    const { first } = knock(w, p);
    assert.equal(first.t, "door");
    assert.deepEqual(first.registered, [{ id: key.id, kind: "webauthn" }]);
    assert.equal(first.may_register, false);
    for (const wrong of ["x".repeat(43), pass.slice(1), `${pass}x`, "", 7, null, { pass }]) {
      const tried = knock(w, p, { pass: wrong });
      assert.equal(tried.first.t, "door", JSON.stringify(wrong));
      w.relay.disconnect(tried.sock);
    }
  });

  test("the pass lasts what the relay was told, and not a second more", async () => {
    const w = await world({ hours: 0.5 });
    const key = await WebAuthnKey.create();
    const { p, pass } = await registered(w, key);
    const until = w.clock.seconds + 1800;
    assert.deepEqual(w.relay.authSession(`${p.id}.${p.a}.${pass}`, ADDR), { device: w.relay.authPhone(`${p.id}.${p.a}`, ADDR), until });
    w.clock.advance(1_799_000);
    assert.equal(knock(w, p, { pass }).first.t, "welcome");
    w.clock.advance(1_000);
    assert.equal(knock(w, p, { pass }).first.t, "door"); // expired: back to the door
    assert.equal(w.relay.authSession(`${p.id}.${p.a}.${pass}`, ADDR), "door");
    w.relay.sweep();
    assert.deepEqual(w.db.all("SELECT hash FROM passes"), []);
    // passing the door again earns a new one
    const back = await comeBack(w, p, key);
    assert.deepEqual(back.frames.map((f) => f.t), ["welcome"]);
    assert.notEqual(back.frames[0].pass, pass);
    assert.equal(back.frames[0].pass_until, w.clock.seconds + 1800);
  });

  test("one device's pass opens nothing for another", async () => {
    const w = await world();
    const mine = await registered(w, await WebAuthnKey.create());
    const theirs = await registered(w, await WebAuthnKey.create());
    assert.equal(knock(w, theirs.p, { pass: mine.pass }).first.t, "door");
    assert.equal(w.relay.authSession(`${theirs.p.id}.${theirs.p.a}.${mine.pass}`, ADDR), "door");
    assert.equal(knock(w, mine.p, { pass: mine.pass }).first.t, "welcome");
    // nor does a good pass make up for a wrong A
    assert.equal(w.relay.authSession(`${mine.p.id}.${"z".repeat(43)}.${mine.pass}`, ADDR), "unauthorized");
    assert.equal(knock(w, { id: mine.p.id, a: "z".repeat(43) }, { pass: mine.pass }).first.code, "unauthorized");
  });

  test("what needs the door and what does not: A alone is enough only for what is sealed", async () => {
    const w = await world();
    const { p, pass } = await registered(w, await WebAuthnKey.create());
    const device = w.relay.authPhone(`${p.id}.${p.a}`, ADDR) as Device;
    assert.equal(device.id, p.id);
    assert.equal((w.relay.authPhone(`${p.id}.${p.a}.${pass}`, ADDR) as Device).id, p.id);
    assert.equal((w.relay.authPhone(`${p.id}.${p.a}.${"x".repeat(43)}`, ADDR) as Device).id, p.id); // the pass is not looked at
    assert.equal(w.relay.authSession(`${p.id}.${p.a}`, ADDR), "door");
    assert.equal(w.relay.authSession(`${p.id}.${p.a}.${"x".repeat(43)}`, ADDR), "door");
    assert.equal(w.relay.guarded, true);
    // none of those "door" answers is a failed attempt: the credential was good
    for (let i = 0; i < 20; i++) w.relay.authSession(`${p.id}.${p.a}`, ADDR);
    assert.equal(w.relay.authPhone(`${p.id}.${"z".repeat(43)}`, ADDR), "unauthorized");
  });

  test("a device keeps a bounded number of passes", async () => {
    const w = await world();
    const key = await WebAuthnKey.create();
    const { p, pass } = await registered(w, key);
    for (let i = 0; i < 20; i++) {
      w.clock.advance(1000);
      assert.equal((await comeBack(w, p, key)).frames[0].t, "welcome");
    }
    assert.equal(w.db.all("SELECT hash FROM passes WHERE dev = ?", p.id).length, 16);
    assert.equal(knock(w, p, { pass }).first.t, "door"); // the oldest went first
  });
});

describe("door: coming back", () => {
  test("each kind of key opens its own door: ES256, RS256 and the app's", async () => {
    const w = await world();
    const keys: [string, AnyKey, number][] = [
      ["webauthn", await WebAuthnKey.create(-7), -7], ["webauthn", await WebAuthnKey.create(-257), -257], ["app", await AppKey.create(), -7],
    ];
    for (const [kind, key, alg] of keys) {
      const { p } = await registered(w, key);
      assert.deepEqual(w.db.get("SELECT kind, alg FROM door_keys WHERE dev = ?", p.id), { kind, alg });
      const { frames, conn, door } = await comeBack(w, p, key);
      assert.deepEqual(door.registered, [{ id: key.id, kind }]);
      assert.deepEqual(frames.map((f) => [f.t, f.door, typeof f.pass]), [["welcome", "on", "string"]], kind);
      assert.equal(conn.closed, null);
    }
  });

  test("the app signs exactly the line the protocol writes (known answer)", async () => {
    // the relay's randomness gives the challenge of the protocol's known answers
    const w = await world({ random: (bytes) => Uint8Array.from({ length: bytes }, (_, i) => i) });
    const challenge = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8";
    const pair = await DoorKeyPair.p256();
    const id = "00112233aabbccdd";
    const sign = async (line: string): Promise<string> => b64u(await pair.sign(new TextEncoder().encode(line)));

    const fresh = await newcomer(w);
    assert.equal(fresh.door.challenge, challenge);
    await answer(w, fresh.sock, { register: { kind: "app", id, spki: pair.spki, sig: await sign(`orq-door-1\nregister\norq.ejemplo.net\n${challenge}`) } });
    assert.deepEqual(fresh.conn.take().map((f) => f.t), ["welcome"]);

    const back = knock(w, fresh.p);
    assert.deepEqual(back.first.registered, [{ id, kind: "app" }]);
    await answer(w, back.sock, { assert: { kind: "app", id, sig: await sign(`orq-door-1\nassert\norq.ejemplo.net\n${challenge}`) } });
    assert.deepEqual(back.conn.take().map((f) => f.t), ["welcome"]);
  });

  test("a WebAuthn proof that is wrong in any one way is refused", async () => {
    const w = await world();
    for (const alg of [-7, -257] as const) {
      const key = await WebAuthnKey.create(alg);
      const stranger = await WebAuthnKey.create(alg);
      const { p } = await registered(w, key);
      const another = "B".repeat(43);
      const twists: [string, Twist][] = [
        ["a challenge that is not the one given", { challenge: another }],
        ["another origin", { origin: "https://orq.ejemplo.net.evil.example" }],
        ["the same host over http", { origin: "http://orq.ejemplo.net" }],
        ["the same host on another port", { origin: "https://orq.ejemplo.net:8443" }],
        ["the origin with a slash", { origin: `${ORIGIN}/` }],
        ["another relying party", { rp: "evil.example" }],
        ["a parent domain as relying party", { rp: "ejemplo.net" }],
        ["no user verification", { flags: 0x01 }],
        ["no user presence", { flags: 0x04 }],
        ["no flags at all", { flags: 0x00 }],
        ["a registration passed off as an entry", { type: "webauthn.create" }],
        ["no type", { type: "" }],
        ["asked for from inside another site's frame", { crossOrigin: true }],
        ["signed by another key", { signer: stranger.pair }],
        ["a signature with one bit flipped", { signature: (sig) => Uint8Array.from(sig, (byte, i) => (i === sig.length - 1 ? byte ^ 1 : byte)) }],
        ["a signature with a byte after it", { signature: (sig) => Uint8Array.from([...sig, 0]) }],
        ["a signature cut short", { signature: (sig) => sig.subarray(0, sig.length - 1) }],
        ["an empty signature", { reply: { sig: "" } }],
        ["no signature", { reply: { sig: undefined } }],
        ["a signature that is not base64url", { reply: { sig: "no es base64url!" } }],
        ["authenticator data cut short", { reply: { auth_data: b64u(new Uint8Array(36)) } }],
        ["no authenticator data", { reply: { auth_data: undefined } }],
        ["client data that is not JSON", { reply: { client_data: b64u(new TextEncoder().encode("{no es json")) } }],
        ["client data that is not an object", { reply: { client_data: b64u(new TextEncoder().encode("[]")) } }],
        ["client data over its size", { reply: { client_data: b64u(new Uint8Array(5000).fill(0x20)) } }],
        ["a key id nobody registered", { reply: { id: stranger.id } }],
        ["the right id, said to be the app's", { reply: { kind: "app" } }],
        ["a kind that does not exist", { reply: { kind: "fido" } }],
      ];
      if (alg === -7) {
        // DER, bent: the numbers are right and the writing is not
        twists.push(
          ["r || s instead of DER", { signature: (sig) => derToRaw(sig) as Uint8Array }],
          ["DER with its length in the long form", { signature: (sig) => Uint8Array.from([0x30, 0x81, sig[1], ...sig.subarray(2)]) }],
          ["DER with a zero stuffed in front of r", { signature: (sig) => (sig[4] & 0x80 || sig[3] === 33 ? Uint8Array.of(0x30) : Uint8Array.from([0x30, sig[1] + 1, 0x02, sig[3] + 1, 0x00, ...sig.subarray(4)])) }],
          ["a sequence of nothing", { signature: () => Uint8Array.of(0x30, 0x00) }],
        );
      }
      for (const [why, twist] of twists) {
        const { conn, sock, first } = knock(w, p);
        assert.equal(first.t, "door", `${why}: ${JSON.stringify(first)}`);
        await answer(w, sock, await key.assert(first.challenge, twist));
        refusedAtDoor(conn.take(), conn, `${alg} ${why}`);
        // the key itself is as good as ever: a proper proof gets in, and clears the count of failures
        assert.deepEqual((await comeBack(w, p, key)).frames.map((f) => f.t), ["welcome"], `${alg} after: ${why}`);
      }
      // signed data that was changed after signing
      const { conn, sock, first } = knock(w, p);
      const reply = (await key.assert(first.challenge)) as { assert: Record<string, string> };
      const data = unb64u(reply.assert.auth_data);
      data[36] ^= 1; // the counter
      reply.assert.auth_data = b64u(data);
      await answer(w, sock, reply);
      refusedAtDoor(conn.take(), conn, "authenticator data changed after signing");
    }
  });

  test("the app's proof, wrong in any one way, is refused too", async () => {
    const w = await world();
    const key = await AppKey.create();
    const stranger = await AppKey.create();
    const { p } = await registered(w, key);
    const twists: [string, Twist][] = [
      ["another challenge", { challenge: "B".repeat(43) }],
      ["another relay's name", { rp: "evil.example" }],
      ["signed by another key", { signer: stranger.pair }],
      ["a signature with a byte after it", { signature: (sig) => Uint8Array.from([...sig, 0]) }],
      ["r || s instead of DER", { signature: (sig) => derToRaw(sig) as Uint8Array }],
      ["no signature", { reply: { sig: undefined } }],
      ["a key id nobody registered", { reply: { id: stranger.id } }],
      ["an id that is not 16 hexadecimal characters", { reply: { id: "XYZ" } }],
      ["the right id, said to be WebAuthn's", { reply: { kind: "webauthn" } }],
    ];
    for (const [why, twist] of twists) {
      const { frames, conn } = await comeBack(w, p, key, twist);
      refusedAtDoor(frames, conn, why);
      assert.deepEqual((await comeBack(w, p, key)).frames.map((f) => f.t), ["welcome"], `after: ${why}`);
    }
    // the line signed on registering does not pass for the one signed on entering
    const { conn, sock, first } = knock(w, p);
    const registering = (await key.register(first.challenge)) as { register: Record<string, string> };
    await answer(w, sock, { assert: { kind: "app", id: key.id, sig: registering.register.sig } });
    refusedAtDoor(conn.take(), conn, "a register signature as an assert");
  });

  test("a challenge is good once: an answer made for another socket's challenge is worth nothing", async () => {
    const w = await world();
    const key = await WebAuthnKey.create();
    const { p } = await registered(w, key);
    // somebody watches a good answer go by
    const first = knock(w, p);
    const seen = await key.assert(first.first.challenge);
    await answer(w, first.sock, seen);
    assert.deepEqual(first.conn.take().map((f) => f.t), ["welcome"]);
    // and plays it again on a socket of their own, which was given another challenge
    const replay = knock(w, p);
    assert.notEqual(replay.first.challenge, first.first.challenge);
    await answer(w, replay.sock, seen);
    refusedAtDoor(replay.conn.take(), replay.conn, "replayed");
    assert.equal((await comeBack(w, p, key)).frames[0].t, "welcome");

    // on one socket, the first answer spends the challenge: a second one is not even looked at
    const twice = knock(w, p);
    const good = await key.assert(twice.first.challenge);
    const both = [w.relay.receive(twice.sock, JSON.stringify({ t: "door", ...good })), w.relay.receive(twice.sock, JSON.stringify({ t: "door", ...good }))];
    await Promise.all(both);
    assert.deepEqual(twice.conn.take().map((f) => f.t), ["welcome"]);
    // a wrong answer first, then the right one: too late
    const late = knock(w, p);
    const wrong = w.relay.receive(late.sock, JSON.stringify({ t: "door", ...(await key.assert(late.first.challenge, { flags: 0x01 })) }));
    const right = w.relay.receive(late.sock, JSON.stringify({ t: "door", ...(await key.assert(late.first.challenge)) }));
    await Promise.all([wrong, right]);
    refusedAtDoor(late.conn.take(), late.conn, "the second answer on a socket");
    assert.equal((await comeBack(w, p, key)).frames[0].t, "welcome");
  });

  test("a reply that is neither a register nor an assert, or both, is a failed proof", async () => {
    const w = await world();
    const key = await WebAuthnKey.create();
    const { p } = await registered(w, key);
    for (const make of [
      async () => ({}), async () => ({ assert: "sí" }), async () => ({ assert: null }), async () => ({ register: {} }),
      async (challenge: string) => ({ ...(await key.assert(challenge)), ...(await key.register(challenge)) }),
    ]) {
      const { conn, sock, first } = knock(w, p);
      await answer(w, sock, await make(first.challenge));
      refusedAtDoor(conn.take(), conn, "malformed reply");
      assert.equal((await comeBack(w, p, key)).frames[0].t, "welcome");
    }
  });

  test("the door waits 120 s and no longer; while it waits, the socket is not in", async () => {
    const w = await world();
    const key = await WebAuthnKey.create();
    const { p } = await registered(w, key);
    w.relay.open({ v: 2, pc: PC, sid: SID, kid: KID, card: VECTORS.card });
    const lines: Frame[] = [];
    w.relay.stream(SID, { write: (line) => void lines.push(JSON.parse(line)), close: () => {} });
    lines.length = 0;

    const { conn, sock, first } = knock(w, p);
    // at the door only the door is listened to (and a ping answered, so the connection is kept open)
    void w.relay.receive(sock, JSON.stringify({ t: "attach", sid: SID }));
    void w.relay.receive(sock, JSON.stringify({ t: "order", sid: SID, n: 5, body: VECTORS.orderBody, sig: VECTORS.orderSig }));
    void w.relay.receive(sock, JSON.stringify({ t: "ping" }));
    assert.deepEqual(conn.take(), [{ t: "ping" }]);
    assert.deepEqual(lines, []);
    w.relay.send(SID, { v: 2, msgs: [{ to: "*", m: { t: "x", k: VECTORS.k, c: VECTORS.snapshot } }] });
    w.relay.close(SID); // a change of presence goes to every phone that is in: not to this one
    assert.deepEqual(conn.take(), []);

    w.clock.advance(119_999);
    assert.equal(conn.closed, null);
    w.clock.advance(1);
    refusedAtDoor(conn.take(), conn, "nobody answered");
    await answer(w, sock, await key.assert(first.challenge)); // too late: the socket is gone
    assert.deepEqual(conn.take(), []);

    // letting it time out is not a failed proof: it can be done any number of times
    for (let i = 0; i < 8; i++) {
      const idle = knock(w, p);
      assert.equal(idle.first.t, "door");
      w.clock.advance(120_000);
      assert.ok(idle.conn.closed);
    }
    assert.equal((await comeBack(w, p, key)).frames[0].t, "welcome");
  });

  test("sockets at the door count as that phone's eight, but only those that are in keep their place", async () => {
    const w = await world();
    const key = await WebAuthnKey.create();
    const { p, pass } = await registered(w, key);
    // whoever copied `A` can stand at the door eight times over, and that must not keep the phone out
    const waiting = [];
    for (let i = 0; i < 8; i++) waiting.push(knock(w, p));
    assert.ok(waiting.every((one) => one.first.t === "door"));
    assert.equal(knock(w, p, { pass }).first.t, "welcome");
    // the one that had stood there longest gave up its place: told so, and closed
    assert.deepEqual(waiting[0].conn.frames.map((f) => [f.t, f.code]), [["error", "busy"]]);
    assert.equal(waiting[0].conn.closed?.code, 1008);
    assert.equal(waiting[1].conn.closed, null);
    // another one at the door takes the next oldest's place, never that of the socket that is in
    assert.equal(knock(w, p).first.t, "door");
    assert.equal(waiting[1].conn.closed?.code, 1008);
    // eight that are in: now it is the ninth that does not fit, with or without a pass
    const inside = [];
    for (let i = 0; i < 7; i++) inside.push(knock(w, p, { pass }));
    assert.ok(inside.every((one) => one.first.t === "welcome"));
    assert.equal(knock(w, p).first.code, "busy");
    assert.equal(knock(w, p, { pass }).first.code, "busy");
    assert.ok(inside.every((one) => one.conn.closed === null));
    w.relay.disconnect(inside[0].sock);
    assert.equal(knock(w, p, { pass }).first.t, "welcome");
  });

  test("a socket lives as long as the pass it came in with: when that expires it is closed, and the phone is back at the door", async () => {
    const w = await world();
    const key = await WebAuthnKey.create();
    const { p, pass } = await registered(w, key);
    const until = w.clock.seconds + 12 * 3600;
    w.clock.advance(60 * 60_000);
    const early = knock(w, p, { pass }); // in with the pass, eleven hours before it expires
    assert.equal(early.first.t, "welcome");
    w.clock.advance(6 * 60 * 60_000);
    const late = knock(w, p); // through the door again: a pass of its own, good for twelve hours more
    await answer(w, late.sock, await key.assert(late.first.challenge));
    assert.equal(late.conn.take()[0].t, "welcome");
    w.clock.advance(until * 1000 - w.clock.now() - 1);
    assert.equal(early.conn.closed, null);
    w.clock.advance(1);
    // no `error` frame: the phone has done nothing wrong, it connects again by itself
    assert.deepEqual(early.conn.closed, { code: CLOSE_EXPIRED, reason: "pass" });
    assert.deepEqual(early.conn.take(), []);
    assert.equal(late.conn.closed, null); // each socket goes with its own pass
    // it comes back with what it has, a pass that is no longer good: the door
    assert.equal(knock(w, p, { pass }).first.t, "door");
    w.clock.advance(7 * 60 * 60_000);
    assert.deepEqual(late.conn.closed, { code: CLOSE_EXPIRED, reason: "pass" });
  });

  test("a pass of thirty days outlives the longest timer there is, and its socket still closes on time", async () => {
    const w = await world({ hours: 720 });
    const { p, pass } = await registered(w, await WebAuthnKey.create());
    const until = w.clock.seconds + 720 * 3600;
    const { conn, first } = knock(w, p, { pass });
    assert.equal(first.t, "welcome");
    w.clock.advance(25 * 24 * 60 * 60_000); // past 2^31 ms
    assert.equal(conn.closed, null);
    w.clock.advance(until * 1000 - w.clock.now());
    assert.deepEqual(conn.closed, { code: CLOSE_EXPIRED, reason: "pass" });
  });
});

describe("door: who may bring a key", () => {
  test("a phone that already has one cannot add another", async () => {
    const w = await world();
    const key = await WebAuthnKey.create();
    const { p } = await registered(w, key);
    for (const intruder of [await WebAuthnKey.create(), await WebAuthnKey.create(-257), await AppKey.create()]) {
      const { conn, sock, first } = knock(w, p);
      assert.equal(first.may_register, false);
      await answer(w, sock, await intruder.register(first.challenge));
      refusedAtDoor(conn.take(), conn, "a second key");
      assert.equal((await comeBack(w, p, key)).frames[0].t, "welcome");
    }
    assert.equal(w.db.all("SELECT id FROM door_keys WHERE dev = ?", p.id).length, 1);
  });

  test("ten minutes after pairing, a phone without a key no longer gets in: it pairs again", async () => {
    const w = await world();
    const fresh = await newcomer(w);
    assert.equal(fresh.door.may_register, true);
    w.clock.advance(9 * 60_000 + 59_000);
    assert.equal(knock(w, fresh.p).first.may_register, true);
    w.clock.advance(1_000);
    const { conn, sock, first } = knock(w, fresh.p);
    assert.deepEqual([first.t, first.registered, first.may_register], ["door", [], false]);
    await answer(w, sock, await (await WebAuthnKey.create()).register(first.challenge));
    refusedAtDoor(conn.take(), conn, "registering after the ten minutes");
    assert.equal(w.db.all("SELECT id FROM door_keys").length, 0);

    // a challenge given inside the ten minutes is good for its two minutes
    const other = await newcomer(w);
    w.clock.advance(9 * 60_000 + 59_000);
    const last = knock(w, other.p);
    assert.equal(last.first.may_register, true);
    w.clock.advance(60_000);
    await answer(w, last.sock, await (await AppKey.create()).register(last.first.challenge));
    assert.deepEqual(last.conn.take().map((f) => f.t), ["welcome"]);
  });

  test("a phone the computer declares, but that never paired through this relay, cannot bring a key", async () => {
    const w = await world();
    const p = await phone("a1b2c3d4e5f6", "a");
    w.devices.push(p);
    declare(w); // as after the relay lost its data: the computer says the phone is its own, with a valid A
    const { conn, sock, first } = knock(w, p);
    assert.deepEqual([first.t, first.registered, first.may_register], ["door", [], false]);
    await answer(w, sock, await (await WebAuthnKey.create()).register(first.challenge));
    refusedAtDoor(conn.take(), conn, "never paired here");
    assert.equal(w.relay.authSession(`${p.id}.${p.a}`, ADDR), "door");
    assert.equal(w.db.all("SELECT id FROM door_keys").length, 0);
  });

  test("a key of a kind the door does not take is not registered", async () => {
    const w = await world();
    const es = await DoorKeyPair.p256();
    const rsa = await DoorKeyPair.rsa(2048);
    const weak = await DoorKeyPair.rsa(1024);
    const p384 = await DoorKeyPair.p256("P-384");
    const garbage = b64u(crypto.getRandomValues(new Uint8Array(91)));
    const offCurve = unb64u(es.spki);
    offCurve[90] ^= 1; // a point that is not on the curve
    const cases: [string, (challenge: string) => Promise<Record<string, unknown>>][] = [
      ["RSA of 1024 bits", async (c) => (await WebAuthnKey.create(-257, weak)).register(c)],
      ["P-384", async (c) => (await WebAuthnKey.create(-7, p384)).register(c)],
      ["an RSA key said to be ES256", async (c) => (await WebAuthnKey.create(-7)).register(c, { reply: { spki: rsa.spki } })],
      ["a P-256 key said to be RS256", async (c) => (await WebAuthnKey.create(-257, rsa)).register(c, { reply: { spki: es.spki } })],
      ["an algorithm the door does not know", async (c) => (await WebAuthnKey.create()).register(c, { reply: { alg: -8 } })],
      ["no algorithm", async (c) => (await WebAuthnKey.create()).register(c, { reply: { alg: undefined } })],
      ["an algorithm as text", async (c) => (await WebAuthnKey.create()).register(c, { reply: { alg: "-7" } })],
      ["bytes that are no key", async (c) => (await WebAuthnKey.create()).register(c, { reply: { spki: garbage } })],
      ["a point off the curve", async (c) => (await WebAuthnKey.create()).register(c, { reply: { spki: b64u(offCurve) } })],
      ["no key", async (c) => (await WebAuthnKey.create()).register(c, { reply: { spki: undefined } })],
      ["an id that is not base64url", async (c) => (await WebAuthnKey.create()).register(c, { reply: { id: "con espacios" } })],
      ["an id of 2000 characters", async (c) => (await WebAuthnKey.create()).register(c, { reply: { id: "A".repeat(2000) } })],
      ["the app with an RSA key", async (c) => (await AppKey.create(rsa)).register(c)],
      ["the app with a P-384 key", async (c) => (await AppKey.create(p384)).register(c)],
      ["the app with an id that is not 16 hexadecimal characters", async (c) => (await AppKey.create()).register(c, { reply: { id: "A1B2C3D4E5F60718" } })],
    ];
    for (const [why, make] of cases) {
      const fresh = await newcomer(w, "198.51.100.20");
      await answer(w, fresh.sock, await make(fresh.door.challenge));
      refusedAtDoor(fresh.conn.take(), fresh.conn, why);
    }
    assert.equal(w.db.all("SELECT id FROM door_keys").length, 0);
  });

  test("a registration that is wrong in any one way is refused", async () => {
    const w = await world();
    const twists: [string, Twist][] = [
      ["another challenge", { challenge: "B".repeat(43) }],
      ["another origin", { origin: "https://evil.example" }],
      ["another relying party", { rp: "evil.example" }],
      ["no user verification", { flags: 0x41 }],
      ["no user presence", { flags: 0x44 }],
      ["an entry passed off as a registration", { type: "webauthn.get" }],
      ["asked for from inside another site's frame", { crossOrigin: true }],
      ["authenticator data cut short", { reply: { auth_data: b64u(new Uint8Array(20)) } }],
      ["no client data", { reply: { client_data: undefined } }],
    ];
    for (const [why, twist] of twists) {
      const fresh = await newcomer(w, "198.51.100.21");
      await answer(w, fresh.sock, await (await WebAuthnKey.create()).register(fresh.door.challenge, twist));
      refusedAtDoor(fresh.conn.take(), fresh.conn, why);
    }
    // the app proves it holds the key it brings: signed by another, or for another relay, it is not taken
    const stranger = await DoorKeyPair.p256();
    for (const [why, twist] of [["signed by another key", { signer: stranger }], ["another relay's name", { rp: "evil.example" }], ["another challenge", { challenge: "B".repeat(43) }], ["malformed DER", { signature: (sig: Uint8Array) => sig.subarray(1) }]] as [string, Twist][]) {
      const fresh = await newcomer(w, "198.51.100.22");
      await answer(w, fresh.sock, await (await AppKey.create()).register(fresh.door.challenge, twist));
      refusedAtDoor(fresh.conn.take(), fresh.conn, why);
    }
    // an entry signature where a registration is due
    const fresh = await newcomer(w, "198.51.100.23");
    const key = await AppKey.create();
    const entering = (await key.assert(fresh.door.challenge)) as { assert: Record<string, string> };
    await answer(w, fresh.sock, { register: { kind: "app", id: key.id, spki: key.pair.spki, sig: entering.assert.sig } });
    refusedAtDoor(fresh.conn.take(), fresh.conn, "an assert signature as a register");
    assert.equal(w.db.all("SELECT id FROM door_keys").length, 0);
  });

  test("two tabs of a new phone: the first to register wins, and the other comes in with that key", async () => {
    const w = await world();
    const key = await WebAuthnKey.create();
    const fresh = await newcomer(w);
    const second = knock(w, fresh.p, { pair: true });
    assert.equal(second.first.may_register, true);
    await answer(w, fresh.sock, await key.register(fresh.door.challenge));
    assert.deepEqual(fresh.conn.take().map((f) => f.t), ["welcome"]);
    await answer(w, second.sock, await (await WebAuthnKey.create()).register(second.first.challenge));
    refusedAtDoor(second.conn.take(), second.conn, "a second registration");
    assert.equal(w.db.all("SELECT id FROM door_keys").length, 1);
    assert.equal((await comeBack(w, fresh.p, key)).frames[0].t, "welcome");
  });
});

describe("door: a device's key and passes die with it", () => {
  test("removed by the computer: nothing of its door is left, and coming back means pairing again", async () => {
    const w = await world();
    const key = await WebAuthnKey.create();
    const stays = await registered(w, await WebAuthnKey.create());
    const { p, pass } = await registered(w, key);
    const atDoor = knock(w, p); // one of its sockets is standing at the door
    assert.equal(atDoor.first.t, "door");

    w.devices = w.devices.filter((d) => d !== p);
    declare(w);
    assert.deepEqual(atDoor.conn.take().map((f) => [f.t, f.code]), [["error", "unauthorized"]]);
    assert.ok(atDoor.conn.closed);
    assert.equal(w.db.all("SELECT id FROM door_keys WHERE dev = ?", p.id).length, 0);
    assert.equal(w.db.all("SELECT hash FROM passes WHERE dev = ?", p.id).length, 0);
    assert.equal(w.db.all("SELECT id FROM door_keys WHERE dev = ?", stays.p.id).length, 1);
    assert.equal(knock(w, stays.p, { pass: stays.pass }).first.t, "welcome");
    assert.equal(w.relay.authSession(`${p.id}.${p.a}.${pass}`, "198.51.100.30"), "unauthorized");

    // declared again with the same A (a mistake, or somebody with the computer's token): no key, no pass, no way to bring one
    w.devices.push(p);
    declare(w);
    assert.equal(w.relay.authSession(`${p.id}.${p.a}.${pass}`, ADDR), "door");
    const back = knock(w, p, { pass });
    assert.deepEqual([back.first.t, back.first.registered, back.first.may_register], ["door", [], false]);
    await answer(w, back.sock, await key.assert(back.first.challenge));
    refusedAtDoor(back.conn.take(), back.conn, "the key of a removed device");
  });

  test("another credential under the same id is another phone: the old key and passes are not its", async () => {
    const w = await world();
    const key = await WebAuthnKey.create();
    const { p, pass } = await registered(w, key);
    const other = await phone(p.id, "Z");
    w.devices = w.devices.map((d) => (d === p ? other : d));
    declare(w);
    assert.equal(w.db.all("SELECT id FROM door_keys").length, 0);
    assert.equal(w.db.all("SELECT hash FROM passes").length, 0);
    const { first } = knock(w, other, { pass });
    assert.deepEqual([first.t, first.registered, first.may_register], ["door", [], false]);
  });

  test("a rotation closes the sockets at the door too, and leaves keys and passes alone", async () => {
    const w = await world();
    const key = await WebAuthnKey.create();
    const { p, pass } = await registered(w, key);
    const atDoor = knock(w, p);
    const inside = knock(w, p, { pass });
    assert.equal(inside.first.t, "welcome");
    const done = w.relay.declareDevices({ v: 2, pc: PC, kid: "0badc0de", devices: w.devices.map((d) => ({ id: d.id, auth: d.hash, name: "Teléfono de prueba", wrap: d.wrap })), pairings: [] });
    assert.equal(done.ok, true);
    assert.deepEqual(atDoor.conn.closed, { code: 4001, reason: "rotation" });
    assert.deepEqual(inside.conn.closed, { code: 4001, reason: "rotation" });
    assert.deepEqual(atDoor.conn.take(), []);
    const back = knock(w, p, { pass });
    assert.equal(back.first.t, "welcome"); // the pass is about the door, not about the key of the house
    assert.equal(back.first.key.kid, "0badc0de");
    assert.equal((await comeBack(w, p, key)).frames[0].t, "welcome");
  });
});

describe("door: who insists", () => {
  const failOnce = async (w: World, p: Phone, key: AnyKey, addr = ADDR): Promise<Frame[]> => (await comeBack(w, p, key, { flags: 0x01 }, addr)).frames;

  test("five failed proofs lock that device's door for a quarter of an hour, and an hour the next time", async () => {
    const w = await world();
    const key = await WebAuthnKey.create();
    const { p, pass } = await registered(w, key);
    const neighbour = await registered(w, await WebAuthnKey.create());
    for (let i = 0; i < 4; i++) assert.equal((await failOnce(w, p, key))[0].code, "door");
    const fifth = await failOnce(w, p, key);
    assert.match(fifth[0].text, /bloqueada/); // the proof that locks it says so
    assert.ok(w.log.some((line) => line.includes("bloqueada")));

    // locked: no challenge is given, whatever the proof would have been
    const locked = knock(w, p);
    assert.deepEqual([locked.first.t, locked.first.code], ["error", "door"]);
    assert.match(locked.first.text, /15 min/);
    assert.deepEqual(locked.conn.closed, { code: 1008, reason: "door" });
    // it is that device's door: the phone next to it, at the same address, is not concerned
    assert.equal(knock(w, neighbour.p).first.t, "door");
    // and a pass earned before still opens: the lock is on proving, not on having proved
    assert.equal(knock(w, p, { pass }).first.t, "welcome");
    assert.equal((w.relay.authSession(`${p.id}.${p.a}.${pass}`, ADDR) as { device: Device }).device.id, p.id);

    w.clock.advance(14 * 60_000 + 59_000);
    assert.equal(knock(w, p).first.t, "error");
    w.clock.advance(1_000);
    assert.equal(knock(w, p).first.t, "door");

    // five more the same day: an hour
    for (let i = 0; i < 5; i++) await failOnce(w, p, key);
    assert.match(knock(w, p).first.text, /60 min/);
    w.clock.advance(59 * 60_000);
    assert.equal(knock(w, p).first.t, "error");
    w.clock.advance(60_000);
    assert.equal((await comeBack(w, p, key)).frames[0].t, "welcome"); // the owner, at last
    // and again an hour, as long as it is within a day of the last lock
    for (let i = 0; i < 5; i++) await failOnce(w, p, key);
    assert.match(knock(w, p).first.text, /60 min/);
    // a day of quiet later, it is a quarter of an hour again
    w.clock.advance(25 * 3_600_000);
    w.relay.sweep();
    for (let i = 0; i < 5; i++) await failOnce(w, p, key);
    assert.match(knock(w, p).first.text, /15 min/);
  });

  test("a good proof puts the count back to zero", async () => {
    const w = await world();
    const key = await WebAuthnKey.create();
    const { p } = await registered(w, key);
    for (let round = 0; round < 3; round++) {
      for (let i = 0; i < 4; i++) await failOnce(w, p, key, "198.51.100.40");
      assert.equal((await comeBack(w, p, key)).frames[0].t, "welcome");
    }
    assert.equal(knock(w, p).first.t, "door");
  });

  test("failed proofs count against the address too, without locking out who is honest there", async () => {
    const w = await world();
    const key = await WebAuthnKey.create();
    const one = await registered(w, key);
    const two = await registered(w, key);
    const honest = await registered(w, await WebAuthnKey.create());
    // whoever copied two profiles hammers both doors from one address: ten failed attempts
    for (let i = 0; i < 5; i++) {
      await failOnce(w, one.p, key);
      await failOnce(w, two.p, key);
    }
    // from there, somebody without a credential now waits...
    assert.equal(knock(w, { id: honest.p.id, a: "z".repeat(43) }).first.code, "busy");
    assert.deepEqual(w.relay.authPhone(`${honest.p.id}.${"z".repeat(43)}`, ADDR), { limited: 60 });
    // ...and the honest phone of the same house walks in, with its pass or through its door
    assert.equal(knock(w, honest.p, { pass: honest.pass }).first.t, "welcome");
    assert.equal(knock(w, honest.p).first.t, "door");
    assert.equal(w.relay.authPc(`Bearer ${TOKEN}`, ADDR), "ok");
  });
});
