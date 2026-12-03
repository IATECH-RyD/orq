import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readdir, readFile, rm, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { AppStore, assetLinks, fingerprint, parseAppMeta } from "../src/apk.ts";
import type { AppMeta } from "../src/apk.ts";
import { getMeta, openDb } from "../src/store.ts";
import type { Db } from "../src/store.ts";
import { describe, tempDir, test } from "./harness.ts";

const CERT = "ab".repeat(32);
const PACKAGE = "tech.novaia.orq";

/** Something that starts as an APK does (it is a ZIP), with `fill` after it so that two differ. */
function fakeApk(bytes = 2000, fill = 1): Uint8Array {
  const apk = new Uint8Array(bytes).fill(fill);
  apk.set([0x50, 0x4b, 0x03, 0x04], 0);
  return apk;
}

const sha256 = (bytes: Uint8Array): string => createHash("sha256").update(bytes).digest("hex");

function body(bytes: Uint8Array, piece = 700): ReadableStream<Uint8Array> {
  let at = 0;
  return new ReadableStream<Uint8Array>({
    pull(controller) {
      if (at >= bytes.length) return controller.close();
      controller.enqueue(bytes.subarray(at, at + piece));
      at += piece;
    },
  });
}

const meta = (apk: Uint8Array, code: number, name = `0.${code}.0`): AppMeta => ({ code, name, package: PACKAGE, cert: CERT, sha256: sha256(apk) });

async function store(): Promise<{ apps: AppStore; db: Db; dir: string; clock: { ms: number }; log: string[]; done: () => Promise<void> }> {
  const dir = await tempDir();
  const db = await openDb(":memory:");
  const clock = { ms: 1_764_300_000_000 };
  const log: string[] = [];
  const apps = new AppStore(join(dir.path, "app"), db, () => clock.ms, (line) => log.push(line));
  await apps.init();
  return {
    apps, db, dir: join(dir.path, "app"), clock, log,
    done: async () => {
      db.close();
      await dir.remove();
    },
  };
}

describe("app: what the computer says about it", () => {
  const query = (fields: Record<string, string>): URLSearchParams => new URLSearchParams(fields);
  const good = { code: "3", name: "0.3.0", package: PACKAGE, cert: CERT, sha256: "cd".repeat(32) };

  test("code, name, package, certificate and hash, each as it must be", () => {
    assert.deepEqual(parseAppMeta(query(good)), { code: 3, name: "0.3.0", package: PACKAGE, cert: CERT, sha256: "cd".repeat(32) });
    // hexadecimal in capitals is the same value: kept in lower case
    assert.equal(parseAppMeta(query({ ...good, cert: CERT.toUpperCase(), sha256: "CD".repeat(32) }))?.cert, CERT);
    assert.equal(parseAppMeta(query({ ...good, code: "2147483647", name: "1.0.0-beta.2+7" }))?.code, 2147483647);
    assert.equal(parseAppMeta(query({ ...good, package: "com.Example.app_2" }))?.package, "com.Example.app_2");
  });

  test("anything else is refused", () => {
    const wrong: Record<string, string>[] = [
      { ...good, code: "0" }, { ...good, code: "-1" }, { ...good, code: "3.5" }, { ...good, code: "03" }, { ...good, code: "tres" }, { ...good, code: "2147483648" }, { ...good, code: "" },
      { ...good, name: "" }, { ...good, name: "../../etc" }, { ...good, name: '0.3.0"; filename="x' }, { ...good, name: "0.3.0\r\nSet-Cookie: x=1" }, { ...good, name: "x".repeat(33) }, { ...good, name: "0 3 0" },
      { ...good, package: "orq" }, { ...good, package: "tech..orq" }, { ...good, package: "tech.novaia.orq;rm" }, { ...good, package: "1tech.novaia" }, { ...good, package: "tech.novaia." },
      { ...good, package: 'tech.novaia.orq","x":"y' }, { ...good, package: `a.${"b".repeat(200)}` },
      { ...good, cert: "ab".repeat(31) }, { ...good, cert: "zz".repeat(32) }, { ...good, cert: "AB:".repeat(32).slice(0, -1) }, { ...good, cert: "" },
      { ...good, sha256: "cd".repeat(33) }, { ...good, sha256: "" },
    ];
    for (const fields of wrong) assert.equal(parseAppMeta(query(fields)), null, JSON.stringify(fields).slice(0, 100));
    for (const missing of ["code", "name", "package", "cert", "sha256"]) {
      const fields: Record<string, string> = { ...good };
      delete fields[missing];
      assert.equal(parseAppMeta(query(fields)), null, missing);
    }
  });

  test("the certificate as Android writes it, and the links file", () => {
    assert.equal(fingerprint("00ff1a" + "b2".repeat(29)), `00:FF:1A:${new Array(29).fill("B2").join(":")}`);
    assert.equal(fingerprint(CERT).length, 95);
    assert.deepEqual(assetLinks({ code: 3, name: "0.3.0", package: PACKAGE, cert: CERT, sha256: "cd".repeat(32), bytes: 1, at: 1 }), [{
      relation: ["delegate_permission/common.handle_all_urls"],
      target: { namespace: "android_app", package_name: PACKAGE, sha256_cert_fingerprints: [new Array(32).fill("AB").join(":")] },
    }]);
  });
});

describe("app: the file the relay hands out", () => {
  test("nothing is published until the computer publishes", async () => {
    const s = await store();
    try {
      assert.equal(s.apps.current(), null);
      assert.equal(s.apps.path(), null);
      assert.equal(s.apps.accepts(1), true);
    } finally {
      await s.done();
    }
  });

  test("an upload whose hash is the announced one becomes the published app", async () => {
    const s = await store();
    try {
      const apk = fakeApk(5000);
      const done = await s.apps.publish(meta(apk, 3), body(apk));
      const info = { code: 3, name: "0.3.0", package: PACKAGE, cert: CERT, sha256: sha256(apk), bytes: 5000, at: 1_764_300_000 };
      assert.deepEqual(done, { ok: true, info });
      assert.deepEqual(s.apps.current(), info);
      assert.deepEqual(new Uint8Array(await readFile(s.apps.path() as string)), apk);
      assert.deepEqual(await readdir(s.dir), [`${sha256(apk)}.apk`]); // one file, and no partial one
      assert.deepEqual(JSON.parse(getMeta(s.db, "app") ?? "null"), info);
    } finally {
      await s.done();
    }
  });

  test("an upload that is not what was announced, not an APK, or too large, changes nothing", async () => {
    const s = await store();
    try {
      const apk = fakeApk(5000);
      await s.apps.publish(meta(apk, 3), body(apk));
      const before = s.apps.current();

      const other = fakeApk(5000, 2);
      assert.deepEqual(await s.apps.publish({ ...meta(other, 4), sha256: sha256(apk) }, body(other)), { ok: false, reason: "sha256" });
      assert.deepEqual(await s.apps.publish(meta(other, 4), body(other.subarray(0, 4999))), { ok: false, reason: "sha256" }); // cut short
      const page = new TextEncoder().encode("<html>no soy un APK</html>");
      assert.deepEqual(await s.apps.publish(meta(page, 4), body(page)), { ok: false, reason: "not_apk" });
      assert.deepEqual(await s.apps.publish(meta(new Uint8Array(0), 4), null), { ok: false, reason: "not_apk" });
      assert.deepEqual(await s.apps.publish(meta(new Uint8Array([0x50, 0x4b]), 4), body(new Uint8Array([0x50, 0x4b]))), { ok: false, reason: "not_apk" });

      let asked = 0;
      let cancelled = false;
      const endless = new ReadableStream<Uint8Array>({
        pull(controller) {
          asked += 1;
          controller.enqueue(fakeApk(400));
        },
        cancel() {
          cancelled = true;
        },
      });
      assert.deepEqual(await s.apps.publish(meta(other, 4), endless, 1000), { ok: false, reason: "too_large" });
      assert.equal(cancelled, true);
      assert.ok(asked <= 4, `asked ${asked} times`);

      let sent = false;
      const broken = new ReadableStream<Uint8Array>({
        pull(controller) {
          if (sent) controller.error(new Error("se cortó"));
          else controller.enqueue(fakeApk(100));
          sent = true;
        },
      });
      assert.deepEqual(await s.apps.publish(meta(other, 4), broken), { ok: false, reason: "failed" });

      assert.deepEqual(s.apps.current(), before);
      assert.deepEqual(await readdir(s.dir), [`${sha256(apk)}.apk`]);
      assert.deepEqual(new Uint8Array(await readFile(s.apps.path() as string)), apk);
    } finally {
      await s.done();
    }
  });

  test("the version never goes down: a newer or equal code replaces, an older one is refused unread", async () => {
    const s = await store();
    try {
      const three = fakeApk(3000, 3);
      const four = fakeApk(4000, 4);
      const two = fakeApk(2000, 2);
      await s.apps.publish(meta(three, 3), body(three));
      s.clock.ms += 60_000;

      let read = false;
      const unread = new ReadableStream<Uint8Array>(
        {
          pull(controller) {
            read = true;
            controller.enqueue(two);
            controller.close();
          },
        },
        new CountQueuingStrategy({ highWaterMark: 0 }), // nothing is produced until somebody asks for it
      );
      assert.equal(s.apps.accepts(2), false);
      assert.deepEqual(await s.apps.publish(meta(two, 2), unread), { ok: false, reason: "downgrade" });
      assert.equal(read, false);
      assert.equal(s.apps.current()?.code, 3);

      // the same code again (a rebuild): it replaces
      const rebuilt = fakeApk(3100, 5);
      assert.equal((await s.apps.publish(meta(rebuilt, 3, "0.3.1"), body(rebuilt))).ok, true);
      assert.deepEqual([s.apps.current()?.name, s.apps.current()?.bytes, s.apps.current()?.at], ["0.3.1", 3100, 1_764_300_060]);
      assert.deepEqual(await readdir(s.dir), [`${sha256(rebuilt)}.apk`]); // the old file is gone

      assert.equal((await s.apps.publish(meta(four, 4), body(four))).ok, true);
      assert.equal(s.apps.current()?.code, 4);
      assert.deepEqual(await s.apps.publish(meta(three, 3), body(three)), { ok: false, reason: "downgrade" });
      assert.deepEqual(new Uint8Array(await readFile(s.apps.path() as string)), four);
    } finally {
      await s.done();
    }
  });

  test("two uploads at once take their turn: the older code loses whichever arrives first", async () => {
    const s = await store();
    try {
      const five = fakeApk(3000, 5);
      const four = fakeApk(3000, 4);
      const [a, b] = await Promise.all([s.apps.publish(meta(five, 5), body(five)), s.apps.publish(meta(four, 4), body(four))]);
      assert.equal(a.ok, true);
      assert.deepEqual(b, { ok: false, reason: "downgrade" });
      assert.equal(s.apps.current()?.code, 5);
      assert.deepEqual(await readdir(s.dir), [`${sha256(five)}.apk`]);
    } finally {
      await s.done();
    }
  });

  test("it is there after a restart; a record without its file, or a file without its record, is not", async () => {
    const dir = await tempDir();
    const db = await openDb(":memory:");
    try {
      const root = join(dir.path, "app");
      const first = new AppStore(root, db, () => 1000);
      await first.init();
      const apk = fakeApk(3000);
      await first.publish(meta(apk, 3), body(apk));
      await writeFile(join(root, "subida.part-0011223344ff"), "media subida");
      await writeFile(join(root, `${"e".repeat(64)}.apk`), "un APK que nadie publicó");

      const second = new AppStore(root, db, () => 2000);
      await second.init();
      assert.equal(second.current()?.code, 3);
      assert.deepEqual(await readdir(root), [`${sha256(apk)}.apk`]);

      // the file is lost (a disk restored without it): the record is not believed
      await rm(join(root, `${sha256(apk)}.apk`));
      const log: string[] = [];
      const third = new AppStore(root, db, () => 3000, (line) => log.push(line));
      await third.init();
      assert.equal(third.current(), null);
      assert.equal(getMeta(db, "app"), null);
      assert.equal(log.length, 1);
      assert.equal(third.accepts(1), true); // and anything can be published again

      // a file of another size under the recorded name is not it either
      await third.publish(meta(apk, 3), body(apk));
      await writeFile(join(root, `${sha256(apk)}.apk`), "truncado");
      const fourth = new AppStore(root, db, () => 4000);
      await fourth.init();
      assert.equal(fourth.current(), null);
      assert.deepEqual(await readdir(root), []);
    } finally {
      db.close();
      await dir.remove();
    }
  });
});
