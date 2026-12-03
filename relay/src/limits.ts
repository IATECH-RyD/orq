/** The counting behind the protocol's section 12: who has failed too often, who has asked too much.
 *
 * No clock, no network, no storage: the caller says what time it is. Everything here is bounded: a
 * table never grows past its cap, whatever is thrown at it, and what is evicted first is always what
 * matters least (an address that is blocked is never forgotten to make room for one that is not).
 *
 * Three things are counted, and they are different on purpose:
 *
 * - `Strikes`: failed attempts per address. Ten in a minute and that address is blocked: a minute the
 *   first time, a quarter of an hour the second, an hour from the third on. The block is only ever
 *   applied to requests that come *without* a valid credential: a house has one public address for the
 *   computer and every phone in it, and one of them guessing must not lock the others out.
 * - `Budget`: requests in a minute. Per address for whoever has shown no valid credential; per device
 *   (and one for the computer) for whoever has. Never both: a mobile carrier puts thousands of people
 *   behind one address, and what the strangers among them spend must not be taken from a phone that has
 *   proven who it is. A stolen credential is still held to its own device's budget.
 * - `DoorLocks`: failed door proofs per device, wherever they come from.
 *
 * A table that is over its cap and has nothing it may forget is not searched again for `FULL_REST_MS`:
 * with the whole internet knocking, every newcomer would otherwise pay for a walk over all of it.
 */

import { addressKey } from "./ip.ts";

const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

/** Addresses a table remembers at most. */
export const MAX_TRACKED = 10_000;
/** A table found full of what must be kept is not walked again for this long. */
export const FULL_REST_MS = 1_000;

export const FAIL_WINDOW_MS = MINUTE;
export const MAX_FAILS = 10;
/** How long each block lasts: the first, the second and every one after it. */
export const BLOCKS_MS: readonly number[] = [MINUTE, 15 * MINUTE, HOUR];
/** A block is "the next one" when it comes within this long of the end of the one before. Counted
 * from the end, not from the start: an hour-long block must not have forgotten itself when it ends. */
export const STRIKE_MEMORY_MS = HOUR;

/** Whom an address is counted as: an IPv6 by its /64. What is not an address is counted as it came. */
export function countedAs(addr: string): string {
  return addressKey(addr) ?? addr;
}

/** Milliseconds as the seconds of a `Retry-After`: never less than one. */
export function retryAfter(ms: number): number {
  return Math.max(1, Math.ceil(ms / 1000));
}

interface Strike {
  /** When each recent failure happened: at most `MAX_FAILS`, none older than the window. */
  hits: number[];
  /** How many blocks in a row this address has earned (0: none that still counts). */
  level: number;
  /** Until when it is blocked; 0 if it never was. */
  until: number;
}

export class Strikes {
  private readonly table = new Map<string, Strike>();
  private readonly cap: number;
  /** Until when there is no point in looking for room: the last look found none. */
  private fullUntil = 0;

  constructor(cap = MAX_TRACKED) {
    this.cap = cap;
  }

  get size(): number {
    return this.table.size;
  }

  /** For how long this address is still blocked, in milliseconds; 0: it is not. */
  blocked(key: string, now: number): number {
    const entry = this.table.get(key);
    return entry && entry.until > now ? entry.until - now : 0;
  }

  /** One more failure from this address. While it is blocked nothing is added: the block neither
   * grows nor is renewed by insisting, it just has to be waited out. */
  fail(key: string, now: number): void {
    let entry = this.table.get(key);
    if (entry && entry.until > now) return;
    if (!entry) {
      entry = { hits: [], level: 0, until: 0 };
      this.table.set(key, entry);
    }
    entry.hits = entry.hits.filter((at) => now - at < FAIL_WINDOW_MS);
    entry.hits.push(now);
    if (entry.hits.length >= MAX_FAILS) {
      const again = entry.level > 0 && now - entry.until < STRIKE_MEMORY_MS;
      entry.level = again ? Math.min(entry.level + 1, BLOCKS_MS.length) : 1;
      entry.until = now + BLOCKS_MS[entry.level - 1];
      entry.hits = [];
    }
    if (this.table.size > this.cap) this.shrink(key, now);
  }

  /** Does this entry still say anything? */
  private live(entry: Strike, now: number): boolean {
    if (entry.until > now) return true;
    if (entry.level > 0 && now - entry.until < STRIKE_MEMORY_MS) return true;
    entry.hits = entry.hits.filter((at) => now - at < FAIL_WINDOW_MS);
    return entry.hits.length > 0;
  }

  /** Forget what no longer says anything. */
  sweep(now: number): void {
    for (const [key, entry] of this.table) if (!this.live(entry, now)) this.table.delete(key);
  }

  /** Over the cap: first what is stale; then the oldest addresses that are merely being counted, down
   * to nine tenths of the cap (so that the next failures do not each pay for a sweep); then the oldest
   * that were blocked once and are not now. An address that is blocked right now is never forgotten:
   * flooding the table must not be a way to unblock it. If the table is full of those, it is the
   * newcomer that is not remembered. */
  private shrink(newcomer: string, now: number): void {
    if (now < this.fullUntil) return this.unremember(newcomer, now);
    this.sweep(now);
    if (this.table.size <= this.cap) return;
    const target = Math.floor(this.cap * 0.9);
    for (const [key, entry] of this.table) {
      if (this.table.size <= target) return;
      if (entry.until <= now && entry.level === 0 && key !== newcomer) this.table.delete(key);
    }
    for (const [key, entry] of this.table) {
      if (this.table.size <= target) return;
      if (entry.until <= now && key !== newcomer) this.table.delete(key);
    }
    if (this.table.size > this.cap) {
      this.fullUntil = now + FULL_REST_MS;
      this.unremember(newcomer, now);
    }
  }

  private unremember(newcomer: string, now: number): void {
    const entry = this.table.get(newcomer);
    if (entry && entry.until <= now) this.table.delete(newcomer);
  }
}

interface Spent {
  start: number;
  n: number;
}

/** So many requests per key (an address, or a device) in a window. A fixed window: one number per key,
 * nothing more. */
export class Budget {
  private readonly table = new Map<string, Spent>();
  private readonly limit: number;
  private readonly windowMs: number;
  private readonly cap: number;
  /** Until when there is no point in looking for room: the last look found none. */
  private fullUntil = 0;

  constructor(limit: number, windowMs = MINUTE, cap = MAX_TRACKED) {
    this.limit = limit;
    this.windowMs = windowMs;
    this.cap = cap;
  }

  get size(): number {
    return this.table.size;
  }

  /** Spend one. 0: go ahead. Otherwise, the milliseconds until this key may ask again. */
  take(key: string, now: number): number {
    const entry = this.table.get(key);
    if (!entry || now - entry.start >= this.windowMs) {
      this.table.delete(key); // so that the Map's order is the order of the windows
      this.table.set(key, { start: now, n: 1 });
      if (this.table.size > this.cap) this.shrink(key, now);
      return 0;
    }
    if (entry.n >= this.limit) return entry.start + this.windowMs - now;
    entry.n += 1;
    return 0;
  }

  sweep(now: number): void {
    for (const [key, entry] of this.table) if (now - entry.start >= this.windowMs) this.table.delete(key);
  }

  /** Over the cap: what is stale, then the oldest addresses that still have budget left. One that has
   * spent it all is kept, so that it stays refused; if the table is full of those, the newcomer is not
   * remembered (and is served: this sheds load, it guards no secret). */
  private shrink(newcomer: string, now: number): void {
    if (now < this.fullUntil) return void this.table.delete(newcomer);
    this.sweep(now);
    if (this.table.size <= this.cap) return;
    const target = Math.floor(this.cap * 0.9);
    for (const [key, entry] of this.table) {
      if (this.table.size <= target) return;
      if (entry.n < this.limit && key !== newcomer) this.table.delete(key);
    }
    if (this.table.size > this.cap) {
      this.fullUntil = now + FULL_REST_MS;
      this.table.delete(newcomer);
    }
  }
}

export const DOOR_FAILS = 5;
export const DOOR_LOCK_MS = 15 * MINUTE;
export const DOOR_LOCK_AGAIN_MS = HOUR;
export const DOOR_MEMORY_MS = DAY;

interface Lock {
  fails: number;
  /** When it was last locked; 0: never. */
  lockedAt: number;
  until: number;
}

/** Failed door proofs per device. Five and that device's door is locked for a quarter of an hour; five
 * more within a day of that, an hour each time. This is what stops whoever copied a browser's profile
 * (a valid `A`, no fingerprint) from hammering the door: the address-level block cannot, because it
 * never applies to a valid `A`.
 *
 * Only devices that exist get here (the proof comes after a valid hello), so the table is bounded by
 * the number of devices; `forget` is called when one is removed. */
export class DoorLocks {
  private readonly table = new Map<string, Lock>();

  get size(): number {
    return this.table.size;
  }

  /** For how long this device's door is still locked, in milliseconds; 0: it is not. */
  locked(dev: string, now: number): number {
    const entry = this.table.get(dev);
    return entry && entry.until > now ? entry.until - now : 0;
  }

  fail(dev: string, now: number): void {
    let entry = this.table.get(dev);
    if (!entry) {
      entry = { fails: 0, lockedAt: 0, until: 0 };
      this.table.set(dev, entry);
    }
    entry.fails += 1;
    if (entry.fails < DOOR_FAILS) return;
    const again = entry.lockedAt > 0 && now - entry.lockedAt < DOOR_MEMORY_MS;
    entry.fails = 0;
    entry.lockedAt = now;
    entry.until = now + (again ? DOOR_LOCK_AGAIN_MS : DOOR_LOCK_MS);
  }

  /** A proof was good: the count starts again. That it was locked today is not forgotten. */
  pass(dev: string): void {
    const entry = this.table.get(dev);
    if (!entry) return;
    if (entry.lockedAt === 0) this.table.delete(dev);
    else entry.fails = 0;
  }

  forget(dev: string): void {
    this.table.delete(dev);
  }

  sweep(now: number): void {
    for (const [dev, entry] of this.table) {
      if (entry.until <= now && entry.fails === 0 && now - entry.lockedAt >= DOOR_MEMORY_MS) this.table.delete(dev);
    }
  }
}
