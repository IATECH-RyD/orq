import assert from "node:assert/strict";
import { readdir, readFile, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { Relay } from "../src/core.ts";
import type { Conn, Sock } from "../src/core.ts";
import { openDb } from "../src/store.ts";
import { magicPacket, privateIPv4, requestWake, sweepWakes, wakeTarget } from "../src/wake.ts";
import type { WakeTarget } from "../src/wake.ts";
import { describe, FakeClock, phone, tempDir, test, VECTORS } from "./harness.ts";

const TOKEN = "el-token-del-ordenador-0123456789";
const PC = "9f2c41aa07b3";
const SID = `${PC}-5e1d0c77`;
const OTHER_PC = "0123456789ab";
const MAC = "02005e100001";

type Frame = Record<string, any>;

class FakeConn implements Conn {
  frames: Frame[] = [];
  send(text: string): void {
    this.frames.push(JSON.parse(text));
  }
  close(): void {}
  last(t: string): Frame | undefined {
    return [...this.frames].reverse().find((f) => f.t === t);
  }
}

async function world(wakes: boolean) {
  const clock = new FakeClock();
  const asked: { pc: string; target: WakeTarget }[] = [];
  const relay = new Relay({
    db: await openDb(":memory:"), token: TOKEN, clock, voice: false, pushKey: "K", door: null,
    wake: wakes ? async (pc, target) => (asked.push({ pc, target }), true) : null,
  });
  const p = await phone("aaaaaaaaaaaa");
  relay.declareDevices({ v: 2, pc: PC, kid: VECTORS.kid, devices: [{ id: p.id, auth: p.hash, name: "Teléfono de prueba", wrap: p.wrap }], pairings: [] });
  const conn = new FakeConn();
  const sock: Sock = relay.connect(conn, "203.0.113.7");
  await relay.receive(sock, JSON.stringify({ t: "hello", v: 2, dev: p.id, auth: p.a }));
  const open = (wake?: unknown) => relay.open({ v: 2, pc: PC, sid: SID, kid: VECTORS.kid, card: VECTORS.card, ...(wake === undefined ? {} : { wake }) });
  const ask = async (n: number) => {
    await relay.receive(sock, JSON.stringify({ t: "wake", n }));
    return conn.last("woke");
  };
  return { clock, relay, conn, open, ask, asked };
}

describe("wake: what the computer says about itself", () => {
  test("a MAC of one machine and a private broadcast, nothing else", () => {
    assert.deepEqual(wakeTarget({ mac: "02-00-5E-10-00-01", to: "192.168.1.255" }), { mac: MAC, to: "192.168.1.255" });
    assert.deepEqual(wakeTarget({ mac: "02:00:5e:10:00:01", to: "255.255.255.255" }), { mac: MAC, to: "255.255.255.255" });
    assert.equal(wakeTarget({ mac: "010203040506", to: "192.168.1.255" }), null); // a group address
    assert.equal(wakeTarget({ mac: "000000000000", to: "192.168.1.255" }), null);
    assert.equal(wakeTarget({ mac: MAC, to: "8.8.8.8" }), null);
    assert.equal(wakeTarget({ mac: MAC, to: "192.168.1.0255" }), null);
    assert.equal(wakeTarget({ mac: MAC + "00", to: "10.0.0.255" }), null);
    assert.equal(wakeTarget("x"), null);
    assert.ok(privateIPv4("172.31.255.255") && !privateIPv4("172.32.0.255") && privateIPv4("10.255.255.255"));
  });

  test("the magic packet is six 0xff and the MAC sixteen times", () => {
    const packet = magicPacket(MAC);
    assert.equal(packet.length, 102);
    assert.deepEqual([...packet.slice(0, 6)], [255, 255, 255, 255, 255, 255]);
    assert.deepEqual([...packet.slice(96)], [0x02, 0x00, 0x5e, 0x10, 0x00, 0x01]);
  });
});

describe("wake: the relay", () => {
  test("phones are told the computer can be switched on once it says how", async () => {
    const w = await world(true);
    assert.equal(w.conn.last("welcome")!.wake, false);
    w.open({ mac: MAC, to: "192.168.1.255" });
    assert.equal(w.conn.last("sessions")!.wake, true);
    // an older orq says nothing: what was known stays
    w.open();
    w.conn.frames = [];
    w.open(null);
    assert.equal(w.conn.last("sessions")!.wake, false);
  });

  test("while the computer is on it is not woken; once it is off, it is, and a second press is the same request", async () => {
    const w = await world(true);
    w.open({ mac: MAC, to: "192.168.1.255" });
    assert.deepEqual(await w.ask(1), { t: "woke", n: 1, ok: false, error: "El ordenador ya está encendido." });
    w.relay.close(SID);
    assert.deepEqual(await w.ask(2), { t: "woke", n: 2, ok: true });
    assert.deepEqual(w.asked, [{ pc: PC, target: { mac: MAC, to: "192.168.1.255" } }]);
    assert.equal((await w.ask(3))!.ok, true);
    assert.equal(w.asked.length, 1);
    w.clock.advance(21_000);
    await w.ask(4);
    assert.equal(w.asked.length, 2);
  });

  test("without the service, or without the computer's word, there is nothing to press", async () => {
    const off = await world(false);
    off.open({ mac: MAC, to: "192.168.1.255" });
    assert.equal(off.conn.last("sessions")?.wake ?? false, false);
    off.relay.close(SID);
    assert.equal((await off.ask(1))!.ok, false);
    const on = await world(true);
    on.open({ mac: "zz", to: "192.168.1.255" });   // not valid: ignored
    on.relay.close(SID);
    assert.equal((await on.ask(1))!.ok, false);
    assert.equal(on.asked.length, 0);
  });

  test("a phone only ever wakes its own computer", async () => {
    const w = await world(true);
    w.relay.open({ v: 2, pc: OTHER_PC, sid: `${OTHER_PC}-aaaa1111`, kid: VECTORS.kid, card: VECTORS.card, wake: { mac: MAC, to: "10.0.0.255" } });
    w.relay.close(`${OTHER_PC}-aaaa1111`);
    assert.equal((await w.ask(1))!.ok, false);
    assert.equal(w.asked.length, 0);
  });
});

describe("wake: the sender", () => {
  test("a fresh request is sent three times to its broadcast and to 255.255.255.255, and then it is gone", async () => {
    const dir = await tempDir();
    try {
      const now = 1_764_300_000_000;
      assert.ok(await requestWake(dir.path, PC, { mac: MAC, to: "192.168.1.255" }, now));
      const sent: string[] = [];
      const woke = await sweepWakes(dir.path, async (packet, to) => {
        assert.equal(packet.length, 102);
        sent.push(to);
      }, now + 1000, () => {});
      assert.deepEqual(woke, [MAC]);
      assert.equal(sent.length, 6);
      assert.deepEqual([...new Set(sent)].sort(), ["192.168.1.255", "255.255.255.255"]);
      assert.deepEqual(await readdir(dir.path), []);
    } finally {
      await dir.remove();
    }
  });

  test("an old request, or one that is not what the relay writes, is dropped without sending", async () => {
    const dir = await tempDir();
    try {
      const now = 1_764_300_000_000;
      await requestWake(dir.path, PC, { mac: MAC, to: "192.168.1.255" }, now - 3 * 60_000);
      await writeFile(join(dir.path, `${OTHER_PC}.json`), JSON.stringify({ mac: MAC, to: "8.8.8.8", at: now }));
      await writeFile(join(dir.path, "notes.txt"), "x");
      const sent: string[] = [];
      assert.deepEqual(await sweepWakes(dir.path, async (_p, to) => void sent.push(to), now, () => {}), []);
      assert.deepEqual(sent, []);
      assert.deepEqual(await readdir(dir.path), ["notes.txt"]);
      assert.equal(await readFile(join(dir.path, "notes.txt"), "utf8"), "x");
    } finally {
      await dir.remove();
    }
  });
});
