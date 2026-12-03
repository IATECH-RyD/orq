/** The Android app the relay hands out (protocol, sections 3 and 11).
 *
 * The computer publishes one APK with what Android needs to know about it: its version code and name,
 * its package and the SHA-256 of the certificate that signs it. The relay keeps the file under its data
 * folder, named after its own SHA-256, and the rest in the database; a newer upload replaces it and an
 * older one is refused. There is never more than one.
 *
 * The file is hashed as it arrives and only becomes the published one if the hash is the one the
 * computer announced: a truncated or altered upload never gets a name anybody can ask for.
 *
 * Like the file cache, this is `node:fs` and `node:crypto` only, so it runs the same under Bun and Node.
 */

import { createHash, randomBytes } from "node:crypto";
import { mkdir, open, readdir, rename, rm, stat } from "node:fs/promises";
import { join } from "node:path";
import { getMeta, setMeta } from "./store.ts";
import type { Db } from "./store.ts";

export const APK_TYPE = "application/vnd.android.package-archive";
/** The largest APK taken, in bytes. */
export const APK_MAX = 64 * 1024 * 1024;

/** An Android `versionCode`: a positive integer that fits in 31 bits. */
const RE_CODE = /^[1-9][0-9]{0,9}$/;
const MAX_CODE = 2_147_483_647;
/** A version name as it will be shown and put in a file name: `0.3.0`, `1.0.0-beta.2`. */
const RE_NAME = /^[0-9A-Za-z][0-9A-Za-z.+_-]{0,31}$/;
/** An Android package: two or more segments of letters, digits and `_`, each starting with a letter. */
const RE_PACKAGE = /^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+$/;
const RE_SHA256 = /^[0-9a-f]{64}$/;
/** Every APK is a ZIP, and every ZIP that is not empty starts like this. */
const ZIP_MAGIC = [0x50, 0x4b, 0x03, 0x04];

const META_KEY = "app";

export interface AppInfo {
  code: number;
  name: string;
  package: string;
  /** SHA-256 of the signing certificate, lower-case hexadecimal. */
  cert: string;
  /** SHA-256 of the file. */
  sha256: string;
  bytes: number;
  /** When it was published (seconds). */
  at: number;
}

export type AppMeta = Pick<AppInfo, "code" | "name" | "package" | "cert" | "sha256">;

export type PublishResult =
  | { ok: true; info: AppInfo }
  | { ok: false; reason: "too_large" | "downgrade" | "sha256" | "not_apk" | "failed" };

/** What `PUT /pc/app` says about the file in its query, checked. null: something is missing or is not
 * what it should be. Hexadecimal is taken in either case and kept in lower case. */
export function parseAppMeta(query: URLSearchParams): AppMeta | null {
  const code = query.get("code") ?? "";
  const name = query.get("name") ?? "";
  const pkg = query.get("package") ?? "";
  const cert = (query.get("cert") ?? "").toLowerCase();
  const sha256 = (query.get("sha256") ?? "").toLowerCase();
  if (!RE_CODE.test(code) || Number(code) > MAX_CODE) return null;
  if (!RE_NAME.test(name)) return null;
  if (pkg.length > 128 || !RE_PACKAGE.test(pkg)) return null;
  if (!RE_SHA256.test(cert) || !RE_SHA256.test(sha256)) return null;
  return { code: Number(code), name, package: pkg, cert, sha256 };
}

/** A certificate's SHA-256 the way Android's `assetlinks.json` writes it: `AA:BB:…`. */
export function fingerprint(cert: string): string {
  return (cert.toUpperCase().match(/.{2}/g) ?? []).join(":");
}

/** The body of `/.well-known/assetlinks.json`: links to this relay open that app, signed by that key. */
export function assetLinks(info: AppInfo): unknown {
  return [{
    relation: ["delegate_permission/common.handle_all_urls"],
    target: { namespace: "android_app", package_name: info.package, sha256_cert_fingerprints: [fingerprint(info.cert)] },
  }];
}

function validInfo(value: unknown): value is AppInfo {
  if (typeof value !== "object" || value === null) return false;
  const v = value as Record<string, unknown>;
  return Number.isSafeInteger(v.code) && (v.code as number) > 0 && typeof v.name === "string" && RE_NAME.test(v.name) &&
    typeof v.package === "string" && RE_PACKAGE.test(v.package) && typeof v.cert === "string" && RE_SHA256.test(v.cert) &&
    typeof v.sha256 === "string" && RE_SHA256.test(v.sha256) && Number.isSafeInteger(v.bytes) && Number.isSafeInteger(v.at);
}

export class AppStore {
  private readonly dir: string;
  private readonly db: Db;
  private readonly now: () => number;
  private readonly log: (line: string) => void;
  private info: AppInfo | null = null;
  /** Uploads take their turn: two at once must not each think the other's version is not there yet. */
  private turn: Promise<unknown> = Promise.resolve();

  constructor(dir: string, db: Db, now: () => number, log: (line: string) => void = () => {}) {
    this.dir = dir;
    this.db = db;
    this.now = now;
    this.log = log;
  }

  /** At start: make the folder, read what is published, and delete every file that is not it. */
  async init(): Promise<void> {
    await mkdir(this.dir, { recursive: true });
    this.info = null;
    const kept = getMeta(this.db, META_KEY);
    if (kept) {
      try {
        const parsed: unknown = JSON.parse(kept);
        if (validInfo(parsed)) {
          const there = await stat(this.pathOf(parsed.sha256)).catch(() => null);
          if (there && there.isFile() && there.size === parsed.bytes) this.info = parsed;
        }
      } catch {
        // not JSON: as if nothing were published
      }
      if (!this.info) {
        this.db.run("DELETE FROM meta WHERE k = ?", META_KEY);
        this.log("app: lo publicado no está en disco; se olvida");
      }
    }
    await this.tidy();
  }

  private pathOf(sha256: string): string {
    return join(this.dir, `${sha256}.apk`);
  }

  /** Delete what is in the folder and is not the published file. */
  private async tidy(): Promise<void> {
    const keep = this.info ? `${this.info.sha256}.apk` : null;
    for (const name of await readdir(this.dir).catch(() => [] as string[])) {
      if (name !== keep) await rm(join(this.dir, name), { recursive: true, force: true }).catch(() => {});
    }
  }

  /** What is published, or null. */
  current(): AppInfo | null {
    return this.info;
  }

  /** Where the published file is, or null. */
  path(): string | null {
    return this.info ? this.pathOf(this.info.sha256) : null;
  }

  /** May a version with this code be published? Not one older than what is there. */
  accepts(code: number): boolean {
    return this.info === null || code >= this.info.code;
  }

  /** Take an upload. It replaces what is published only if it is whole (its SHA-256 is the announced
   * one), it is an APK as far as its first bytes say, and its code does not go down. */
  publish(meta: AppMeta, body: ReadableStream<Uint8Array> | null, limit = APK_MAX): Promise<PublishResult> {
    const mine = this.turn.then(() => this.take(meta, body, limit));
    this.turn = mine.catch(() => {});
    return mine;
  }

  private async take(meta: AppMeta, body: ReadableStream<Uint8Array> | null, limit: number): Promise<PublishResult> {
    if (!this.accepts(meta.code)) {
      await body?.cancel().catch(() => {});
      return { ok: false, reason: "downgrade" };
    }
    const part = join(this.dir, `subida.part-${randomBytes(6).toString("hex")}`);
    const hash = createHash("sha256");
    const head: number[] = [];
    let bytes = 0;
    let tooLarge = false;
    try {
      await mkdir(this.dir, { recursive: true });
      const handle = await open(part, "w", 0o600);
      try {
        if (body) {
          const reader = body.getReader();
          for (;;) {
            const { done, value } = await reader.read();
            if (done) break;
            bytes += value.byteLength;
            if (bytes > limit) {
              tooLarge = true;
              await reader.cancel().catch(() => {});
              break;
            }
            for (let i = 0; i < value.byteLength && head.length < ZIP_MAGIC.length; i++) head.push(value[i]);
            hash.update(value);
            for (let offset = 0; offset < value.byteLength; ) {
              const { bytesWritten } = await handle.write(value, offset, value.byteLength - offset);
              offset += bytesWritten;
            }
          }
        }
      } finally {
        await handle.close();
      }
      const reason = tooLarge
        ? "too_large"
        : head.length < ZIP_MAGIC.length || !ZIP_MAGIC.every((byte, i) => head[i] === byte)
          ? "not_apk"
          : hash.digest("hex") !== meta.sha256
            ? "sha256"
            : null;
      if (reason) {
        await rm(part, { force: true });
        return { ok: false, reason };
      }
      // The file first, under its own name; then the record that points at it. A crash in between leaves
      // the old record pointing at the old file, and the stray one is deleted at the next start.
      await rename(part, this.pathOf(meta.sha256));
    } catch (error) {
      await rm(part, { force: true }).catch(() => {});
      this.log(`app: no se pudo guardar la subida (${(error as Error).message})`);
      return { ok: false, reason: "failed" };
    }
    const info: AppInfo = { ...meta, bytes, at: Math.floor(this.now() / 1000) };
    setMeta(this.db, META_KEY, JSON.stringify(info));
    this.info = info;
    await this.tidy();
    this.log(`app: publicada la versión ${info.name} (${info.code}), ${info.bytes} bytes`);
    return { ok: true, info };
  }
}
