import assert from "node:assert/strict";
import { readdir, readFile } from "node:fs/promises";
import { join } from "node:path";
import { getMeta, openDb, SCHEMA_VERSION, setMeta } from "../src/store.ts";
import type { Db } from "../src/store.ts";
import { describe, tempDir, test, VECTORS } from "./harness.ts";

const DEVICE = "INSERT INTO devices (id, pc, auth, name, wrap, paired_at, paired, created) VALUES (?, ?, ?, ?, ?, NULL, NULL, ?)";

/** The schema of the protocol's version 1, as the relay created it then. */
const VERSION_1 = `
CREATE TABLE devices (id TEXT PRIMARY KEY, pc TEXT NOT NULL, auth TEXT NOT NULL, name TEXT NOT NULL, paired_at INTEGER, created INTEGER NOT NULL);
CREATE INDEX devices_pc ON devices (pc);
CREATE TABLE pairings (id TEXT PRIMARY KEY, pc TEXT NOT NULL, auth TEXT NOT NULL, expires INTEGER NOT NULL);
CREATE INDEX pairings_pc ON pairings (pc);
CREATE TABLE sessions (sid TEXT PRIMARY KEY, pc TEXT NOT NULL, name TEXT NOT NULL, project TEXT NOT NULL, since INTEGER NOT NULL, seen INTEGER NOT NULL, snapshot TEXT, snapshot_at INTEGER);
CREATE TABLE files (sid TEXT NOT NULL, key TEXT NOT NULL, name TEXT NOT NULL, type TEXT NOT NULL, bytes INTEGER NOT NULL, created INTEGER NOT NULL, used INTEGER NOT NULL, PRIMARY KEY (sid, key));
CREATE INDEX files_used ON files (used);
CREATE TABLE push (endpoint TEXT PRIMARY KEY, dev TEXT NOT NULL, p256dh TEXT NOT NULL, auth TEXT NOT NULL, created INTEGER NOT NULL);
CREATE INDEX push_dev ON push (dev);
CREATE TABLE notices (dev TEXT NOT NULL, sid TEXT NOT NULL, id TEXT NOT NULL, event TEXT NOT NULL, title TEXT NOT NULL, text TEXT NOT NULL, ticket TEXT NOT NULL, at INTEGER NOT NULL, delivered INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (dev, sid, id));
`;

const tables = (db: Db): string[] => db.all<{ name: string }>("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name").map((row) => row.name);
const columns = (db: Db, table: string): string[] => db.all<{ name: string }>(`PRAGMA table_info(${table})`).map((row) => row.name);

describe("store", () => {
  test("run, get and all, with parameters", async () => {
    const db = await openDb(":memory:");
    assert.equal(db.run(DEVICE, "a1", "pc", "h", "Teléfono de prueba", VECTORS.wrap, 5), 1);
    assert.deepEqual(db.get("SELECT id, name, wrap, paired_at, paired, created FROM devices WHERE id = ?", "a1"), { id: "a1", name: "Teléfono de prueba", wrap: VECTORS.wrap, paired_at: null, paired: null, created: 5 });
    assert.equal(db.get("SELECT id FROM devices WHERE id = ?", "nadie"), null);
    assert.deepEqual(db.all("SELECT id FROM devices WHERE pc = ?", "pc"), [{ id: "a1" }]);
    assert.equal(db.run("DELETE FROM devices WHERE id = ?", "nadie"), 0);
    db.close();
  });

  test("an insert that is ignored changes nothing, and says so", async () => {
    const db = await openDb(":memory:");
    const sql = "INSERT OR IGNORE INTO notices (dev, sid, id, k, c, at, delivered) VALUES (?, ?, ?, '', '', 1, 0)";
    assert.equal(db.run(sql, "d", "s", "n1"), 1);
    assert.equal(db.run(sql, "d", "s", "n1"), 0);
    db.close();
  });

  test("what is passed as a parameter is data, never SQL", async () => {
    const db = await openDb(":memory:");
    setMeta(db, "k", "v'); DROP TABLE meta; --");
    assert.equal(getMeta(db, "k"), "v'); DROP TABLE meta; --");
    db.close();
  });

  test("a transaction that throws leaves nothing behind", async () => {
    const db = await openDb(":memory:");
    assert.throws(() => db.tx(() => {
      setMeta(db, "a", "1");
      db.tx(() => setMeta(db, "b", "2")); // joins the outer one
      throw new Error("no");
    }), /no/);
    assert.equal(getMeta(db, "a"), null);
    assert.equal(getMeta(db, "b"), null);
    assert.equal(db.tx(() => {
      setMeta(db, "a", "1");
      return 7;
    }), 7);
    assert.equal(getMeta(db, "a"), "1");
    db.close();
  });

  test("what was written is there when the file is opened again", async () => {
    const dir = await tempDir();
    try {
      const path = join(dir.path, "relay.db");
      const first = await openDb(path);
      setMeta(first, "vapid", "clave");
      first.run(DEVICE, "a1b2c3d4e5f6", "9f2c41aa07b3", "h", "Teléfono de prueba", VECTORS.wrap, 5);
      first.close();
      const second = await openDb(path); // the schema is created only if missing, and nothing is migrated
      assert.equal(getMeta(second, "vapid"), "clave");
      assert.equal(second.all("SELECT id FROM devices").length, 1);
      assert.equal(second.get<{ user_version: number }>("PRAGMA user_version")?.user_version, SCHEMA_VERSION);
      second.close();
    } finally {
      await dir.remove();
    }
  });

  test("the schema has a place for everything version 2 keeps, and none for anything it could read", async () => {
    const db = await openDb(":memory:");
    assert.deepEqual(tables(db), ["devices", "door_keys", "files", "meta", "notices", "pairings", "passes", "pcs", "push", "sessions", "wakes"]);
    assert.deepEqual(columns(db, "sessions"), ["sid", "pc", "kid", "card", "since", "seen", "snapshot", "snapshot_at"]);
    assert.deepEqual(columns(db, "notices"), ["dev", "sid", "id", "k", "c", "at", "delivered"]);
    assert.deepEqual(columns(db, "files"), ["sid", "key", "bytes", "created", "used"]);
    assert.deepEqual(columns(db, "devices"), ["id", "pc", "auth", "name", "wrap", "paired_at", "paired", "created"]);
    assert.deepEqual(columns(db, "pairings"), ["id", "pc", "auth", "wrap", "expires"]);
    assert.deepEqual(columns(db, "door_keys"), ["dev", "id", "kind", "alg", "spki", "created", "used"]);
    assert.deepEqual(columns(db, "passes"), ["hash", "dev", "expires"]);
    db.close();
  });

  test("a database of version 1 loses what it held in the clear, down to the bytes of the file", async () => {
    const dir = await tempDir();
    try {
      const path = join(dir.path, "relay.db");
      // a relay of version 1, with a day's worth of things in it
      const old = await openDb(path);
      for (const table of tables(old)) if (table !== "meta") old.exec(`DROP TABLE ${table}`);
      old.exec(VERSION_1);
      old.exec("PRAGMA user_version = 0");
      setMeta(old, "vapid", "el-par-de-claves");
      const picture = JSON.stringify({ t: "snapshot", conversation: { events: new Array(400).fill({ kind: "text", summary: "FOTO-EN-CLARO: lo que dijo el Maestro" }) } });
      old.run("INSERT INTO devices (id, pc, auth, name, paired_at, created) VALUES (?, ?, ?, ?, NULL, 1)", "a1b2c3d4e5f6", "9f2c41aa07b3", "h".repeat(64), "TELEFONO-EN-CLARO");
      old.run("INSERT INTO pairings (id, pc, auth, expires) VALUES (?, ?, ?, 2)", "0a1b2c3d4e5f", "9f2c41aa07b3", "h".repeat(64));
      old.run("INSERT INTO sessions (sid, pc, name, project, since, seen, snapshot, snapshot_at) VALUES (?, ?, ?, ?, 1, 2, ?, 2)", "9f2c41aa07b3-5e1d0c77", "9f2c41aa07b3", "PC-EN-CLARO", "PROYECTO-EN-CLARO", picture);
      for (let i = 0; i < 50; i++) {
        old.run("INSERT INTO notices (dev, sid, id, event, title, text, ticket, at) VALUES (?, ?, ?, 'awaiting', ?, ?, 'T-012', 1)", "a1b2c3d4e5f6", "9f2c41aa07b3-5e1d0c77", `n${i}`, "AVISO-EN-CLARO: T-012 te espera", "aprobado por el revisor");
      }
      old.run("INSERT INTO files (sid, key, name, type, bytes, created, used) VALUES (?, ?, ?, 'text/plain', 10, 1, 1)", "9f2c41aa07b3-5e1d0c77", "a".repeat(64), "ARCHIVO-EN-CLARO.md");
      old.run("INSERT INTO push (endpoint, dev, p256dh, auth, created) VALUES (?, ?, '', '', 1)", "https://fcm.googleapis.com/fcm/send/SUSCRIPCION", "a1b2c3d4e5f6");
      old.close();
      const before = Buffer.concat(await Promise.all((await readdir(dir.path)).map((name) => readFile(join(dir.path, name))))).toString("latin1");
      for (const marker of ["FOTO-EN-CLARO", "AVISO-EN-CLARO", "PC-EN-CLARO", "ARCHIVO-EN-CLARO"]) assert.ok(before.includes(marker), marker);

      const db = await openDb(path);
      assert.equal(db.get<{ user_version: number }>("PRAGMA user_version")?.user_version, SCHEMA_VERSION);
      assert.deepEqual(tables(db), ["devices", "door_keys", "files", "meta", "notices", "pairings", "passes", "pcs", "push", "sessions", "wakes"]);
      for (const table of tables(db)) if (table !== "meta") assert.deepEqual(db.all(`SELECT * FROM ${table}`), [], table);
      assert.deepEqual(columns(db, "sessions"), ["sid", "pc", "kid", "card", "since", "seen", "snapshot", "snapshot_at"]);
      assert.equal(getMeta(db, "vapid"), "el-par-de-claves"); // the relay's own key pair is not anybody's content
      // it works as a new one
      assert.equal(db.run(DEVICE, "a1b2c3d4e5f6", "9f2c41aa07b3", "h".repeat(64), "Teléfono de prueba", VECTORS.wrap, 5), 1);
      db.close();

      // and nothing of the old text is left in the file, nor next to it
      const after = Buffer.concat(await Promise.all((await readdir(dir.path)).map((name) => readFile(join(dir.path, name))))).toString("latin1");
      for (const marker of ["EN-CLARO", "te espera", "aprobado por el revisor", "SUSCRIPCION", "lo que dijo el Maestro"]) {
        assert.equal(after.includes(marker), false, marker);
      }
      assert.ok(after.includes("el-par-de-claves"));

      // opened once more, nothing is migrated again
      const again = await openDb(path);
      assert.equal(again.all("SELECT id FROM devices").length, 1);
      again.close();
    } finally {
      await dir.remove();
    }
  });

  test("a row that is deleted cannot be read back out of the file", async () => {
    const dir = await tempDir();
    try {
      const path = join(dir.path, "relay.db");
      const db = await openDb(path);
      db.run("INSERT INTO passes (hash, dev, expires) VALUES (?, ?, 1)", "HASH-DE-UN-PASE-BORRADO", "a1b2c3d4e5f6");
      db.exec("PRAGMA wal_checkpoint(TRUNCATE)");
      db.run("DELETE FROM passes WHERE dev = ?", "a1b2c3d4e5f6");
      db.exec("PRAGMA wal_checkpoint(TRUNCATE)");
      db.close();
      const bytes = (await readFile(path)).toString("latin1");
      assert.equal(bytes.includes("HASH-DE-UN-PASE-BORRADO"), false);
    } finally {
      await dir.remove();
    }
  });
});
