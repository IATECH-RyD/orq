/** The deliveries the phone has asked to see, kept on the relay's disk (protocol, section 6).
 *
 * A file lives at `<dir>/<sid>/<key>`; both names are checked against their patterns before they get
 * here (letters, digits, `_` and `-`: nothing that can climb out of the folder). What is stored is
 * **opaque**: the computer encrypts each delivery with a key the relay never sees, so there is no name
 * and no type to keep, only bytes and how many. When the cache passes its cap, the files nobody has
 * used for longest go first.
 *
 * Written with `node:fs`, which Bun and Node both ship, so that this runs under the tests as it does
 * in the relay. An upload goes to disk chunk by chunk: it is never whole in memory.
 */

import { randomBytes } from "node:crypto";
import { mkdir, open, readdir, rename, rm } from "node:fs/promises";
import { join } from "node:path";
import type { Db } from "./store.ts";

/** What every delivery is served as: bytes to keep, never something a browser would show or run. */
export const DOWNLOAD_TYPE = "application/octet-stream";

/** How an encrypted delivery starts: `"ORQF2\n"`. The relay cannot tell whether what follows is well
 * encrypted, but it can tell that a file which does not start like this was never encrypted at all, and
 * such a file must not end up on its disk. */
export const SEALED_MAGIC: Uint8Array = Uint8Array.from([0x4f, 0x52, 0x51, 0x46, 0x32, 0x0a]);
/** The shortest encrypted delivery: the mark, the salt (16 bytes) and the tag of an empty last chunk (16). */
export const SEALED_MIN = SEALED_MAGIC.length + 16 + 16;

export type RangeAnswer = { start: number; end: number } | "unsatisfiable" | null;

/** One `Range: bytes=…` over a file of `size` bytes. null: serve it whole (no header, several ranges or
 * a form this does not read, which the RFC lets a server ignore). `end` is the last byte, inclusive. */
export function parseRange(header: string | null, size: number): RangeAnswer {
  if (header === null) return null;
  const match = /^bytes=(\d{0,15})-(\d{0,15})$/.exec(header.trim());
  if (!match || (match[1] === "" && match[2] === "")) return null;
  if (match[1] === "") {
    const last = Number(match[2]); // the final `last` bytes
    if (last === 0 || size === 0) return "unsatisfiable";
    return { start: Math.max(0, size - last), end: size - 1 };
  }
  const start = Number(match[1]);
  if (start >= size) return "unsatisfiable";
  if (match[2] === "") return { start, end: size - 1 };
  const end = Number(match[2]);
  if (end < start) return null;
  return { start, end: Math.min(end, size - 1) };
}

export interface StoredFile {
  path: string;
  bytes: number;
}

export type PutResult = { ok: true; bytes: number } | { ok: false; reason: "too_large" | "not_sealed" | "failed" };

/** Reads of at most this size come back as one buffer; larger ones as a stream. */
export const SMALL_READ = 1024 * 1024;
const CHUNK = 256 * 1024;
/** `used` is not rewritten more often than this for the same file. */
const TOUCH_MS = 60_000;

export class FileCache {
  private readonly dir: string;
  private readonly db: Db;
  private readonly cap: number;
  private readonly now: () => number;
  private readonly log: (line: string) => void;

  constructor(dir: string, db: Db, capBytes: number, now: () => number, log: (line: string) => void = () => {}) {
    this.dir = dir;
    this.db = db;
    this.cap = capBytes;
    this.now = now;
    this.log = log;
  }

  /** At start: make the folder, sweep uploads that were cut, forget files that are no longer there, and
   * delete what is there without being known. That last part is what clears the deliveries of the
   * protocol's version 1, which were stored in the clear: the migration empties the index, and what the
   * index does not vouch for does not stay on disk. */
  async init(): Promise<void> {
    await mkdir(this.dir, { recursive: true });
    const known = new Set<string>();
    for (const row of this.db.all<{ sid: string; key: string }>("SELECT sid, key FROM files")) known.add(`${row.sid}/${row.key}`);
    const present = new Set<string>();
    let strangers = 0;
    for (const sid of await readdir(this.dir)) {
      let names: string[];
      try {
        names = await readdir(join(this.dir, sid));
      } catch {
        continue; // not a folder
      }
      let kept = 0;
      for (const name of names) {
        if (known.has(`${sid}/${name}`)) {
          present.add(`${sid}/${name}`);
          kept += 1;
          continue;
        }
        await rm(join(this.dir, sid, name), { recursive: true, force: true }).catch(() => {});
        if (!name.includes(".part-")) strangers += 1; // a cut upload is no news
      }
      if (kept === 0) await rm(join(this.dir, sid), { recursive: true, force: true }).catch(() => {});
    }
    if (strangers > 0) this.log(`archivos: ${strangers} que no estaban en el índice se han borrado del disco`);
    for (const entry of known) {
      if (present.has(entry)) continue;
      const [sid, key] = entry.split("/");
      this.db.run("DELETE FROM files WHERE sid = ? AND key = ?", sid, key);
    }
  }

  private path(sid: string, key: string): string {
    return join(this.dir, sid, key);
  }

  /** The file, if the relay has it. Asking counts as using it. */
  lookup(sid: string, key: string): StoredFile | null {
    const row = this.db.get<{ bytes: number; used: number }>("SELECT bytes, used FROM files WHERE sid = ? AND key = ?", sid, key);
    if (!row) return null;
    const now = this.now();
    if (now - row.used >= TOUCH_MS) this.db.run("UPDATE files SET used = ? WHERE sid = ? AND key = ?", now, sid, key);
    return { path: this.path(sid, key), bytes: row.bytes };
  }

  /** Store an upload, reading at most `limit` bytes: one byte more and it is dropped, as it arrives. So
   * is one that does not start the way an encrypted delivery does: that shows in its first bytes, and
   * the rest is not read. */
  async put(sid: string, key: string, body: ReadableStream<Uint8Array> | null, limit: number): Promise<PutResult> {
    const folder = join(this.dir, sid);
    const part = join(folder, `${key}.part-${randomBytes(6).toString("hex")}`);
    let bytes = 0;
    let tooLarge = false;
    let sealed = true;
    const head = new Uint8Array(SEALED_MAGIC.length); // the first bytes, however the chunks fall
    try {
      await mkdir(folder, { recursive: true });
      const handle = await open(part, "w", 0o600);
      try {
        if (body) {
          const reader = body.getReader();
          for (;;) {
            const { done, value } = await reader.read();
            if (done) break;
            if (bytes < head.length) {
              head.set(value.subarray(0, head.length - bytes), bytes);
              if (bytes + value.byteLength >= head.length && !head.every((byte, i) => byte === SEALED_MAGIC[i])) {
                sealed = false;
                await reader.cancel().catch(() => {});
                break;
              }
            }
            bytes += value.byteLength;
            if (bytes > limit) {
              tooLarge = true;
              await reader.cancel().catch(() => {});
              break;
            }
            // awaited: a slow disk slows the upload down instead of filling the memory
            for (let offset = 0; offset < value.byteLength; ) {
              const { bytesWritten } = await handle.write(value, offset, value.byteLength - offset);
              offset += bytesWritten;
            }
          }
        }
      } finally {
        await handle.close();
      }
      if (tooLarge || !sealed || bytes < SEALED_MIN) {
        await rm(part, { force: true });
        return { ok: false, reason: tooLarge ? "too_large" : "not_sealed" };
      }
      await rename(part, this.path(sid, key));
    } catch (error) {
      await rm(part, { force: true }).catch(() => {});
      this.log(`archivos: no se pudo guardar una entrega (${(error as Error).message})`);
      return { ok: false, reason: "failed" };
    }
    const now = this.now();
    this.db.run(
      "INSERT INTO files (sid, key, bytes, created, used) VALUES (?, ?, ?, ?, ?) " +
        "ON CONFLICT (sid, key) DO UPDATE SET bytes = excluded.bytes, used = excluded.used",
      sid, key, bytes, now, now);
    await this.evict(sid, key);
    return { ok: true, bytes };
  }

  /** Bring the cache back under its cap, oldest use first. The file just stored is never the one to go. */
  private async evict(keepSid: string, keepKey: string): Promise<void> {
    let total = this.db.get<{ total: number }>("SELECT COALESCE(SUM(bytes), 0) AS total FROM files")?.total ?? 0;
    while (total > this.cap) {
      const oldest = this.db.get<{ sid: string; key: string; bytes: number }>(
        "SELECT sid, key, bytes FROM files WHERE NOT (sid = ? AND key = ?) ORDER BY used ASC, created ASC LIMIT 1", keepSid, keepKey);
      if (!oldest) break;
      await rm(this.path(oldest.sid, oldest.key), { force: true }).catch(() => {});
      this.db.run("DELETE FROM files WHERE sid = ? AND key = ?", oldest.sid, oldest.key);
      total -= oldest.bytes;
    }
  }

  /** How much the cache holds, in bytes. */
  total(): number {
    return this.db.get<{ total: number }>("SELECT COALESCE(SUM(bytes), 0) AS total FROM files")?.total ?? 0;
  }
}

/** Bytes `start` to `end` (inclusive) of a file, in memory. For small reads. */
export async function readSlice(path: string, start: number, end: number): Promise<Uint8Array> {
  const length = Math.max(0, end - start + 1);
  const buffer = new Uint8Array(length);
  if (length === 0) return buffer;
  const handle = await open(path, "r");
  try {
    let got = 0;
    while (got < length) {
      const { bytesRead } = await handle.read(buffer, got, length - got, start + got);
      if (bytesRead === 0) break;
      got += bytesRead;
    }
    return got === length ? buffer : buffer.subarray(0, got);
  } finally {
    await handle.close();
  }
}

/** Bytes `start` to `end` (inclusive) of a file, read as the consumer asks for them. */
export function streamSlice(path: string, start: number, end: number): ReadableStream<Uint8Array> {
  let handle: Awaited<ReturnType<typeof open>> | null = null;
  let position = start;
  const finish = async (): Promise<void> => {
    const closing = handle;
    handle = null;
    if (closing) await closing.close().catch(() => {});
  };
  return new ReadableStream<Uint8Array>({
    async pull(controller) {
      try {
        if (position > end) {
          await finish();
          controller.close();
          return;
        }
        if (!handle) handle = await open(path, "r");
        const want = Math.min(CHUNK, end - position + 1);
        const buffer = new Uint8Array(want);
        const { bytesRead } = await handle.read(buffer, 0, want, position);
        if (bytesRead === 0) {
          await finish();
          controller.close();
          return;
        }
        position += bytesRead;
        controller.enqueue(bytesRead === want ? buffer : buffer.subarray(0, bytesRead));
        if (position > end) {
          await finish();
          controller.close();
        }
      } catch (error) {
        await finish();
        controller.error(error);
      }
    },
    async cancel() {
      await finish(); // the phone went away halfway through
    },
  });
}
