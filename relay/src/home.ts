/** Two questions about where a request comes from, both answered by following a name in the DNS.
 *
 * **"Only from home or the VPN"** (`ORQ_RELAY_HOME`). The router does hairpin NAT, so a phone on the home
 * WiFi reaches the gateway with the home's *public* address: an `allow` for private ranges is not
 * enough, and that public address changes. The relay resolves the name that follows it (the dynamic DNS
 * name of the house) once a minute and lets in that address, loopback and the private ranges (the VPN's
 * peers, the containers next door). An IPv6 home is matched by its /64: the phone and the router share
 * the network, not the address.
 *
 * **"Is this peer the gateway?"** (`ORQ_RELAY_PROXY`). The gateway writes the client's real address in
 * `X-Real-IP`, but so can anybody who reaches the relay directly, and the network it listens on is
 * shared with every other container of the hub. The header is believed only when the socket's peer is
 * the gateway.
 */

import { lookup, resolve4, resolve6 } from "node:dns/promises";
import { canonicalIp, inNet, isLocal, keyOf, parseIp, parseNet, spell } from "./ip.ts";
import type { Net } from "./ip.ts";

export { canonicalIp, isLocal, parseIp } from "./ip.ts";

/** Every address a name has right now. Throws, or returns nothing, when it cannot be resolved. */
export type Resolver = (name: string) => Promise<string[]>;

const giveUp = <T>(work: Promise<T>, ms: number): Promise<T> =>
  new Promise<T>((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error("sin respuesta")), ms);
    work.then(
      (value) => {
        clearTimeout(timer);
        resolve(value);
      },
      (error) => {
        clearTimeout(timer);
        reject(error);
      },
    );
  });

/** Asks the DNS servers directly (a fresh answer each time); the system's resolver only as a fallback. */
export const systemResolver: Resolver = async (name) => {
  const answers = await Promise.allSettled([giveUp(resolve4(name), 8000), giveUp(resolve6(name), 8000)]);
  const found: string[] = [];
  for (const answer of answers) if (answer.status === "fulfilled") found.push(...answer.value);
  if (found.length > 0) return found;
  const listed = await giveUp(lookup(name, { all: true }), 8000);
  return listed.map((entry) => entry.address);
};

/** A name whose addresses are followed: asked again every minute, the last good answer kept. */
class Followed {
  /** What the name resolved to last, as bytes. Empty until the first good answer. */
  addresses: Uint8Array[] = [];
  private readonly name: string;
  private readonly resolve: Resolver;
  private readonly log: (line: string) => void;
  private readonly what: string;
  private readonly unknown: string;
  private timer: ReturnType<typeof setInterval> | null = null;

  /** `what` names it in the log; `unknown` says what happens while there is no answer at all. */
  constructor(name: string, resolve: Resolver, log: (line: string) => void, what: string, unknown: string) {
    this.name = name;
    this.resolve = resolve;
    this.log = log;
    this.what = what;
    this.unknown = unknown;
  }

  /** Resolve the name again. A failure, or an empty answer, keeps what was known. */
  async refresh(): Promise<void> {
    let found: Uint8Array[] = [];
    const literal = parseIp(this.name);
    try {
      const answers = literal ? [this.name] : await this.resolve(this.name);
      found = answers.map((address) => parseIp(address)).filter((bytes): bytes is Uint8Array => bytes !== null);
    } catch {
      found = [];
    }
    if (found.length === 0) {
      this.log(`${this.what}: ${this.name} no se pudo resolver; ${this.addresses.length > 0 ? "sigue valiendo la última dirección" : this.unknown}`);
      return;
    }
    const before = this.addresses.map(spell).sort().join(", ");
    const after = found.map(spell).sort().join(", ");
    this.addresses = found;
    if (before !== after) this.log(`${this.what}: ${this.name} es ${after}`);
  }

  start(everyMs: number): void {
    this.stop();
    this.timer = setInterval(() => void this.refresh(), everyMs);
    (this.timer as { unref?: () => void }).unref?.();
  }

  stop(): void {
    if (this.timer !== null) clearInterval(this.timer);
    this.timer = null;
  }
}

export class HomeFilter {
  private readonly followed: Followed;

  constructor(name: string, resolve: Resolver = systemResolver, log: (line: string) => void = () => {}) {
    this.followed = new Followed(name, resolve, log, "filtro de casa", "solo entran redes privadas");
  }

  /** Resolve the name again. A failure, or an empty answer, keeps the last good one. */
  refresh(): Promise<void> {
    return this.followed.refresh();
  }

  /** May this client come in? An address that cannot be read is nobody's. */
  allows(address: string | null | undefined): boolean {
    const bytes = parseIp(address);
    if (!bytes) return false;
    if (isLocal(bytes)) return true;
    const key = keyOf(bytes); // an IPv6 by its /64
    return this.followed.addresses.some((home) => keyOf(home) === key);
  }

  /** Keep the answer fresh (the caller awaits the first `refresh`): every minute. */
  start(everyMs = 60_000): void {
    this.followed.start(everyMs);
  }

  stop(): void {
    this.followed.stop();
  }
}

/** Which socket peers are the gateway, whose `X-Real-IP` is to be believed. */
export class ProxyTrust {
  /** A fixed address or network (`10.10.0.5`, `10.10.0.0/16`); null when a name is followed instead. */
  private readonly net: Net | null;
  private readonly followed: Followed | null;
  private asked = 0;

  constructor(spec: string, resolve: Resolver = systemResolver, log: (line: string) => void = () => {}) {
    this.net = parseNet(spec);
    this.followed = this.net ? null : new Followed(spec, resolve, log, "gateway", "no se cree ningún X-Real-IP");
  }

  async refresh(): Promise<void> {
    if (this.followed) await this.followed.refresh();
  }

  /** Is this socket's peer the gateway? Compared exactly: the gateway is one machine, not a network
   * (unless a network was given). */
  trusts(peer: string | null | undefined): boolean {
    const bytes = parseIp(peer);
    if (!bytes) return false;
    if (this.net) return inNet(this.net, bytes);
    const text = spell(bytes);
    return this.followed !== null && this.followed.addresses.some((address) => spell(address) === text);
  }

  /** A peer that is not the known gateway spoke like one: perhaps the gateway restarted with another
   * address. Ask again now, without waiting for the minute (but not more than once every 5 s). */
  recheck(): void {
    if (!this.followed || Date.now() - this.asked < 5000) return;
    this.asked = Date.now();
    void this.followed.refresh();
  }

  start(everyMs = 60_000): void {
    this.followed?.start(everyMs);
  }

  stop(): void {
    this.followed?.stop();
  }
}
