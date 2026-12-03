/** The relay's memory: one SQLite file in the data folder.
 *
 * Each runtime ships its own driver (`bun:sqlite` on Bun; `node:sqlite` on Node, which is where the
 * tests run on a computer without Bun), so this wraps the little both do alike: `exec`, `prepare`, and
 * statements with `run`/`get`/`all` taking positional `?` parameters. Every query of the relay goes
 * through here, and none is built by joining strings with what came from outside.
 *
 * Nothing in this file can be read by whoever gets hold of it: of each secret there is only a SHA-256
 * (the phone's credential, the passes of the door), of each door key only its public half, and of what
 * the computer and the phone say to each other only sealed envelopes.
 */

export type Param = string | number | null;
export type Row = Record<string, unknown>;

export interface Db {
  /** One or more statements without parameters (the schema, a PRAGMA). */
  exec(sql: string): void;
  /** Runs a statement; returns how many rows it inserted, changed or deleted. */
  run(sql: string, ...params: Param[]): number;
  /** The first row, or null. */
  get<T = Row>(sql: string, ...params: Param[]): T | null;
  all<T = Row>(sql: string, ...params: Param[]): T[];
  /** All or nothing: what `fn` wrote is undone if it throws. A call inside another joins it. */
  tx<T>(fn: () => T): T;
  close(): void;
}

// What both drivers offer, as far as this file uses them.
interface Statement {
  run(...params: Param[]): { changes: number | bigint };
  get(...params: Param[]): unknown;
  all(...params: Param[]): unknown[];
}
interface Driver {
  exec(sql: string): void;
  prepare(sql: string): Statement;
  close(): void;
}

/** The schema's version, kept in SQLite's own `user_version`. 2 is the protocol's version 2: everything
 * about a session's content is a sealed envelope the relay cannot open. */
export const SCHEMA_VERSION = 2;

/** The tables an older file may hold and that must not survive. Version 1 kept clear text (the last
 * picture of each session, the notices, the names of the deliveries) and devices without what version 2
 * needs. `meta` stays: the VAPID pair says nothing about anybody's session. */
const OLD_TABLES = ["devices", "pairings", "sessions", "files", "push", "notices", "pcs", "door_keys", "passes"] as const;

const SCHEMA = `
CREATE TABLE IF NOT EXISTS meta (
  k TEXT PRIMARY KEY,
  v TEXT NOT NULL
);
-- a computer, and the key of the house (its kid) its devices were last given
CREATE TABLE IF NOT EXISTS pcs (
  pc TEXT PRIMARY KEY,
  kid TEXT NOT NULL
);
-- a phone the computer vouches for. wrap: the key of the house, sealed for it. paired_at is set while the
-- computer has not confirmed it yet; paired is when it completed its pairing here, and stays (null: the
-- computer declared it and it never paired through this relay)
CREATE TABLE IF NOT EXISTS devices (
  id TEXT PRIMARY KEY,
  pc TEXT NOT NULL,
  auth TEXT NOT NULL,
  name TEXT NOT NULL,
  wrap TEXT NOT NULL,
  paired_at INTEGER,
  paired INTEGER,
  created INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS devices_pc ON devices (pc);
CREATE TABLE IF NOT EXISTS pairings (
  id TEXT PRIMARY KEY,
  pc TEXT NOT NULL,
  auth TEXT NOT NULL,
  wrap TEXT NOT NULL,
  expires INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS pairings_pc ON pairings (pc);
-- the public half of a device's door key
CREATE TABLE IF NOT EXISTS door_keys (
  dev TEXT NOT NULL,
  id TEXT NOT NULL,
  kind TEXT NOT NULL,
  alg INTEGER NOT NULL,
  spki TEXT NOT NULL,
  created INTEGER NOT NULL,
  used INTEGER NOT NULL,
  PRIMARY KEY (dev, id)
);
-- having passed the door: of each pass, only its SHA-256
CREATE TABLE IF NOT EXISTS passes (
  hash TEXT PRIMARY KEY,
  dev TEXT NOT NULL,
  expires INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS passes_dev ON passes (dev);
-- how a computer is woken from the network: its MAC and the broadcast address of its home network,
-- as the computer itself said them (\`orq rc wake on\`). No row: the phones cannot switch it on.
CREATE TABLE IF NOT EXISTS wakes (
  pc TEXT PRIMARY KEY,
  mac TEXT NOT NULL,
  dest TEXT NOT NULL,
  at INTEGER NOT NULL
);
-- card and snapshot are sealed envelopes: kept, handed out, never read
CREATE TABLE IF NOT EXISTS sessions (
  sid TEXT PRIMARY KEY,
  pc TEXT NOT NULL,
  kid TEXT NOT NULL,
  card TEXT NOT NULL,
  since INTEGER NOT NULL,
  seen INTEGER NOT NULL,
  snapshot TEXT,
  snapshot_at INTEGER
);
-- a delivery is opaque bytes: no name, no type
CREATE TABLE IF NOT EXISTS files (
  sid TEXT NOT NULL,
  key TEXT NOT NULL,
  bytes INTEGER NOT NULL,
  created INTEGER NOT NULL,
  used INTEGER NOT NULL,
  PRIMARY KEY (sid, key)
);
CREATE INDEX IF NOT EXISTS files_used ON files (used);
CREATE TABLE IF NOT EXISTS push (
  endpoint TEXT PRIMARY KEY,
  dev TEXT NOT NULL,
  p256dh TEXT NOT NULL,
  auth TEXT NOT NULL,
  created INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS push_dev ON push (dev);
-- a sealed notice waiting for a device: k and c are its envelope
CREATE TABLE IF NOT EXISTS notices (
  dev TEXT NOT NULL,
  sid TEXT NOT NULL,
  id TEXT NOT NULL,
  k TEXT NOT NULL,
  c TEXT NOT NULL,
  at INTEGER NOT NULL,
  delivered INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (dev, sid, id)
);
`;

async function driver(path: string): Promise<Driver> {
  if (typeof process.versions.bun === "string") {
    const { Database } = await import("bun:sqlite");
    return new Database(path) as unknown as Driver; // read-write, created if missing
  }
  const { DatabaseSync } = await import("node:sqlite");
  return new DatabaseSync(path) as unknown as Driver;
}

/** Open (and create, the first time) the database at `path`; `":memory:"` for one that is not kept. */
export async function openDb(path: string): Promise<Db> {
  const raw = await driver(path);
  const prepared = new Map<string, Statement>();
  const statement = (sql: string): Statement => {
    let found = prepared.get(sql);
    if (!found) {
      found = raw.prepare(sql);
      prepared.set(sql, found);
    }
    return found;
  };
  // Bun hands back plain objects and Node objects without a prototype: one shape for both.
  const plain = <T>(row: unknown): T => ({ ...(row as Row) }) as T;
  let depth = 0;

  const db: Db = {
    exec(sql) {
      raw.exec(sql);
    },
    run(sql, ...params) {
      return Number(statement(sql).run(...params).changes);
    },
    get<T = Row>(sql: string, ...params: Param[]): T | null {
      const row = statement(sql).get(...params);
      return row === null || row === undefined ? null : plain<T>(row);
    },
    all<T = Row>(sql: string, ...params: Param[]): T[] {
      return statement(sql).all(...params).map((row) => plain<T>(row));
    },
    tx<T>(fn: () => T): T {
      if (depth > 0) return fn();
      raw.exec("BEGIN IMMEDIATE");
      depth += 1;
      try {
        const result = fn();
        raw.exec("COMMIT");
        return result;
      } catch (error) {
        raw.exec("ROLLBACK");
        throw error;
      } finally {
        depth -= 1;
      }
    },
    close() {
      prepared.clear();
      raw.close();
    },
  };

  // WAL: a reader never waits for the writer, and a power cut loses at most the last commits.
  db.exec("PRAGMA journal_mode = WAL");
  db.exec("PRAGMA synchronous = NORMAL");
  db.exec("PRAGMA busy_timeout = 5000");
  // What is deleted is overwritten with zeros, not just unlinked: a row that is gone cannot be read back
  // out of the file.
  db.exec("PRAGMA secure_delete = ON");
  migrate(db, raw, prepared);
  return db;
}

/** Bring the file to this version's schema. A new file just gets it. An older one loses everything it
 * held about sessions and phones: none of it was sealed, so none of it can be carried over (the computer
 * declares its devices again when it connects, and the phones pair again). The file is then rebuilt and
 * the write-ahead log emptied, so that the old text is not left lying in freed pages. */
function migrate(db: Db, raw: Driver, prepared: Map<string, Statement>): void {
  // `all`, not `get`: a statement read to its end holds nothing open, whichever driver runs it
  const version = Number(db.all<{ user_version: number }>("PRAGMA user_version")[0]?.user_version ?? 0);
  if (version === SCHEMA_VERSION) {
    prepared.clear();
    raw.exec(SCHEMA);
    return;
  }
  const present = new Set(db.all<{ name: string }>("SELECT name FROM sqlite_master WHERE type = 'table'").map((row) => row.name));
  prepared.clear(); // nothing prepared before the schema is settled is kept
  const stale = OLD_TABLES.filter((name) => present.has(name));
  raw.exec("BEGIN IMMEDIATE");
  try {
    for (const name of stale) raw.exec(`DROP TABLE IF EXISTS ${name}`); // names from the list above, never from outside
    raw.exec(SCHEMA);
    raw.exec(`PRAGMA user_version = ${SCHEMA_VERSION}`);
    raw.exec("COMMIT");
  } catch (error) {
    raw.exec("ROLLBACK");
    throw error;
  }
  if (stale.length > 0) {
    // The dropped pages were already overwritten (`secure_delete`); rebuilding the file also gives back
    // their space. If it cannot be rebuilt right now, the relay still starts: nothing readable is left.
    try {
      raw.exec("VACUUM");
    } catch {
      // not now
    }
    raw.exec("PRAGMA wal_checkpoint(TRUNCATE)");
  }
}

export function getMeta(db: Db, key: string): string | null {
  const row = db.get<{ v: string }>("SELECT v FROM meta WHERE k = ?", key);
  return row ? row.v : null;
}

export function setMeta(db: Db, key: string, value: string): void {
  db.run("INSERT INTO meta (k, v) VALUES (?, ?) ON CONFLICT (k) DO UPDATE SET v = excluded.v", key, value);
}
