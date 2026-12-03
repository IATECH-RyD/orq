/** One set of tests for two runners: `bun:test` on Bun (the relay server) and `node:test` on Node (a computer
 * without Bun). Assertions come from `node:assert/strict`, which both ship. */

import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import type { Clock } from "../src/core.ts";

export const isBun = typeof process.versions.bun === "string";

const runner: any = isBun ? await import("bun:test") : await import("node:test");

export const test: (name: string, fn: () => void | Promise<void>) => void = runner.test;
export const describe: (name: string, fn: () => void) => void = runner.describe;
/** For what needs Bun itself: skipped, and reported as skipped, anywhere else. `ms` is the test's own
 * time limit (Bun's default is 5 s). */
export const bunOnly = (name: string, fn: () => void | Promise<void>, ms = 5000): void => {
  if (isBun) runner.test(name, fn, ms);
  else runner.test.skip(name, fn);
};
export const beforeEach: (fn: () => void | Promise<void>) => void = runner.beforeEach;
export const afterEach: (fn: () => void | Promise<void>) => void = runner.afterEach;
export const beforeAll: (fn: () => void | Promise<void>) => void = isBun ? runner.beforeAll : runner.before;
export const afterAll: (fn: () => void | Promise<void>) => void = isBun ? runner.afterAll : runner.after;

/** Time that only moves when the test says so. */
export class FakeClock implements Clock {
  ms = 1_764_300_000_000;
  private timers: { at: number; id: number; fn: () => void }[] = [];
  private next = 1;

  now = (): number => this.ms;

  setTimeout = (fn: () => void, ms: number): unknown => {
    const id = this.next++;
    this.timers.push({ at: this.ms + ms, id, fn });
    return id;
  };

  clearTimeout = (handle: unknown): void => {
    this.timers = this.timers.filter((timer) => timer.id !== handle);
  };

  /** Let `ms` pass, running what falls due on the way, in order. */
  advance(ms: number): void {
    const end = this.ms + ms;
    for (;;) {
      const due = this.timers.filter((timer) => timer.at <= end).sort((a, b) => a.at - b.at || a.id - b.id)[0];
      if (!due) break;
      this.timers = this.timers.filter((timer) => timer !== due);
      this.ms = due.at;
      due.fn();
    }
    this.ms = end;
  }

  get seconds(): number {
    return Math.floor(this.ms / 1000);
  }
}

/** A folder of its own for a test, under the system's temporary folder (never in the repository). */
export async function tempDir(): Promise<{ path: string; remove: () => Promise<void> }> {
  const path = await mkdtemp(join(tmpdir(), "orq-relay-"));
  return { path, remove: () => rm(path, { recursive: true, force: true, maxRetries: 5, retryDelay: 50 }) };
}

export interface Phone {
  id: string;
  a: string;
  hash: string;
  wrap: string;
}

/** What a phone would hold: its id and `A` (43 characters); and what the computer declares for it: the
 * SHA-256 of `A` and the key of the house sealed for it (80 characters, here just the right shape). */
export async function phone(id: string, seed = "a"): Promise<Phone> {
  const a = seed.repeat(43).slice(0, 43);
  const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(a)));
  const wrap = Buffer.alloc(60, seed.charCodeAt(0)).toString("base64url");
  return { id, a, hash: Array.from(digest, (byte) => byte.toString(16).padStart(2, "0")).join(""), wrap };
}

/** Real sealed values, as the computer's implementation makes them: taken from the protocol's known
 * answers (`docs/protocolo-rc-vectores.json`). The relay opens none of them; here they give the tests
 * the shapes and sizes of the real thing. */
export const VECTORS = {
  pc: "9f2c41aa07b3",
  dev: "a1b2c3d4e5f6",
  sid: "9f2c41aa07b3-5e1d0c77",
  kid: "5e1d0c77",
  /** The key of the house, sealed for one phone. */
  wrap: "UFFSU1RVVldYWVpbUClyZcGnZsTgpbu6wZCHnOQZHRgW2vus0iPdickB_XfrvMvIeYKWjVPLqnJjSnI1",
  /** `<kid>.<boot>` */
  k: "5e1d0c77.0f1e2d3c4b5a6978",
  snapshot: "AAAAAAAAAAAAAAABNK2redFLOmzHaVwvoXiRRCVh67DVfcy0UqZ-vTIlTKtwyhDQNALOynhUKvBfvNVTYTT0-AXwBxOmpUToCzMlEVSHDThIQLGKAbFVwUZBDwYeFYVbNdK4QN-vS-NxSdmY3RJGSFdS_YxzjQ",
  notice: "AAAAAAAAAAAAAAACsKMfcw4GGMyAp2ZTd-_fhcPH_ev2iCWSymF_KwdWagwNp1Xk76C33p4TNOowq2W-rRSgiY7EOv6erW7vm1CkCPdmI31Wx4YD89g92FJepsDNXYBqyJ1KEN2XPcLHydMZl4s9qopf0sGmp90cYu3WMuiM7amMSwpzwlxCdjy5qL8s2K98buod2myf6ARHYnGG4k0-RsgoHM_lfIOUBnA",
  noticeId: "8b4f07dba62fb4ada5fc6d7333ef8195",
  /** An order from the phone: its sealed body, its signature and its number. */
  orderBody: "ZGVmZ2hpamtsbW5vZkh49i7vUe1QoDlkW4wkcV4Z5fDjuqyG0yWJJA55jI03nZbbu9DWB1vpTQwNdIFzKwgNDL21BPiMGMVseY2pvlTXo_pbjQ",
  orderSig: "e7af655b0e22230eddca19679127cfde61d2365f19de852ddd914bba82368240",
  orderN: 1764300123456,
  card: "eHl6e3x9fn-AgYKDHvv4AtZVSKaj8VnUrAFciYN8G6LCL6rGde9xiK-bVM4FlSACSvLZanYZZZl80WHwprJQWhIokBa3TsFieG8UrUg",
  /** Two sealed deliveries, base64url: an empty file and a short one. */
  fileEmpty: "T1JRRjIKyMnKy8zNzs_Q0dLT1NXW1-yjw-mcb4l97vPI67r6ezE",
  file: "T1JRRjIKyMnKy8zNzs_Q0dLT1NXW1yQEhmu4RGFuRmZ6pJoZgn6JcnNRz3A6E54205-GPys2YN0jG8CTI-GZ1dZXiw",
} as const;

/** Something with the shape of a sealed value (a nonce, a body, a tag, in base64url) that a test can tell
 * from another: the relay cannot open either, so `label` only has to make them differ. */
export function seal(label: string, bytes = 0): string {
  const body = Buffer.from(label.padEnd(bytes, "."), "utf8");
  return Buffer.concat([Buffer.alloc(12, 1), body, Buffer.alloc(16, 2)]).toString("base64url");
}

/** An envelope from the computer, as `/pc/send` takes it. */
export function envelope(label: string, extra: Record<string, unknown> = {}): Record<string, unknown> {
  return { t: "x", k: VECTORS.k, c: seal(label), ...extra };
}

/** The opaque `id` of a notice: 32 hexadecimal characters. */
export const noticeId = (n: number): string => n.toString(16).padStart(32, "0");

/** A delivery as the computer uploads it: the mark, a salt, the encrypted bytes and the last tag. Only
 * the mark is real: the relay looks at nothing else. */
export function sealedFile(content: Uint8Array | number = 0, fill = 7): Uint8Array {
  const body = typeof content === "number" ? new Uint8Array(content).fill(fill) : content;
  const whole = new Uint8Array(6 + 16 + body.length + 16);
  whole.set(new TextEncoder().encode("ORQF2\n"), 0);
  whole.fill(0xc8, 6, 22);
  whole.set(body, 22);
  whole.fill(0xee, 22 + body.length);
  return whole;
}

/** Reads a never-ending NDJSON response line by line, as the computer does. */
export function lines(response: Response): { next(): Promise<Record<string, any>>; cancel(): Promise<void> } {
  const reader = (response.body as ReadableStream<Uint8Array>).getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  return {
    async next() {
      for (;;) {
        const at = buffer.indexOf("\n");
        if (at >= 0) {
          const line = buffer.slice(0, at);
          buffer = buffer.slice(at + 1);
          return JSON.parse(line);
        }
        const { done, value } = await reader.read();
        if (done) throw new Error("the stream ended");
        buffer += decoder.decode(value, { stream: true });
      }
    },
    cancel: () => reader.cancel(),
  };
}
