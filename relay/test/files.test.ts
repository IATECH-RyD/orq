import assert from "node:assert/strict";
import { mkdir, readdir, readFile, rm, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { FileCache, parseRange, readSlice, SEALED_MAGIC, SEALED_MIN, streamSlice } from "../src/files.ts";
import { openDb } from "../src/store.ts";
import type { Db } from "../src/store.ts";
import { describe, sealedFile, tempDir, test, VECTORS } from "./harness.ts";

const SID = "9f2c41aa07b3-5e1d0c77";
const KEY_A = "a".repeat(64);
const KEY_B = "b".repeat(64);
const KEY_C = "c".repeat(64);
/** What the mark, the salt and the last tag add to a delivery. */
const WRAPPING = 38;

/** A body that arrives in pieces, like an upload does. */
function chunks(...parts: Uint8Array[]): ReadableStream<Uint8Array> {
  let i = 0;
  return new ReadableStream<Uint8Array>({
    pull(controller) {
      if (i < parts.length) controller.enqueue(parts[i++]);
      else controller.close();
    },
  });
}

async function collect(stream: ReadableStream<Uint8Array>): Promise<Uint8Array> {
  const parts: Uint8Array[] = [];
  const reader = stream.getReader();
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    parts.push(value);
  }
  const whole = new Uint8Array(parts.reduce((sum, part) => sum + part.length, 0));
  let offset = 0;
  for (const part of parts) {
    whole.set(part, offset);
    offset += part.length;
  }
  return whole;
}

async function cache(cap: number): Promise<{ files: FileCache; db: Db; dir: string; clock: { ms: number }; done: () => Promise<void> }> {
  const dir = await tempDir();
  const db = await openDb(":memory:");
  const clock = { ms: 1_000_000 };
  const files = new FileCache(join(dir.path, "files"), db, cap, () => clock.ms);
  await files.init();
  return {
    files, db, dir: join(dir.path, "files"), clock,
    done: async () => {
      db.close();
      await dir.remove();
    },
  };
}

describe("files: ranges", () => {
  test("the three forms of one range", () => {
    assert.deepEqual(parseRange("bytes=0-99", 1000), { start: 0, end: 99 });
    assert.deepEqual(parseRange("bytes=500-", 1000), { start: 500, end: 999 });
    assert.deepEqual(parseRange("bytes=-100", 1000), { start: 900, end: 999 });
    assert.deepEqual(parseRange("bytes=0-", 1000), { start: 0, end: 999 });
    assert.deepEqual(parseRange(" bytes=5-5 ", 1000), { start: 5, end: 5 });
  });

  test("an end past the file is cut; a suffix longer than the file is the whole file", () => {
    assert.deepEqual(parseRange("bytes=900-5000", 1000), { start: 900, end: 999 });
    assert.deepEqual(parseRange("bytes=-5000", 1000), { start: 0, end: 999 });
  });

  test("a start past the end cannot be satisfied", () => {
    assert.equal(parseRange("bytes=1000-", 1000), "unsatisfiable");
    assert.equal(parseRange("bytes=2000-3000", 1000), "unsatisfiable");
    assert.equal(parseRange("bytes=-0", 1000), "unsatisfiable");
    assert.equal(parseRange("bytes=0-", 0), "unsatisfiable");
  });

  test("no header, several ranges or nonsense: the whole file", () => {
    assert.equal(parseRange(null, 1000), null);
    assert.equal(parseRange("bytes=0-10, 20-30", 1000), null);
    assert.equal(parseRange("bytes=10-5", 1000), null);
    assert.equal(parseRange("bytes=-", 1000), null);
    assert.equal(parseRange("items=0-10", 1000), null);
    assert.equal(parseRange("bytes=a-b", 1000), null);
  });
});

describe("files: the cache on disk", () => {
  test("an upload is written as it arrives and found afterwards: bytes, and nothing about them", async () => {
    const c = await cache(1_000_000);
    try {
      assert.equal(c.files.lookup(SID, KEY_A), null);
      const content = sealedFile(30);
      const stored = await c.files.put(SID, KEY_A, chunks(content.subarray(0, 3), content.subarray(3, 40), content.subarray(40)), 100);
      assert.deepEqual(stored, { ok: true, bytes: 30 + WRAPPING });
      assert.deepEqual(c.files.lookup(SID, KEY_A), { path: join(c.dir, SID, KEY_A), bytes: 30 + WRAPPING }); // no name, no type
      assert.deepEqual(new Uint8Array(await readFile(join(c.dir, SID, KEY_A))), content);
      assert.deepEqual(await readdir(join(c.dir, SID)), [KEY_A]); // no partial file left behind
      assert.deepEqual(Object.keys(c.db.get("SELECT * FROM files") ?? {}).sort(), ["bytes", "created", "key", "sid", "used"]);
    } finally {
      await c.done();
    }
  });

  test("the computer's own sealed files are taken as they are, the empty one too", async () => {
    const c = await cache(1_000_000);
    try {
      const empty = new Uint8Array(Buffer.from(VECTORS.fileEmpty, "base64url"));
      const short = new Uint8Array(Buffer.from(VECTORS.file, "base64url"));
      assert.equal(empty.length, SEALED_MIN);
      assert.deepEqual(empty.subarray(0, 6), SEALED_MAGIC);
      assert.deepEqual(await c.files.put(SID, KEY_A, chunks(empty), 1000), { ok: true, bytes: SEALED_MIN });
      assert.deepEqual(await c.files.put(SID, KEY_B, chunks(short), 1000), { ok: true, bytes: short.length });
      assert.deepEqual(new Uint8Array(await readFile(join(c.dir, SID, KEY_B))), short);
    } finally {
      await c.done();
    }
  });

  test("what does not start as an encrypted delivery never reaches the disk", async () => {
    const c = await cache(1_000_000);
    try {
      const text = new TextEncoder().encode("# Informe\n\nEsto lo podría leer cualquiera que abriese el disco del relé.\n");
      let asked = 0;
      const clear = new ReadableStream<Uint8Array>({
        pull(controller) {
          asked += 1;
          controller.enqueue(text);
        },
      });
      assert.deepEqual(await c.files.put(SID, KEY_A, clear, 1_000_000), { ok: false, reason: "not_sealed" });
      assert.ok(asked <= 2, `asked ${asked} times`); // noticed in its first bytes: the rest is not read
      const sealed = sealedFile(10);
      const wrong: [string, Uint8Array[]][] = [
        ["nothing", []],
        ["only the mark", [SEALED_MAGIC]],
        ["the mark and a salt, with no room for a tag", [sealed.subarray(0, 37)]],
        ["the mark of another version", [Uint8Array.from([...new TextEncoder().encode("ORQF1\n"), ...sealed.subarray(6)])]],
        ["the mark, after a byte", [Uint8Array.of(0), sealed]],
        ["a PNG", [Uint8Array.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, ...new Uint8Array(100)])]],
        ["a wrong mark that arrives byte by byte", [...new TextEncoder().encode("ORQF2 ")].map((byte) => Uint8Array.of(byte)).concat([sealed])],
      ];
      for (const [why, parts] of wrong) {
        assert.deepEqual(await c.files.put(SID, KEY_A, parts.length === 0 ? null : chunks(...parts), 1_000_000), { ok: false, reason: "not_sealed" }, why);
      }
      assert.equal(c.files.lookup(SID, KEY_A), null);
      assert.deepEqual(await readdir(join(c.dir, SID)), []);
      // the right mark arriving byte by byte is still the right mark
      assert.deepEqual(await c.files.put(SID, KEY_A, chunks(...[...sealed].map((byte) => Uint8Array.of(byte))), 1_000_000), { ok: true, bytes: sealed.length });
    } finally {
      await c.done();
    }
  });

  test("the limit is enforced while reading: the rest of the body is never asked for", async () => {
    const c = await cache(1_000_000);
    try {
      let asked = 0;
      let cancelled = false;
      const endless = new ReadableStream<Uint8Array>({
        pull(controller) {
          asked += 1;
          controller.enqueue(asked === 1 ? sealedFile(2) : new Uint8Array(40).fill(7));
        },
        cancel() {
          cancelled = true;
        },
      });
      const stored = await c.files.put(SID, KEY_A, endless, 100);
      assert.deepEqual(stored, { ok: false, reason: "too_large" });
      assert.equal(cancelled, true);
      assert.ok(asked <= 4, `asked ${asked} times`); // 3 chunks pass the limit; one more may be read ahead
      assert.equal(c.files.lookup(SID, KEY_A), null);
      assert.deepEqual(await readdir(join(c.dir, SID)), []);
    } finally {
      await c.done();
    }
  });

  test("exactly the limit is accepted", async () => {
    const c = await cache(1_000_000);
    try {
      assert.deepEqual(await c.files.put(SID, KEY_A, chunks(sealedFile(100 - WRAPPING)), 100), { ok: true, bytes: 100 });
      assert.deepEqual(await c.files.put(SID, KEY_B, chunks(sealedFile(101 - WRAPPING)), 100), { ok: false, reason: "too_large" });
    } finally {
      await c.done();
    }
  });

  test("an upload that breaks halfway leaves nothing", async () => {
    const c = await cache(1_000_000);
    try {
      let sent = false;
      const broken = new ReadableStream<Uint8Array>({
        pull(controller) {
          if (sent) controller.error(new Error("se cortó"));
          else controller.enqueue(sealedFile(10));
          sent = true;
        },
      });
      assert.deepEqual(await c.files.put(SID, KEY_A, broken, 100), { ok: false, reason: "failed" });
      assert.equal(c.files.lookup(SID, KEY_A), null);
      assert.deepEqual(await readdir(join(c.dir, SID)), []);
    } finally {
      await c.done();
    }
  });

  test("over the cap, the least recently used goes first; the one just stored never", async () => {
    const c = await cache(250);
    try {
      const hundred = (fill: number): ReadableStream<Uint8Array> => chunks(sealedFile(100 - WRAPPING, fill));
      await c.files.put(SID, KEY_A, hundred(1), 1000);
      c.clock.ms += 120_000;
      await c.files.put(SID, KEY_B, hundred(2), 1000);
      c.clock.ms += 120_000;
      assert.ok(c.files.lookup(SID, KEY_A)); // A is used again: now B is the oldest
      c.clock.ms += 120_000;
      await c.files.put(SID, KEY_C, hundred(3), 1000);
      assert.ok(c.files.lookup(SID, KEY_A));
      assert.equal(c.files.lookup(SID, KEY_B), null);
      assert.ok(c.files.lookup(SID, KEY_C));
      assert.deepEqual((await readdir(join(c.dir, SID))).sort(), [KEY_A, KEY_C]);
      assert.equal(c.files.total(), 200);

      // one file larger than the whole cap stays (it was just asked for) and everything else goes
      c.clock.ms += 120_000;
      await c.files.put(SID, KEY_B, chunks(sealedFile(400 - WRAPPING, 4)), 1000);
      assert.deepEqual(await readdir(join(c.dir, SID)), [KEY_B]);
      assert.equal(c.files.total(), 400);
    } finally {
      await c.done();
    }
  });

  test("uploading the same key again replaces the file", async () => {
    const c = await cache(1_000_000);
    try {
      await c.files.put(SID, KEY_A, chunks(sealedFile(10, 1)), 1000);
      await c.files.put(SID, KEY_A, chunks(sealedFile(5, 2)), 1000);
      assert.equal(c.files.lookup(SID, KEY_A)?.bytes, 5 + WRAPPING);
      assert.equal(c.files.total(), 5 + WRAPPING);
      assert.deepEqual(new Uint8Array(await readFile(join(c.dir, SID, KEY_A))), sealedFile(5, 2));
    } finally {
      await c.done();
    }
  });

  test("at start, cut uploads are swept and files that are gone are forgotten", async () => {
    const dir = await tempDir();
    const db = await openDb(":memory:");
    try {
      const root = join(dir.path, "files");
      const first = new FileCache(root, db, 1_000_000, () => 1);
      await first.init();
      await first.put(SID, KEY_A, chunks(sealedFile(10)), 1000);
      await first.put(SID, KEY_B, chunks(sealedFile(10)), 1000);
      await writeFile(join(root, SID, `${KEY_C}.part-0011223344ff`), "medio archivo");
      await writeFile(join(root, "suelto.txt"), "no es una carpeta");
      await rm(join(root, SID, KEY_B));

      const second = new FileCache(root, db, 1_000_000, () => 2);
      await second.init();
      assert.ok(second.lookup(SID, KEY_A));
      assert.equal(second.lookup(SID, KEY_B), null);
      assert.deepEqual(await readdir(join(root, SID)), [KEY_A]);
    } finally {
      db.close();
      await dir.remove();
    }
  });

  test("at start, what is on disk without being in the index is deleted: the clear deliveries of version 1", async () => {
    const dir = await tempDir();
    const db = await openDb(":memory:");
    try {
      const root = join(dir.path, "files");
      const old = "9f2c41aa07b3-viejo000";
      await mkdir(join(root, old), { recursive: true });
      await mkdir(join(root, SID), { recursive: true });
      await writeFile(join(root, old, KEY_A), "# Informe del ticket T-012, en claro");
      await writeFile(join(root, SID, KEY_B), "captura.png, en claro");
      const log: string[] = [];
      const files = new FileCache(root, db, 1_000_000, () => 1, (line) => log.push(line));
      await files.init();
      assert.deepEqual(await readdir(root), []); // the files, and the folders they emptied
      assert.ok(log.some((line) => line.includes("2 ")));

      // what the index knows stays, next to a stranger that goes
      await files.put(SID, KEY_A, chunks(sealedFile(10)), 1000);
      await writeFile(join(root, SID, KEY_C), "otro en claro");
      await new FileCache(root, db, 1_000_000, () => 2).init();
      assert.deepEqual(await readdir(join(root, SID)), [KEY_A]);
    } finally {
      db.close();
      await dir.remove();
    }
  });
});

describe("files: reading a part", () => {
  test("a slice in memory and the same slice as a stream", async () => {
    const dir = await tempDir();
    try {
      const path = join(dir.path, "datos.bin");
      const content = Uint8Array.from({ length: 700_000 }, (_, i) => i % 251);
      await writeFile(path, content);
      assert.deepEqual(await readSlice(path, 0, 9), content.subarray(0, 10));
      assert.deepEqual(await readSlice(path, 699_990, 699_999), content.subarray(699_990));
      assert.equal((await readSlice(path, 0, -1)).length, 0);
      assert.deepEqual(await collect(streamSlice(path, 5, 600_004)), content.subarray(5, 600_005)); // more than one chunk
      assert.deepEqual(await collect(streamSlice(path, 0, 699_999)), content);
      assert.deepEqual(await collect(streamSlice(path, 10, 10)), content.subarray(10, 11));
    } finally {
      await dir.remove();
    }
  });

  test("a stream that is abandoned lets go of the file", async () => {
    const dir = await tempDir();
    try {
      const path = join(dir.path, "datos.bin");
      await writeFile(path, new Uint8Array(600_000));
      const reader = streamSlice(path, 0, 599_999).getReader();
      await reader.read();
      await reader.cancel();
      await rm(path); // on Windows this fails while a handle is open
    } finally {
      await dir.remove();
    }
  });
});
