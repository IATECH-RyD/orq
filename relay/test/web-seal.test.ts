// The phone client's side of the end-to-end sealing (relay/web/keys.js, seal.js), checked against the
// known answers the PC's implementation wrote (docs/protocolo-rc-vectores.json). If the two ever
// disagree, the phone would show nothing: this is the test that says so first.

import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

// @ts-ignore: plain JS modules of the web client
import * as keys from "../web/keys.js";
// @ts-ignore
import * as seal from "../web/seal.js";

const V = JSON.parse(readFileSync(fileURLToPath(new URL("../../docs/protocolo-rc-vectores.json", import.meta.url)), "utf8"));
const unhex = (text: string) => Uint8Array.from(text.match(/../g) ?? [], (b: string) => parseInt(b, 16));
const stream = (bytes: Uint8Array, step = 70_000) =>
  new ReadableStream({
    start(controller) {
      for (let at = 0; at < bytes.length; at += step) controller.enqueue(bytes.slice(at, at + step));
      controller.close();
    },
  });

async function paired() {
  const derived = await keys.derive(keys.b64urlToBytes(V.pairing.secret));
  const opened = await seal.openWrap(derived.seal, V.pairing.dev, { pc: V.pairing.pc, kid: V.house.kid, wrap: V.house.wrap.sealed });
  return { derived, house: seal.house(opened) };
}

test("from the pairing secret, the same credential, signature and sealed order as the PC", async () => {
  const { derived } = await paired();
  assert.equal(derived.auth, V.pairing.A);
  assert.equal(derived.key.extractable, false);
  assert.equal(derived.seal.extractable, false);
  const body = await seal.closeOrder(derived.seal, V.pairing.sid, V.pairing.dev, V.order.n, V.order.clear, unhex(V.order.nonce_hex));
  assert.equal(body, V.order.body);
  assert.equal(await keys.sign(derived.key, V.pairing.sid, V.pairing.dev, V.order.n, body), V.order.sig);
  // and an order closed here with a nonce of its own opens with the same key and context
  const mine = await seal.closeOrder(derived.seal, V.pairing.sid, V.pairing.dev, V.order.n, V.order.clear);
  assert.notEqual(mine, V.order.body);
  const back = await seal.open(derived.seal, mine, V.order.aad);
  assert.equal(new TextDecoder().decode(back.bytes), V.order.clear);
});

test("the house key opens the PC's envelopes, and nothing else does", async () => {
  const { derived, house } = await paired();
  assert.equal(house.kid, V.house.kid);
  for (const item of V.boot.envelopes) {
    const got = await house.envelope(V.pairing.sid, item.envelope);
    assert.deepEqual(got.message, item.clear);
    assert.equal(got.counter, item.counter);
    assert.equal(got.k, V.boot.k);
  }
  const first = V.boot.envelopes[0].envelope;
  await assert.rejects(house.envelope("otra-sesion-1234", first), seal.SealError);
  await assert.rejects(house.envelope(V.pairing.sid, { ...first, k: "00000000." + V.boot.id }), seal.SealError);
  await assert.rejects(house.envelope(V.pairing.sid, { ...first, c: first.c.slice(0, 40) + (first.c[40] === "A" ? "B" : "A") + first.c.slice(41) }), seal.SealError);
  assert.equal(house.mine(first), true);
  assert.equal(house.mine({ k: "00000000.0000000000000000" }), false);
  // a wrap made for another phone does not open with this phone's key
  await assert.rejects(seal.openWrap(derived.seal, "000000000000", { pc: V.pairing.pc, kid: V.house.kid, wrap: V.house.wrap.sealed }), seal.SealError);
  // `home` is false unless the card says so (the session of orq rc home)
  assert.deepEqual(await house.card(V.pairing.sid, V.card.sealed), { home: false, ...JSON.parse(V.card.clear) });
});

test("a sealed delivery opens piece by piece as it downloads; a cut one opens nothing", async () => {
  const { house } = await paired();
  for (const item of V.files) {
    const parts = await house.file(stream(keys.b64urlToBytes(item.sealed_b64u), 7));
    const clear = new Uint8Array(await new Blob(parts).arrayBuffer());
    assert.deepEqual(clear, keys.b64urlToBytes(item.clear_b64u));
  }
  const sealed = keys.b64urlToBytes(V.files[1].sealed_b64u);
  await assert.rejects(house.file(stream(sealed.slice(0, sealed.length - 1))), seal.SealError);
  await assert.rejects(house.file(stream(sealed.slice(0, 22))), seal.SealError);
  await assert.rejects(house.file(stream(new TextEncoder().encode("esto no es una entrega de orq, es otra cosa"))), seal.SealError);
});

// A second, independent writer of the sealed-file format (protocol §6), with Node's own cipher: it gives
// the PC's known answers byte for byte, so what it writes for a big file is what the PC would write.
import { createCipheriv, createHmac, randomBytes } from "node:crypto";

function sealFile(mk: Uint8Array, clear: Uint8Array, salt: Uint8Array): Uint8Array {
  const CHUNK = 1024 * 1024;
  const key = createHmac("sha256", mk).update("orq-rc-2 file\n" + Buffer.from(salt).toString("hex")).digest();
  const out: Uint8Array[] = [new TextEncoder().encode("ORQF2\n"), salt];
  const pieces = Math.max(1, Math.ceil(clear.length / CHUNK));
  for (let index = 0; index < pieces; index++) {
    const iv = Buffer.alloc(12);
    iv.writeUInt32BE(index === pieces - 1 ? 1 : 0, 0);
    iv.writeBigUInt64BE(BigInt(index), 4);
    const cipher = createCipheriv("aes-256-gcm", key, iv);
    cipher.setAAD(Buffer.from("orq-rc-2 file"));
    out.push(cipher.update(clear.subarray(index * CHUNK, (index + 1) * CHUNK)), cipher.final(), cipher.getAuthTag());
  }
  return new Uint8Array(Buffer.concat(out));
}

test("a delivery of several pieces: every size around a piece's edge, and pieces swapped or dropped", async () => {
  const { house } = await paired();
  const mk = unhex(V.house.MK_hex);
  for (const item of V.files) {
    assert.deepEqual(sealFile(mk, keys.b64urlToBytes(item.clear_b64u), unhex(item.salt_hex)), keys.b64urlToBytes(item.sealed_b64u));
  }
  const M = 1024 * 1024;
  for (const size of [M - 1, M, M + 1, 2 * M, 2 * M + 4321]) {
    const clear = new Uint8Array(randomBytes(size));
    const parts = await house.file(stream(sealFile(mk, clear, new Uint8Array(randomBytes(16))), 300_000));
    const back = new Uint8Array(await new Blob(parts).arrayBuffer());
    assert.equal(back.length, size);
    assert.ok(Buffer.from(back).equals(Buffer.from(clear)), "size " + size);
  }
  const sealed = sealFile(mk, new Uint8Array(randomBytes(2 * M + 10)), new Uint8Array(randomBytes(16)));
  const head = 22;
  const piece = M + 16;
  const swapped = new Uint8Array(sealed);
  swapped.set(sealed.subarray(head + piece, head + 2 * piece), head);
  swapped.set(sealed.subarray(head, head + piece), head + piece);
  await assert.rejects(house.file(stream(swapped, 500_000)), seal.SealError);
  // dropping the last piece leaves a file whose last piece does not say it is the last
  await assert.rejects(house.file(stream(sealed.slice(0, head + 2 * piece), 500_000)), seal.SealError);
  await assert.rejects(house.file(stream(sealed, 500_000), M), seal.SealError);      // over the limit asked for
});
