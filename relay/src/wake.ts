/** Waking the computer from the network (Wake-on-LAN).
 *
 * The relay runs in a container on a Docker network: a broadcast it sent would never leave the host. So
 * the relay only leaves a request in a folder (`<data>/wake/`), and this file, run as its own small
 * service with the host's network (`bun src/wake.ts`, the `wake` service of docker-compose.yml), reads
 * the folder and sends the magic packet onto the home's network. It listens on nothing, holds no secret
 * and does one thing: what it sends is six bytes 0xff and the computer's MAC sixteen times, to the
 * broadcast address of a private network.
 *
 * What it believes is checked twice, here and in the relay: a MAC of one machine (not a group address)
 * and, as destination, a private IPv4 network's broadcast or 255.255.255.255. A request older than two
 * minutes is thrown away: a computer must not switch itself on hours after someone asked, because this
 * service happened to be stopped then. */

import { mkdir, readdir, readFile, rename, unlink, writeFile } from "node:fs/promises";
import { join } from "node:path";

export const RE_MAC = /^[0-9a-f]{12}$/;
/** How old a request may be when it is read. */
export const WAKE_STALE_MS = 2 * 60_000;

export interface WakeTarget {
  mac: string;
  to: string;
}

/** A private IPv4 address (10/8, 172.16/12, 192.168/16) or the limited broadcast. Nothing else: the
 * packet must not be sendable to somebody else's network. */
export function privateIPv4(text: string): boolean {
  if (text === "255.255.255.255") return true;
  const m = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(text);
  if (!m) return false;
  const [a, b, c, d] = m.slice(1).map(Number);
  if ([a, b, c, d].some((x) => x > 255) || m.slice(1).some((x) => x.length > 1 && x.startsWith("0"))) return false;
  return a === 10 || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168);
}

/** What the computer said, checked; null if any of it is not what it should be. */
export function wakeTarget(value: unknown): WakeTarget | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const v = value as Record<string, unknown>;
  const mac = typeof v.mac === "string" ? v.mac.toLowerCase().replace(/[:-]/g, "") : "";
  const to = typeof v.to === "string" ? v.to : "";
  if (!RE_MAC.test(mac) || mac === "000000000000") return null;
  if (parseInt(mac.slice(0, 2), 16) & 1) return null; // a group address: it would wake whoever listens
  if (!privateIPv4(to)) return null;
  return { mac, to };
}

export function magicPacket(mac: string): Uint8Array {
  const out = new Uint8Array(6 + 16 * 6).fill(0xff);
  const bytes = mac.match(/../g)!.map((x) => parseInt(x, 16));
  for (let i = 0; i < 16; i++) out.set(bytes, 6 + i * 6);
  return out;
}

/** The relay's half: leave the request where the sender will find it. One file per computer, so that
 * asking twice does not wake it twice. Never throws. */
export async function requestWake(dir: string, pc: string, target: WakeTarget, now: number): Promise<boolean> {
  try {
    await mkdir(dir, { recursive: true });
    const file = join(dir, `${pc}.json`);
    const tmp = `${file}.tmp`;
    await writeFile(tmp, JSON.stringify({ pc, mac: target.mac, to: target.to, at: now }));
    await rename(tmp, file);
    return true;
  } catch {
    return false;
  }
}

type Send = (packet: Uint8Array, to: string) => Promise<void>;

/** One look at the folder: send what is fresh, drop everything. Returns the MACs it woke. */
export async function sweepWakes(dir: string, send: Send, now: number, log: (line: string) => void): Promise<string[]> {
  let names: string[];
  try {
    names = await readdir(dir);
  } catch {
    return [];
  }
  const woke: string[] = [];
  for (const name of names) {
    if (!/^[0-9a-f]{12}\.json$/.test(name)) continue;
    const file = join(dir, name);
    let raw: unknown = null;
    try {
      raw = JSON.parse(await readFile(file, "utf8"));
    } catch { /* unreadable: dropped below */ }
    try {
      await unlink(file);
    } catch {
      continue; // somebody else took it
    }
    const target = wakeTarget(raw);
    const at = raw && typeof raw === "object" ? Number((raw as Record<string, unknown>).at) : NaN;
    if (!target || !Number.isFinite(at)) {
      log(`encender: petición ${name} mal formada, descartada`);
      continue;
    }
    if (now - at > WAKE_STALE_MS || at - now > 60_000) {
      log(`encender: petición ${name} de hace ${Math.round((now - at) / 1000)} s, descartada`);
      continue;
    }
    const packet = magicPacket(target.mac);
    const where = target.to === "255.255.255.255" ? [target.to] : [target.to, "255.255.255.255"];
    try {
      for (let round = 0; round < 3; round++) for (const to of where) await send(packet, to);
      woke.push(target.mac);
      log(`encender: paquete mágico a ${target.mac} por ${where.join(" y ")}`);
    } catch (error) {
      log(`encender: no se pudo mandar a ${target.mac}: ${(error as Error).message}`);
    }
  }
  return woke;
}

async function main(): Promise<void> {
  const dgram = await import("node:dgram");
  const dir = process.env.ORQ_WAKE_DIR || "/wake";
  const log = (line: string): void => console.log(`[orq-wake] ${line}`);
  const socket = dgram.createSocket("udp4");
  await new Promise<void>((resolve) => socket.bind(0, () => resolve()));
  socket.setBroadcast(true);
  const send: Send = (packet, to) => new Promise((resolve, reject) => {
    socket.send(packet, 9, to, (error) => (error ? reject(error) : resolve()));
  });
  log(`mirando ${dir}`);
  for (;;) {
    await sweepWakes(dir, send, Date.now(), log);
    await new Promise((resolve) => setTimeout(resolve, 1000));
  }
}

if ((import.meta as { main?: boolean }).main) void main();
