/** What the relay knows and decides: who may talk, which sessions exist, who is watching each one and
 * where every message goes.
 *
 * Nothing here touches a socket, a file or HTTP. The transport hands in plain values and two small
 * interfaces (`Conn`, one phone's socket; `PcStream`, one computer's open response), and time comes
 * from a `Clock`, so all of it runs the same under Bun, where the relay lives, and under Node, where
 * its tests can run on a computer without Bun.
 *
 * The relay decides nothing about the project and, since version 2 of the protocol, cannot read any of
 * it either: what the computer and the phones say to each other travels in sealed envelopes, closed
 * with keys the relay never sees. It forwards them, keeps the last picture of each session and the
 * notices that wait, and that is all it can do with them. What it does guard is its own door: the
 * computer's token, each phone's credential (`A`, of which it only keeps the SHA-256), that a phone
 * only reaches the sessions of the computer that paired it, and that whoever comes in with that
 * credential also holds the phone (section 10 of the protocol, checked in `door.ts`).
 */

import { createHash, timingSafeEqual } from "node:crypto";
import { assertedKey, checkAssert, checkRegister, toBase64url } from "./door.ts";
import type { DoorAlg, DoorKey, DoorKind } from "./door.ts";
import { countedAs, DoorLocks, retryAfter, Strikes } from "./limits.ts";
import type { Db } from "./store.ts";
import { wakeTarget } from "./wake.ts";
import type { WakeTarget } from "./wake.ts";

export const VERSION = 2;

export const RE_PC = /^[0-9a-f]{12}$/;
export const RE_DEV = /^[0-9a-f]{12}$/;
export const RE_SID = /^[A-Za-z0-9_-]{8,64}$/;
export const RE_KEY = /^[0-9a-f]{64}$/;
/** The identifier of a key of the house. */
export const RE_KID = /^[0-9a-f]{8}$/;
const RE_HASH = /^[0-9a-f]{64}$/;
const RE_A = /^[A-Za-z0-9_-]{43}$/;
const RE_SIG = /^[0-9a-fA-F]{64}$/;
/** `<D>.<A>`, or `<D>.<A>.<pass>`. */
const RE_CREDENTIAL = /^([0-9a-f]{12})\.([A-Za-z0-9_-]{43})(?:\.([A-Za-z0-9_-]{43}))?$/;
/** An envelope's `k`: `<kid>.<boot>`. */
const RE_ENVELOPE_KEY = /^[0-9a-f]{8}\.[0-9a-f]{16}$/;
/** Anything sealed: base64url without padding. */
const RE_SEALED = /^[A-Za-z0-9_-]+$/;
/** The key of the house (32 bytes) sealed for one phone: 12 + 32 + 16 bytes, which is 80 characters. */
const RE_WRAP = /^[A-Za-z0-9_-]{80}$/;
/** A notice's outer `id`: opaque (an HMAC the computer makes of the real one, which names the ticket). */
const RE_NOTICE_ID = /^[0-9a-f]{32}$/;

/** Sizes the protocol sets, in bytes. Each is enforced while reading, by whoever reads. */
export const LIMITS = {
  frame: 256 * 1024,
  send: 8 * 1024 * 1024,
  file: 520 * 1024 * 1024,
  voice: 25 * 1024 * 1024,
  app: 64 * 1024 * 1024,
} as const;

/** Sealed things, in characters of base64url. The shortest possible seal is a nonce and a tag (28
 * bytes). What the relay *keeps* has a ceiling of its own, well above what the computer sends: a card is
 * two short names, a notice a title and a paragraph, a picture up to 700 KB. */
export const SEALED = {
  min: 38,
  card: 4096,
  notice: 32 * 1024,
  snapshot: 1_400_000,
} as const;

const HELLO_MS = 3_000; // a socket that has not said hello by then is closed
const DOOR_MS = 120_000; // a challenge is good for this long
const REGISTER_S = 10 * 60; // a new phone has this long after pairing to register its door key
const OFFLINE_MS = 5_000; // a session without its stream for this long is "sin conexión"
const PING_MS = 20_000;
// The computer says something at least every 20 s (an empty `/pc/send` when it has nothing to say).
// This long without a word and it is gone, whatever its stream looks like: a connection to a computer
// that lost power or network stays "open" for minutes, and writing into it "works".
const STALE_MS = 60_000;
const MAX_WAITING = 128; // sockets that have not said hello: over this, the oldest one goes
const MAX_WAITING_EACH = 8; // and per address (or per device, for one that came vouched for): the same
const MAX_SOCKETS = 256; // phones connected: all, and per device (tabs)
const MAX_SOCKETS_EACH = 8;
const MAX_DEVICES = 100;
const MAX_PAIRINGS = 20;
const MAX_MSGS = 5000;
const MAX_PUSH_EACH = 8;
const MAX_PASSES_EACH = 16; // live passes per device: one per browser profile is the norm
const MAX_NOTICES_EACH = 200; // notices kept per device, delivered or not
const MAX_POLLS = 256; // `GET /notices?wait=` held open: all, and per device
const MAX_POLLS_EACH = 2;
/** The longest a `GET /notices?wait=` is held, in seconds. */
export const MAX_POLL_S = 50;
// A phone taps and types: more than this in ten seconds is not a person.
const FLOOD_MS = 10_000;
const FLOOD_FRAMES = 100;
const FLOOD_CHARS = 2 * 1024 * 1024;
const SAVE_SEEN_S = 30; // `seen` moves with every message; it is written this often at most
const NOTICE_KEEP_S = 30 * 24 * 60 * 60;
const NOTICE_DELIVERED_KEEP_S = 7 * 24 * 60 * 60;
/** The close code that tells a phone "the key of the house changed: connect again and take the new one". */
export const CLOSE_ROTATED = 4001;
/** The close code that tells a phone "your pass has expired: connect again and go through the door". */
export const CLOSE_EXPIRED = 4002;
/** The longest a timer can be set for (2^31 - 1 ms); a pass may outlive it. */
const MAX_TIMER_MS = 2_147_483_647;

/** What a person reads on the phone. */
const TEXT = {
  unauthorized: "Este teléfono no está emparejado con el relé.",
  removed: "Este teléfono ya no está emparejado.",
  version: "La app y el relé hablan versiones distintas del protocolo. Recarga la página o actualiza la app.",
  expired: "El código de emparejamiento ha caducado. Genera otro con «orq rc».",
  busy: "Hay demasiadas conexiones abiertas con este teléfono. Cierra alguna pestaña.",
  limited: "Demasiados intentos fallidos desde esta red. Espera un poco y vuelve a probar.",
  door: "No se pudo comprobar la huella o el bloqueo de este teléfono.",
  doorTimeout: "Se acabó el tiempo para pasar la puerta. Vuelve a intentarlo.",
  noPc: "El ordenador no está conectado.",
  notWatching: "Esta orden es para una sesión que no estás mirando.",
  malformed: "La orden no llegó entera.",
  wakeNone: "Este relé no sabe encender este ordenador. En el PC: orq rc wake on.",
  wakeOn: "El ordenador ya está encendido.",
  forgetUnknown: "Esa sesión ya no está en la lista.",
  forgetOnline: "Esa sesión está abierta: ciérrala primero.",
  wakeFailed: "El relé no pudo mandar la señal de encendido.",
} as const;

/** How long after waking a computer the same one is not woken again: a second press is the same request. */
const WAKE_AGAIN_MS = 20_000;

const doorLockedText = (ms: number): string =>
  `Demasiados intentos fallidos en la puerta de este teléfono. Está bloqueada: vuelve a probar en ${Math.max(1, Math.ceil(ms / 60_000))} min.`;

const PING = JSON.stringify({ t: "ping" });

/** One phone's socket, as the transport offers it. Neither call may throw. */
export interface Conn {
  send(text: string): void;
  close(code: number, reason: string): void;
}

/** One computer's stream: a response that stays open and takes a JSON object per line. */
export interface PcStream {
  write(line: string): void;
  close(): void;
}

/** Time, so the tests can move it. `now` is milliseconds since 1970. */
export interface Clock {
  now(): number;
  setTimeout(fn: () => void, ms: number): unknown;
  clearTimeout(handle: unknown): void;
}

export const systemClock: Clock = {
  now: () => Date.now(),
  setTimeout: (fn, ms) => {
    const timer = setTimeout(fn, ms);
    (timer as { unref?: () => void }).unref?.(); // a pending timer does not keep the process alive
    return timer;
  },
  clearTimeout: (handle) => clearTimeout(handle as ReturnType<typeof setTimeout>),
};

export interface Device {
  id: string;
  pc: string;
  /** SHA-256 of `A`, in hexadecimal. `A` itself is never stored. */
  auth: string;
  name: string;
  /** The key of the house, sealed for this phone by the computer. */
  wrap: string;
  /** When a phone completed the pairing, until the computer lists it as a device; then null. */
  paired_at: number | null;
  /** When it completed its pairing on this relay, for good; null if it never did (the computer declared
   * it to a relay that had not seen it pair). */
  paired: number | null;
}

export interface SessionInfo {
  sid: string;
  pc: string;
  /** The key of the house its card is sealed with. */
  kid: string;
  /** Its name and project, sealed: the relay hands it out and cannot read it. */
  card: string;
  online: boolean;
  /** Since when it is online, or offline (seconds). */
  since: number;
  /** The last sign of life from the computer (seconds). */
  seen: number;
}

/** A notice as the relay keeps it and hands it over: an envelope it cannot open. */
export interface SealedNotice {
  id: string;
  sid: string;
  at: number;
  k: string;
  c: string;
}

export interface Paired {
  id: string;
  name: string;
  at: number;
}

/** The key of the house, as a phone is given it. */
export interface HouseKey {
  pc: string;
  kid: string;
  wrap: string;
}

export type Fail = { ok: false; status: number; error: string };
/** That address has failed too often; `limited` is the seconds to put in `Retry-After`. */
export type Limited = { limited: number };

/** A `GET /notices` that may wait. `cancel`: the phone went away; nothing is handed over. */
export interface Poll {
  result: Promise<SealedNotice[]>;
  cancel(): void;
}

interface DoorState {
  challenge: string;
  mayRegister: boolean;
  /** A reply is being checked: the challenge is spent, and nothing else is listened to. */
  checking: boolean;
}

/** A phone's socket and what the relay knows about it. Opaque to the transport. */
export interface Sock {
  conn: Conn;
  addr: string;
  /** Whose place it takes while it has not said hello: its address, or the device whose credential
   * came with the upgrade (`vouched`). */
  place: string;
  vouched: boolean;
  /** It has not said a valid hello yet. */
  waiting: boolean;
  /** Its device, while it stands at the door: its credential was good, the proof is yet to come. */
  pending: Device | null;
  door: DoorState | null;
  dev: Device | null; // null until it is in
  sid: string | null; // the session it is watching
  open: boolean;
  timer: unknown;
  windowStart: number;
  frames: number;
  chars: number;
}

interface Session extends SessionInfo {
  saved: number; // the `seen` that is on disk
  alive: number; // the last sign of life, in milliseconds (`seen` is the same moment, in seconds)
  stream: PcStream | null;
  offline: unknown; // the 5 s timer
  ping: unknown;
  stale: unknown; // the 60 s timer
  watchers: Set<Sock>;
}

interface Envelope {
  as: "snapshot" | "notice" | null;
  id: string | null;
  k: string;
  c: string;
}

/** An order that came by HTTP (`POST /order`, from a notice's button): it waits for the computer's
 * first envelope for that device, which the phone opens and checks is its `result`. */
interface Asker {
  sid: string;
  dev: string;
  timer: unknown;
  done(reply: string | null): void;
}

interface Waiter {
  dev: string;
  timer: unknown;
  /** Answer it: with what waits for the device, or with nothing. */
  done(take: boolean): void;
}

export interface RelayOptions {
  db: Db;
  token: string;
  clock: Clock;
  /** Is there a voice service? (`welcome.voice`) */
  voice: boolean;
  /** The VAPID public key (`welcome.push`). */
  pushKey: string;
  /** The door: the relay's host name and origin, and how many hours a pass is good for. null: off. */
  door?: { rp: string; origin: string; hours: number } | null;
  /** The published Android app, if any (`welcome.app`). */
  app?: () => { code: number; name: string } | null;
  /** Random bytes; the system's by default. */
  random?: (bytes: number) => Uint8Array;
  /** How a computer is woken from the network (`wake.ts`); null or absent: it is not. */
  wake?: ((pc: string, target: WakeTarget) => Promise<boolean>) | null;
  log?: (line: string) => void;
}

const fail = (status: number, error: string): Fail => ({ ok: false, status, error });
const bad = (): Fail => fail(400, "bad_request");
/** The computer speaks another version of the protocol. */
const otherVersion = (): Fail => fail(426, "version");

function record(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null && !Array.isArray(value) ? (value as Record<string, unknown>) : null;
}

/** Something a person will read in one line: no control characters, bounded. */
function label(value: unknown, max: number): string {
  if (typeof value !== "string") return "";
  return [...value.replace(/[\u0000-\u001f\u007f-\u009f]+/g, " ").trim()].slice(0, max).join("");
}

/** Is this a sealed thing of at most `max` characters? Only its shape can be told: base64url, long
 * enough to hold a nonce and a tag, and of a length base64 can have. */
function sealed(value: unknown, max: number): value is string {
  return typeof value === "string" && value.length >= SEALED.min && value.length <= max && value.length % 4 !== 1 && RE_SEALED.test(value);
}

const ENVELOPE_FIELDS: ReadonlySet<string> = new Set(["t", "k", "c", "as", "id"]);

/** An envelope from the computer, exactly as the protocol draws it and nothing else: any other field
 * would be something said in the clear, and the relay does not carry those. */
function envelope(value: unknown): Envelope | null {
  const m = record(value);
  if (!m || m.t !== "x") return null;
  for (const field of Object.keys(m)) if (!ENVELOPE_FIELDS.has(field)) return null;
  if (typeof m.k !== "string" || !RE_ENVELOPE_KEY.test(m.k)) return null;
  if (m.as !== undefined && m.as !== "snapshot" && m.as !== "notice") return null;
  if (m.id !== undefined && (typeof m.id !== "string" || !RE_NOTICE_ID.test(m.id))) return null;
  const as = m.as === undefined ? null : m.as;
  const id = m.id === undefined ? null : (m.id as string);
  // A notice needs its id (without it a repeat could not be told from a new one), and nothing else has one.
  if ((as === "notice") !== (id !== null)) return null;
  if (!sealed(m.c, as === "notice" ? SEALED.notice : as === "snapshot" ? SEALED.snapshot : LIMITS.send)) return null;
  return { as, id, k: m.k, c: m.c };
}

/** An envelope as it goes to a phone: what came, plus the session it belongs to. */
function framed(e: Envelope, sid: string, cached: boolean): string {
  return JSON.stringify({ t: "x", ...(e.as ? { as: e.as } : {}), ...(e.id !== null ? { id: e.id } : {}), k: e.k, c: e.c, sid, ...(cached ? { cached: true } : {}) });
}

export function sha256hex(text: string): string {
  return createHash("sha256").update(text, "utf8").digest("hex");
}

/** Are two secrets the same? In constant time, and without telling how long either is: both are hashed
 * first, so `timingSafeEqual` always compares 32 bytes with 32 bytes. */
export function sameSecret(a: string, b: string): boolean {
  const x = createHash("sha256").update(a, "utf8").digest();
  const y = createHash("sha256").update(b, "utf8").digest();
  return timingSafeEqual(x, y);
}

const DEVICE_COLUMNS = "id, pc, auth, name, wrap, paired_at, paired";

export class Relay {
  /** Called with the devices that have a new notice waiting: time to push. */
  onNotice: ((devs: string[]) => void) | null = null;

  private readonly db: Db;
  private readonly token: string;
  private readonly clock: Clock;
  private readonly voice: boolean;
  private readonly pushKey: string;
  private readonly door: { rp: string; origin: string; hours: number } | null;
  private readonly app: () => { code: number; name: string } | null;
  private readonly random: (bytes: number) => Uint8Array;
  private readonly log: (line: string) => void;
  private readonly waker: ((pc: string, target: WakeTarget) => Promise<boolean>) | null;
  private readonly wokeAt = new Map<string, number>();
  private readonly sessions = new Map<string, Session>();
  private readonly socks = new Set<Sock>();
  private readonly waiting = new Map<string, number>(); // place -> sockets that have not said hello
  private waitingAll = 0;
  private readonly polls = new Set<Waiter>();
  private readonly askers = new Set<Asker>();
  // Two tables on purpose: a phone that guesses must not get the computer of the same house refused,
  // nor the other way round.
  private readonly pcFails = new Strikes();
  private readonly phoneFails = new Strikes();
  private readonly doorLocks = new DoorLocks();

  constructor(options: RelayOptions) {
    this.db = options.db;
    this.token = options.token;
    this.clock = options.clock;
    this.voice = options.voice;
    this.pushKey = options.pushKey;
    this.door = options.door ?? null;
    this.app = options.app ?? (() => null);
    this.random = options.random ?? ((bytes) => crypto.getRandomValues(new Uint8Array(bytes)));
    this.log = options.log ?? (() => {});
    this.waker = options.wake ?? null;
    // After a restart nobody is connected: every session is offline since it was last heard of.
    for (const row of this.db.all<SessionInfo>("SELECT sid, pc, kid, card, since, seen FROM sessions")) {
      this.sessions.set(row.sid, {
        ...row, online: false, since: row.seen, saved: row.seen, alive: row.seen * 1000, stream: null, offline: null, ping: null, stale: null, watchers: new Set(),
      });
    }
  }

  private seconds(): number {
    return Math.floor(this.clock.now() / 1000);
  }

  // ---- who is it ------------------------------------------------------------------------------

  /** Someone came without a valid credential. If their address has failed too often it is told to wait,
   * and nothing is added; otherwise this is one more failure for it.
   *
   * The block is only ever looked at here, *after* the credential turned out wrong: a house has one
   * public address for its computer and all its phones, and a block that refused everybody behind it
   * would let one of them lock the rest out. A secret of 256 bits is not guessed in ten tries a minute
   * nor in ten million; the block is there to shed noise, not to protect it. */
  private failed(table: Strikes, addr: string): "unauthorized" | Limited {
    const now = this.clock.now();
    const who = countedAs(addr);
    const left = table.blocked(who, now);
    if (left > 0) return { limited: retryAfter(left) };
    table.fail(who, now);
    return "unauthorized";
  }

  /** A phone's credential, looked at and nothing else: the device if it is good, null if it is not or
   * there is none. Nothing is counted and nobody is refused here. It is how the transport knows, before
   * anything is spent, whose budget a request spends: the device's, or its address's. The comparison is
   * the same constant-time one as everywhere, and what it says is nothing the route's own answer does
   * not say. */
  holds(credential: string | null): Device | null {
    const known = this.credential(credential);
    return known ? known.device : null;
  }

  /** A credential that was not good came with a request that was refused before any route looked at
   * it (its address had spent its budget): it is still one more failed attempt from that address. */
  wrongPhone(addr: string): void {
    this.failed(this.phoneFails, addr);
  }

  /** The computer's `Authorization` header. */
  authPc(authorization: string | null, addr: string): "ok" | "unauthorized" | Limited {
    const match = /^Bearer +(\S+)$/.exec((authorization ?? "").trim());
    // compared even when there is nothing to compare, so that the answer takes as long either way
    if (sameSecret(match ? match[1] : "", this.token) && match) return "ok";
    return this.failed(this.pcFails, addr);
  }

  private credential(credential: string | null): { device: Device; pass: string | null } | null {
    const match = RE_CREDENTIAL.exec(credential ?? "");
    const device = match ? this.device(match[1]) : null;
    // compared even when there is no such device, so that the answer takes as long either way
    const same = sameSecret(sha256hex(match ? match[2] : ""), device ? device.auth : "-");
    return match && device && same ? { device, pass: match[3] ?? null } : null;
  }

  /** A phone's credential, `<D>.<A>`, for what is safe to give to whoever holds just that: things that
   * are sealed (`GET /key`, `GET /notices`). A pass after it is neither needed nor looked at. */
  authPhone(credential: string | null, addr: string): Device | "unauthorized" | Limited {
    const known = this.credential(credential);
    return known ? known.device : this.failed(this.phoneFails, addr);
  }

  /** A phone's credential for everything else: `<D>.<A>.<pass>` with a pass of that device that has not
   * expired, or just `<D>.<A>` when the door is off. "door": the credential is good and the pass is
   * not; the phone has to pass the door again. `until` is when the pass expires (null: no door). */
  authSession(credential: string | null, addr: string): { device: Device; until: number | null } | "unauthorized" | "door" | Limited {
    const known = this.credential(credential);
    if (!known) return this.failed(this.phoneFails, addr);
    if (!this.door) return { device: known.device, until: null };
    const until = known.pass === null ? null : this.passUntil(known.device.id, known.pass);
    return until === null ? "door" : { device: known.device, until };
  }

  /** Is the door on? */
  get guarded(): boolean {
    return this.door !== null;
  }

  private device(id: string): Device | null {
    return this.db.get<Device>(`SELECT ${DEVICE_COLUMNS} FROM devices WHERE id = ?`, id);
  }

  /** The key of the house for this phone (`GET /key`, `welcome.key`). */
  keyFor(device: Device): HouseKey | null {
    const row = this.db.get<{ kid: string }>("SELECT kid FROM pcs WHERE pc = ?", device.pc);
    return row ? { pc: device.pc, kid: row.kid, wrap: device.wrap } : null;
  }

  /** May this device see this session? Only those of the computer that paired it. */
  canSee(device: Device, sid: string): boolean {
    const session = this.sessions.get(sid);
    return session !== undefined && session.pc === device.pc && sid.startsWith(`${device.pc}-`);
  }

  // ---- the computer ---------------------------------------------------------------------------

  /** `POST /pc/devices`: the whole list of one computer. Who is no longer on it is out, at once. A `kid`
   * other than the one it declared before is a rotation of the key of the house. */
  declareDevices(body: unknown): { ok: true; paired: Paired[] } | Fail {
    const b = record(body);
    if (!b) return bad();
    if (b.v !== VERSION) return otherVersion();
    const pc = b.pc;
    const kid = b.kid;
    const devices = b.devices === undefined ? [] : b.devices;
    const pairings = b.pairings === undefined ? [] : b.pairings;
    if (typeof pc !== "string" || !RE_PC.test(pc) || typeof kid !== "string" || !RE_KID.test(kid)) return bad();
    if (!Array.isArray(devices) || !Array.isArray(pairings)) return bad();
    if (devices.length > MAX_DEVICES || pairings.length > MAX_PAIRINGS) return bad();

    const wanted = new Map<string, { auth: string; name: string; wrap: string }>();
    for (const item of devices) {
      const d = record(item);
      if (!d || typeof d.id !== "string" || !RE_DEV.test(d.id) || typeof d.auth !== "string" || !RE_HASH.test(d.auth)) return bad();
      if (typeof d.wrap !== "string" || !RE_WRAP.test(d.wrap)) return bad();
      wanted.set(d.id, { auth: d.auth, name: label(d.name, 60) || "Teléfono", wrap: d.wrap });
    }
    const offered = new Map<string, { auth: string; expires: number; wrap: string }>();
    for (const item of pairings) {
      const p = record(item);
      if (!p || typeof p.id !== "string" || !RE_DEV.test(p.id) || typeof p.auth !== "string" || !RE_HASH.test(p.auth)) return bad();
      if (typeof p.wrap !== "string" || !RE_WRAP.test(p.wrap)) return bad();
      if (typeof p.expires !== "number" || !Number.isSafeInteger(Math.floor(p.expires))) return bad();
      if (!wanted.has(p.id)) offered.set(p.id, { auth: p.auth, expires: Math.floor(p.expires), wrap: p.wrap });
    }
    // An id names one phone of one computer: another computer's is not taken over.
    for (const id of [...wanted.keys(), ...offered.keys()]) {
      const owners = this.db.all<{ pc: string }>("SELECT pc FROM devices WHERE id = ? UNION ALL SELECT pc FROM pairings WHERE id = ?", id, id);
      if (owners.some((owner) => owner.pc !== pc)) return fail(409, "conflict");
    }

    const now = this.seconds();
    const before = this.db.get<{ kid: string }>("SELECT kid FROM pcs WHERE pc = ?", pc);
    const rotated = before !== null && before.kid !== kid;
    const paired: Paired[] = [];
    const out: string[] = []; // devices to disconnect: removed, or with a new credential
    this.db.tx(() => {
      this.db.run("INSERT INTO pcs (pc, kid) VALUES (?, ?) ON CONFLICT (pc) DO UPDATE SET kid = excluded.kid", pc, kid);
      const known = new Set<string>();
      for (const row of this.db.all<Device>(`SELECT ${DEVICE_COLUMNS} FROM devices WHERE pc = ?`, pc)) {
        const declared = wanted.get(row.id);
        const offer = offered.get(row.id);
        if (declared) {
          known.add(row.id);
          if (declared.auth !== row.auth) {
            // Another credential under the same id is another phone: nothing of the old one's door is
            // its, and it has not paired here.
            out.push(row.id);
            this.forgetDoor(row.id);
            this.db.run("UPDATE devices SET paired = NULL WHERE id = ?", row.id);
          }
          this.db.run("UPDATE devices SET auth = ?, name = ?, wrap = ?, paired_at = NULL WHERE id = ?", declared.auth, declared.name, declared.wrap, row.id);
        } else if (row.paired_at !== null && offer && offer.auth === row.auth) {
          // a phone completed this pairing and the computer does not know yet: it stays, and is told
          known.add(row.id);
          this.db.run("UPDATE devices SET wrap = ? WHERE id = ?", offer.wrap, row.id);
          paired.push({ id: row.id, name: row.name, at: row.paired_at });
        } else {
          out.push(row.id);
          this.db.run("DELETE FROM devices WHERE id = ?", row.id);
          this.db.run("DELETE FROM push WHERE dev = ?", row.id);
          this.db.run("DELETE FROM notices WHERE dev = ?", row.id);
          this.forgetDoor(row.id);
        }
      }
      for (const [id, declared] of wanted) {
        if (!known.has(id)) {
          this.db.run(
            "INSERT INTO devices (id, pc, auth, name, wrap, paired_at, paired, created) VALUES (?, ?, ?, ?, ?, NULL, NULL, ?)",
            id, pc, declared.auth, declared.name, declared.wrap, now);
          known.add(id);
        }
      }
      this.db.run("DELETE FROM pairings WHERE pc = ?", pc);
      for (const [id, offer] of offered) {
        if (!known.has(id)) this.db.run("INSERT INTO pairings (id, pc, auth, wrap, expires) VALUES (?, ?, ?, ?, ?)", id, pc, offer.auth, offer.wrap, offer.expires);
      }
      if (rotated) {
        // What was kept is sealed with the key that is being retired, which a revoked phone still holds.
        this.db.run("UPDATE sessions SET snapshot = NULL, snapshot_at = NULL WHERE pc = ?", pc);
        this.db.run("DELETE FROM notices WHERE dev IN (SELECT id FROM devices WHERE pc = ?) OR sid IN (SELECT sid FROM sessions WHERE pc = ?)", pc, pc);
      }
    });
    for (const id of out) {
      this.log(`dispositivo ${id}: ya no está en la lista de ${pc}; se desconecta`);
      this.doorLocks.forget(id);
      for (const waiter of [...this.polls]) if (waiter.dev === id) waiter.done(false);
      for (const sock of [...this.socks]) if (this.deviceOf(sock)?.id === id) this.refuse(sock, "unauthorized", TEXT.removed);
    }
    if (rotated) {
      this.log(`ordenador ${pc}: cambió la clave de la casa (${kid}); sus teléfonos reconectan`);
      for (const sock of [...this.socks]) if (this.deviceOf(sock)?.pc === pc) this.drop(sock, CLOSE_ROTATED, "rotation");
    }
    return { ok: true, paired };
  }

  /** A device's door keys and passes go with it. */
  private forgetDoor(dev: string): void {
    this.db.run("DELETE FROM door_keys WHERE dev = ?", dev);
    this.db.run("DELETE FROM passes WHERE dev = ?", dev);
  }

  /** `POST /pc/open`: a session exists (again) and its computer is here. */
  open(body: unknown): { ok: true; devices: number } | Fail {
    const b = record(body);
    if (!b) return bad();
    if (b.v !== VERSION) return otherVersion();
    const pc = b.pc;
    const sid = b.sid;
    const kid = b.kid;
    const card = b.card;
    if (typeof pc !== "string" || !RE_PC.test(pc)) return bad();
    if (typeof sid !== "string" || !RE_SID.test(sid) || !sid.startsWith(`${pc}-`)) return bad();
    if (typeof kid !== "string" || !RE_KID.test(kid) || !sealed(card, SEALED.card)) return bad();
    const now = this.seconds();
    // Wake-on-LAN: the computer says how it is woken, or (null) that it no longer wants to be. An older
    // orq says nothing and what was known stays.
    let wakeChanged = false;
    if ("wake" in b) {
      const target = b.wake === null ? null : wakeTarget(b.wake);
      if (b.wake !== null && !target) this.log(`ordenador ${pc}: datos de encendido no válidos, ignorados`);
      else wakeChanged = this.setWake(pc, target, now);
    }

    let session = this.sessions.get(sid);
    let listChanged = false;
    let stateChanged = false;
    if (!session) {
      session = { sid, pc, kid, card, online: true, since: now, seen: now, saved: 0, alive: this.clock.now(), stream: null, offline: null, ping: null, stale: null, watchers: new Set() };
      this.sessions.set(sid, session);
      listChanged = true;
      this.log(`sesión ${sid}: nueva`);
    } else {
      listChanged = session.kid !== kid || session.card !== card;
      stateChanged = !session.online;
      // a picture sealed with another key of the house is of no use to anybody now
      if (session.kid !== kid) this.db.run("UPDATE sessions SET snapshot = NULL, snapshot_at = NULL WHERE sid = ?", sid);
      session.kid = kid;
      session.card = card;
      this.sign(session);
      if (stateChanged) {
        session.online = true;
        session.since = now;
        this.log(`sesión ${sid}: conectada`);
      }
    }
    this.save(session);
    if (listChanged || wakeChanged) this.toPhones(pc, this.sessionsFrame(pc));
    else if (stateChanged) this.toPhones(pc, this.presenceFrame(session));
    if (!session.stream) this.grace(session); // the stream has 5 s to arrive
    return { ok: true, devices: this.watching(session).length };
  }

  /** `GET /pc/stream`: where this session's orders go from now on. A newer stream closes the older.
   * `gone` is for the transport to call when the connection drops. */
  stream(sid: string, out: PcStream): { ok: true; gone: () => void } | Fail {
    const session = this.sessions.get(sid);
    if (!session) return fail(404, "unknown_session");
    const previous = session.stream;
    session.stream = out;
    if (previous) previous.close();
    this.clock.clearTimeout(session.offline);
    session.offline = null;
    this.sign(session);
    this.setOnline(session, true);
    // First line: who is watching right now (nobody: an empty list). It also gets the response moving.
    out.write(JSON.stringify({ t: "watchers", devs: this.watching(session) }));
    this.beat(session, out);
    this.vigil(session, out);
    return { ok: true, gone: () => this.lost(session, out) };
  }

  private beat(session: Session, out: PcStream): void {
    this.clock.clearTimeout(session.ping);
    session.ping = this.clock.setTimeout(() => {
      if (session.stream !== out) return;
      out.write(PING);
      this.beat(session, out);
    }, PING_MS);
  }

  /** Watch that the computer keeps giving signs of life while its stream is open. Only what it *sends*
   * counts (any authenticated `/pc/` request; it sends an empty `/pc/send` every 20 s when idle): what
   * the relay writes to the stream proves nothing, because writing into a dead connection succeeds
   * until the system gives up on it, minutes later. Silent for 60 s: offline now, and the stream ended
   * (a computer that is in fact there will find out and connect again). */
  private vigil(session: Session, out: PcStream): void {
    this.clock.clearTimeout(session.stale);
    const left = session.alive + STALE_MS - this.clock.now();
    session.stale = this.clock.setTimeout(() => {
      session.stale = null;
      if (session.stream !== out) return;
      if (this.clock.now() - session.alive < STALE_MS) return this.vigil(session, out); // it spoke meanwhile
      this.log(`sesión ${session.sid}: el ordenador lleva ${STALE_MS / 1000} s callado; se da por desconectado`);
      session.stream = null;
      this.clock.clearTimeout(session.ping);
      this.clock.clearTimeout(session.offline);
      session.ping = null;
      session.offline = null;
      out.close();
      this.setOnline(session, false);
    }, Math.max(1, left));
  }

  /** The computer just did something for this session: a sign of life. */
  private sign(session: Session): void {
    session.alive = this.clock.now();
    session.seen = Math.floor(session.alive / 1000);
  }

  private lost(session: Session, out: PcStream): void {
    if (session.stream !== out) return; // replaced or closed already: not news
    session.stream = null;
    this.clock.clearTimeout(session.stale);
    session.stale = null;
    this.clock.clearTimeout(session.ping);
    session.ping = null;
    this.grace(session);
  }

  /** Without a stream, a session has five seconds before it counts as offline. */
  private grace(session: Session): void {
    this.clock.clearTimeout(session.offline);
    session.offline = this.clock.setTimeout(() => {
      session.offline = null;
      if (!session.stream) this.setOnline(session, false);
    }, OFFLINE_MS);
  }

  private setOnline(session: Session, online: boolean): void {
    if (session.online !== online) {
      session.online = online;
      session.since = this.seconds();
      this.log(`sesión ${session.sid}: ${online ? "conectada" : "sin conexión"}`);
      this.save(session);
      this.toPhones(session.pc, this.presenceFrame(session));
    } else if (session.seen - session.saved >= SAVE_SEEN_S) {
      this.save(session);
    }
  }

  /** `POST /pc/close`: the computer says goodbye; no five seconds of doubt. */
  close(sid: string): { ok: true } | Fail {
    const session = this.sessions.get(sid);
    if (!session) return fail(404, "unknown_session");
    const out = session.stream;
    session.stream = null;
    this.clock.clearTimeout(session.ping);
    this.clock.clearTimeout(session.offline);
    this.clock.clearTimeout(session.stale);
    session.stale = null;
    session.ping = null;
    session.offline = null;
    if (out) out.close();
    this.sign(session);
    this.setOnline(session, false);
    return { ok: true };
  }

  /**
   * `POST /order`: a signed order from a phone that has no socket open (a notice's button). It goes to
   * the computer as one from the socket would; the answer is the computer's first envelope for that
   * device in the next `ms`, or null. One at a time per device.
   */
  orderByHttp(device: Device, frame: Record<string, unknown>, ms: number): Promise<{ reply: string | null }> | Fail {
    const n = frame.n;
    const sid = typeof frame.sid === "string" && RE_SID.test(frame.sid) ? frame.sid : "";
    if (typeof n !== "number" || !Number.isSafeInteger(n) || n <= 0 || sid === "") return bad();
    if (!sealed(frame.body, LIMITS.frame) || typeof frame.sig !== "string" || !RE_SIG.test(frame.sig)) return bad();
    const session = this.sessions.get(sid);
    if (!session || !this.canSee(device, sid)) return fail(404, "unknown_session");
    if (!session.stream) return fail(503, TEXT.noPc);
    for (const other of this.askers) if (other.dev === device.id) return fail(429, "busy");
    return new Promise((resolve) => {
      const asker: Asker = {
        sid, dev: device.id, timer: null,
        done: (reply) => {
          if (!this.askers.delete(asker)) return;
          this.clock.clearTimeout(asker.timer);
          resolve({ reply });
        },
      };
      asker.timer = this.clock.setTimeout(() => asker.done(null), ms);
      this.askers.add(asker);
      session.stream!.write(JSON.stringify({ t: "order", dev: device.id, n, body: frame.body, sig: frame.sig }));
    });
  }

  /** `POST /pc/send`: envelopes for the phones watching. Checked whole before any is delivered, and
   * anything that is not an envelope refuses the batch: the relay carries nothing it could read. */
  send(sid: string, body: unknown): { ok: true; watchers: number } | Fail {
    const session = this.sessions.get(sid);
    if (!session) return fail(404, "unknown_session");
    this.sign(session); // whatever it says, it is there (an empty batch is its heartbeat)
    const b = record(body);
    if (!b) return bad();
    if (b.v !== VERSION) return otherVersion();
    if (!Array.isArray(b.msgs) || b.msgs.length > MAX_MSGS) return bad();
    const msgs: { to: string; e: Envelope }[] = [];
    for (const item of b.msgs) {
      const entry = record(item);
      if (!entry || typeof entry.to !== "string" || (entry.to !== "*" && !RE_DEV.test(entry.to))) return bad();
      const e = envelope(entry.m);
      if (!e) return fail(400, "sealed_only");
      msgs.push({ to: entry.to, e });
    }

    const now = this.seconds();
    if (session.seen - session.saved >= SAVE_SEEN_S) this.save(session);
    const notified = new Set<string>();
    this.db.tx(() => {
      for (const { to, e } of msgs) {
        // the last picture: what a phone sees when it opens with the computer off. Kept as the frame it
        // will be sent as, so that it is never parsed again.
        if (e.as === "snapshot") this.db.run("UPDATE sessions SET snapshot = ?, snapshot_at = ? WHERE sid = ?", framed(e, sid, true), now, sid);
        if (e.as === "notice") for (const dev of this.keepNotice(session, to, e, now)) notified.add(dev);
        // an order that came by HTTP gets the first envelope for its device that is not a picture or a
        // notice: the relay cannot read it; the phone opens it and checks that it is its result
        if (to !== "*" && !e.as) {
          for (const asker of [...this.askers]) if (asker.sid === sid && asker.dev === to) asker.done(framed(e, sid, false));
        }
        if (session.watchers.size === 0) continue;
        const text = framed(e, sid, false);
        for (const sock of session.watchers) if (to === "*" || (sock.dev && sock.dev.id === to)) sock.conn.send(text);
      }
    });
    if (notified.size > 0) {
      for (const waiter of [...this.polls]) if (notified.has(waiter.dev)) waiter.done(true);
      if (this.onNotice) this.onNotice([...notified]);
    }
    return { ok: true, watchers: this.watching(session).length };
  }

  /** A notice waits for the device it is for, or for every device of that computer. Returns the devices
   * for which it is new: its `id` is what tells a repeat from a new one. */
  private keepNotice(session: Session, to: string, e: Envelope, now: number): string[] {
    const targets = to === "*"
      ? this.db.all<{ id: string }>("SELECT id FROM devices WHERE pc = ?", session.pc)
      : this.db.all<{ id: string }>("SELECT id FROM devices WHERE pc = ? AND id = ?", session.pc, to);
    const fresh: string[] = [];
    for (const dev of targets) {
      const added = this.db.run(
        "INSERT OR IGNORE INTO notices (dev, sid, id, k, c, at, delivered) VALUES (?, ?, ?, ?, ?, ?, 0)", dev.id, session.sid, e.id, e.k, e.c, now);
      if (added === 0) continue;
      fresh.push(dev.id);
      this.db.run(
        "DELETE FROM notices WHERE dev = ? AND rowid NOT IN (SELECT rowid FROM notices WHERE dev = ? ORDER BY at DESC, rowid DESC LIMIT ?)",
        dev.id, dev.id, MAX_NOTICES_EACH);
    }
    return fresh;
  }

  /** Does this session exist? Its computer just did something: that is a sign of life. */
  touch(sid: string): boolean {
    const session = this.sessions.get(sid);
    if (!session) return false;
    this.sign(session);
    if (session.seen - session.saved >= SAVE_SEEN_S) this.save(session);
    return true;
  }

  private save(session: Session): void {
    this.db.run(
      "INSERT INTO sessions (sid, pc, kid, card, since, seen) VALUES (?, ?, ?, ?, ?, ?) " +
        "ON CONFLICT (sid) DO UPDATE SET pc = excluded.pc, kid = excluded.kid, card = excluded.card, since = excluded.since, seen = excluded.seen",
      session.sid, session.pc, session.kid, session.card, session.since, session.seen);
    session.saved = session.seen;
  }

  // ---- the phones -----------------------------------------------------------------------------

  /** A socket opened. It has three seconds to say hello.
   *
   * The places for sockets that have not said hello are few: so many per address, so many in all. When
   * they are taken, the one that has waited longest gives up its place: whoever fills them with silent
   * sockets only crowds out other silent sockets, and a phone that says hello at once gets in. Nobody
   * is refused a socket because of what others at its address do: a house, or a mobile carrier's whole
   * network, is one address.
   *
   * When it is the relay's places that are all taken, the one to go is the oldest of the address that
   * holds the most of them: whoever comes from many addresses to fill them mostly puts out its own, and
   * a phone's single socket is the last one chosen.
   *
   * `dev`: the upgrade came with that device's valid credential (the cookie). Such a socket waits in
   * its device's places, not in its address's, and is the last to be put out when the relay is full:
   * strangers cannot crowd it out, however many they are and wherever they come from. */
  connect(conn: Conn, addr: string, dev: string | null = null): Sock {
    const who = countedAs(addr);
    const place = dev === null ? who : `dev:${dev}`; // an address never has that shape
    if ((this.waiting.get(place) ?? 0) >= MAX_WAITING_EACH) this.makeRoom((other) => other.place === place);
    if (this.waitingAll >= MAX_WAITING) {
      const crowded = this.mostWaiting();
      if (crowded === null || !this.makeRoom((other) => other.place === crowded)) this.makeRoom(() => true);
    }
    const sock: Sock = {
      conn, addr: who, place, vouched: dev !== null, waiting: true, pending: null, door: null, dev: null, sid: null, open: true, timer: null,
      windowStart: this.clock.now(), frames: 0, chars: 0,
    };
    sock.timer = this.clock.setTimeout(() => this.drop(sock, 1008, "sin saludo"), HELLO_MS);
    this.socks.add(sock);
    this.waiting.set(place, (this.waiting.get(place) ?? 0) + 1);
    this.waitingAll += 1;
    return sock;
  }

  /** The address with the most sockets that have not said hello (vouched-for ones are no address's).
   * Among equals, the one whose oldest socket has waited longest. null: no address has any. */
  private mostWaiting(): string | null {
    let found: string | null = null;
    let most = 0;
    for (const other of this.socks) {
      if (!other.waiting || other.vouched) continue;
      const count = this.waiting.get(other.place) ?? 0;
      if (count <= most) continue; // a Set keeps the order of arrival: among equals, the first found stays
      most = count;
      found = other.place;
      if (most >= MAX_WAITING_EACH) break; // no address has more
    }
    return found;
  }

  /** Put out the socket that has waited longest to say hello, among those `which` picks. False: none. */
  private makeRoom(which: (sock: Sock) => boolean): boolean {
    for (const other of this.socks) {
      if (!other.waiting || !which(other)) continue;
      this.drop(other, 1013, "sin sitio");
      return true; // a Set keeps the order of arrival: the first one found is the oldest
    }
    return false;
  }

  /** The transport says the socket is closed. */
  disconnect(sock: Sock): void {
    this.forget(sock);
  }

  /** A text frame from a phone. Only a reply at the door takes time to check: the promise is for the
   * tests to wait on; it never rejects, and the transport can ignore it. */
  receive(sock: Sock, text: string): void | Promise<void> {
    if (!sock.open) return;
    const now = this.clock.now();
    if (now - sock.windowStart >= FLOOD_MS) {
      sock.windowStart = now;
      sock.frames = 0;
      sock.chars = 0;
    }
    sock.frames += 1;
    sock.chars += text.length;
    if (text.length > LIMITS.frame) return this.drop(sock, 1009, "trama demasiado grande");
    if (sock.frames > FLOOD_FRAMES || sock.chars > FLOOD_CHARS) return this.drop(sock, 1008, "demasiadas tramas");

    let frame: Record<string, unknown> | null;
    try {
      frame = record(JSON.parse(text));
    } catch {
      frame = null;
    }
    if (!frame || typeof frame.t !== "string") return this.drop(sock, 1007, "no es un objeto JSON");
    if (sock.waiting) return this.hello(sock, frame);
    if (frame.t === "ping") return sock.conn.send(PING);
    if (!sock.dev) return frame.t === "door" ? this.atDoor(sock, frame) : undefined; // at the door, only the door
    if (frame.t === "attach") return this.attach(sock, frame);
    if (frame.t === "order") return this.order(sock, frame);
    if (frame.t === "wake") return this.wake(sock, frame);
    if (frame.t === "forget") return this.forgetSession(sock, frame);
    // anything else: a newer client; ignored
  }

  /** The device of a socket, whether it is in or still at the door. */
  private deviceOf(sock: Sock): Device | null {
    return sock.dev ?? sock.pending;
  }

  private hello(sock: Sock, frame: Record<string, unknown>): void {
    if (frame.t !== "hello") return this.drop(sock, 1008, "falta el saludo");
    if (frame.v !== VERSION) return this.refuse(sock, "version", TEXT.version);
    const now = this.clock.now();

    const dev = typeof frame.dev === "string" && RE_DEV.test(frame.dev) ? frame.dev : null;
    const a = typeof frame.auth === "string" && RE_A.test(frame.auth) ? frame.auth : null;
    let device: Device | null = null;
    let code: "unauthorized" | "expired" = "unauthorized";
    if (dev && a) {
      const hash = sha256hex(a);
      if (frame.pair === true) {
        const pairing = this.db.get<{ id: string; pc: string; auth: string; wrap: string; expires: number }>(
          "SELECT id, pc, auth, wrap, expires FROM pairings WHERE id = ?", dev);
        if (pairing && sameSecret(pairing.auth, hash)) {
          if (pairing.expires > this.seconds()) device = this.completePairing(pairing, hash, label(frame.name, 60) || "Teléfono");
          else code = "expired";
        }
      }
      if (!device && code === "unauthorized") {
        // also the way back in for a phone whose `welcome` was lost right after it paired
        const row = this.device(dev);
        if (row && sameSecret(row.auth, hash)) device = row;
      }
    }
    if (!device) {
      // "busy", not "unauthorized": the phone may be fine and someone else on its network is guessing
      if (this.phoneFails.blocked(sock.addr, now) > 0) return this.refuse(sock, "busy", TEXT.limited);
      this.phoneFails.fail(sock.addr, now);
      return this.refuse(sock, code, TEXT[code]);
    }

    let mine = 0;
    let all = 0;
    for (const other of this.socks) {
      const theirs = this.deviceOf(other);
      if (!theirs) continue;
      all += 1;
      if (theirs.id === device.id) mine += 1;
    }
    if (all >= MAX_SOCKETS) return this.refuse(sock, "busy", TEXT.busy);
    if (mine >= MAX_SOCKETS_EACH) {
      // A device's places must not be held by sockets that only stand at its door: that takes `A` and
      // nothing else, and whoever copied it could keep the phone itself out. The one that has stood
      // there longest goes. If all of them are in, it is the new one that does not fit.
      let idle: Sock | null = null;
      for (const other of this.socks) {
        if (other.pending && other.pending.id === device.id) {
          idle = other;
          break;
        }
      }
      if (!idle) return this.refuse(sock, "busy", TEXT.busy);
      this.refuse(idle, "busy", TEXT.busy);
    }

    this.clock.clearTimeout(sock.timer);
    sock.timer = null;
    this.stopWaiting(sock);
    sock.pending = device;
    if (!this.door) return this.enter(sock, device, null, null);
    const until = typeof frame.pass === "string" && RE_A.test(frame.pass) ? this.passUntil(device.id, frame.pass) : null;
    if (until !== null) return this.enter(sock, device, null, until);
    this.challenge(sock, device);
  }

  /** A pairing is good once: it becomes a device, and the computer hears about it on every stream it has
   * open (and in the answer to its next `/pc/devices`, in case it has none). */
  private completePairing(pairing: { id: string; pc: string; wrap: string }, hash: string, name: string): Device {
    const at = this.seconds();
    this.db.tx(() => {
      this.db.run("DELETE FROM pairings WHERE id = ?", pairing.id);
      this.forgetDoor(pairing.id); // a new phone: no door key is its until it registers one
      this.db.run(
        "INSERT OR REPLACE INTO devices (id, pc, auth, name, wrap, paired_at, paired, created) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        pairing.id, pairing.pc, hash, name, pairing.wrap, at, at, at);
    });
    this.doorLocks.forget(pairing.id);
    this.log(`dispositivo ${pairing.id}: emparejado con ${pairing.pc} («${name}»)`);
    const line = JSON.stringify({ t: "paired", id: pairing.id, name, at });
    for (const session of this.sessions.values()) if (session.pc === pairing.pc && session.stream) session.stream.write(line);
    return { id: pairing.id, pc: pairing.pc, auth: hash, name, wrap: pairing.wrap, paired_at: at, paired: at };
  }

  // ---- the door -------------------------------------------------------------------------------

  /** The credential was good and there is no live pass: ask for the proof. One challenge per socket,
   * good once and for two minutes. */
  private challenge(sock: Sock, device: Device): void {
    const door = this.door;
    if (!door) return;
    const locked = this.doorLocks.locked(device.id, this.clock.now());
    if (locked > 0) return this.refuse(sock, "door", doorLockedText(locked));
    const keys = this.db.all<{ id: string; kind: string }>("SELECT id, kind FROM door_keys WHERE dev = ? ORDER BY created, id", device.id);
    // Only a phone that has just paired may bring a key: later, `A` alone must not be enough to add one,
    // or a copy of the browser's profile would be all it takes to walk in.
    const mayRegister = keys.length === 0 && device.paired !== null && this.seconds() - device.paired < REGISTER_S;
    const challenge = toBase64url(this.random(32));
    sock.door = { challenge, mayRegister, checking: false };
    sock.timer = this.clock.setTimeout(() => this.refuse(sock, "door", TEXT.doorTimeout), DOOR_MS);
    sock.conn.send(JSON.stringify({
      t: "door", challenge, rp: door.rp, origin: door.origin, registered: keys.map((key) => ({ id: key.id, kind: key.kind })), may_register: mayRegister,
    }));
  }

  /** A `door` frame from a socket standing at the door. Its challenge is spent the moment a reply
   * arrives, whatever the reply is worth. */
  private atDoor(sock: Sock, frame: Record<string, unknown>): void | Promise<void> {
    const state = sock.door;
    const device = sock.pending;
    if (!state || !device || state.checking) return;
    state.checking = true;
    this.clock.clearTimeout(sock.timer);
    sock.timer = null;
    return this.prove(sock, device, state, frame).then(
      (ok) => {
        if (!sock.open) return; // it left, or its device was removed, while the proof was checked
        if (!ok) return this.doorFailed(sock, device);
        this.doorLocks.pass(device.id);
        const issued = this.issuePass(device.id);
        this.enter(sock, device, issued, issued.until);
      },
      (error: unknown) => {
        this.log(`puerta: no se pudo comprobar una prueba (${error instanceof Error ? error.message : "error desconocido"})`);
        if (sock.open) this.doorFailed(sock, device);
      },
    );
  }

  private async prove(sock: Sock, device: Device, state: DoorState, frame: Record<string, unknown>): Promise<boolean> {
    const door = this.door;
    if (!door) return false;
    const context = { rp: door.rp, origin: door.origin, challenge: state.challenge };
    const registering = frame.register !== undefined;
    const asserting = frame.assert !== undefined;
    if (registering === asserting) return false; // neither, or both

    if (registering) {
      if (!state.mayRegister) return false;
      const key = await checkRegister(context, frame.register);
      if (!key || !sock.open) return false;
      const now = this.seconds();
      return this.db.tx(() => {
        // looked at again, now: another tab of the same phone may have registered while this one asked
        if (this.db.get("SELECT 1 AS x FROM door_keys WHERE dev = ? LIMIT 1", device.id)) return false;
        if (!this.device(device.id)) return false;
        this.db.run("INSERT INTO door_keys (dev, id, kind, alg, spki, created, used) VALUES (?, ?, ?, ?, ?, ?, ?)", device.id, key.id, key.kind, key.alg, key.spki, now, now);
        this.log(`dispositivo ${device.id}: registró su clave de puerta (${key.kind})`);
        return true;
      });
    }

    const named = assertedKey(frame.assert);
    if (!named) return false;
    const row = this.db.get<{ id: string; kind: string; alg: number; spki: string }>(
      "SELECT id, kind, alg, spki FROM door_keys WHERE dev = ? AND id = ? AND kind = ?", device.id, named.id, named.kind);
    if (!row) return false;
    const key: DoorKey = { id: row.id, kind: row.kind as DoorKind, alg: row.alg as DoorAlg, spki: row.spki };
    if (!(await checkAssert(context, frame.assert, key))) return false;
    this.db.run("UPDATE door_keys SET used = ? WHERE dev = ? AND id = ?", this.seconds(), device.id, key.id);
    return true;
  }

  /** A proof that was not good: said, closed, and counted twice. Against the address, like any failed
   * attempt; and against the device, because whoever holds a copy of its `A` is never stopped by the
   * address's block. */
  private doorFailed(sock: Sock, device: Device): void {
    const now = this.clock.now();
    this.phoneFails.fail(sock.addr, now);
    this.doorLocks.fail(device.id, now);
    const locked = this.doorLocks.locked(device.id, now);
    if (locked > 0) this.log(`dispositivo ${device.id}: demasiadas pruebas de puerta fallidas; su puerta queda bloqueada ${Math.ceil(locked / 60_000)} min`);
    this.refuse(sock, "door", locked > 0 ? doorLockedText(locked) : TEXT.door);
  }

  /** A new pass for a device: 32 random bytes, of which only the SHA-256 is kept. */
  private issuePass(dev: string): { pass: string; until: number } {
    const door = this.door;
    const pass = toBase64url(this.random(32));
    const until = this.seconds() + Math.max(1, Math.round((door ? door.hours : 0) * 3600));
    this.db.tx(() => {
      this.db.run("INSERT OR REPLACE INTO passes (hash, dev, expires) VALUES (?, ?, ?)", sha256hex(pass), dev, until);
      this.db.run(
        "DELETE FROM passes WHERE dev = ? AND hash NOT IN (SELECT hash FROM passes WHERE dev = ? ORDER BY expires DESC, hash LIMIT ?)",
        dev, dev, MAX_PASSES_EACH);
    });
    return { pass, until };
  }

  /** Until when this pass lets this device through (seconds); null if it does not: unknown, expired, or
   * somebody else's. Found by its hash: what is compared is never the pass itself. */
  private passUntil(dev: string, pass: string): number | null {
    const row = this.db.get<{ dev: string; expires: number }>("SELECT dev, expires FROM passes WHERE hash = ?", sha256hex(pass));
    return row && row.dev === dev && row.expires > this.seconds() ? row.expires : null;
  }

  /** The socket is in. `issued`: it has just passed the door, and this is its pass. `until`: when the
   * pass it came in with expires (seconds); null with the door off. */
  private enter(sock: Sock, device: Device, issued: { pass: string; until: number } | null, until: number | null): void {
    sock.pending = null;
    sock.door = null;
    sock.dev = device;
    if (until !== null) this.expire(sock, until);
    const key = this.keyFor(device);
    const app = this.app();
    sock.conn.send(JSON.stringify({
      t: "welcome", v: VERSION, dev: device.id, voice: this.voice, push: this.pushKey,
      door: this.door ? "on" : "off",
      ...(issued ? { pass: issued.pass, pass_until: issued.until } : {}),
      ...(key ? { key } : {}),
      ...(app ? { app: { code: app.code, name: app.name } } : {}),
      sessions: this.sessionList(device.pc),
      wake: this.canWake(device.pc),
    }));
  }

  /** A socket is in for as long as the pass it came in with, not a moment longer: an open socket must
   * not be a way to stay past the door. Closed without an `error` frame, so that the phone connects
   * again by itself, and its hello, with a pass that is no longer good, brings the challenge. */
  private expire(sock: Sock, until: number): void {
    const left = until * 1000 - this.clock.now();
    if (left <= 0) return this.drop(sock, CLOSE_EXPIRED, "pass");
    sock.timer = this.clock.setTimeout(() => this.expire(sock, until), Math.min(left, MAX_TIMER_MS));
  }

  // ---- watching and ordering --------------------------------------------------------------------

  private attach(sock: Sock, frame: Record<string, unknown>): void {
    const device = sock.dev as Device;
    const sid = typeof frame.sid === "string" && RE_SID.test(frame.sid) ? frame.sid : "";
    const session = this.sessions.get(sid);
    if (!session || !this.canSee(device, sid)) {
      // Not there, or not this phone's: the same answer for both, the list of what it may look at.
      sock.conn.send(this.sessionsFrame(device.pc));
      return;
    }
    if (sock.sid !== sid) {
      this.leave(sock); // one session at a time
      const before = this.watching(session);
      session.watchers.add(sock);
      sock.sid = sid;
      if (!before.includes(device.id) && session.stream) session.stream.write(JSON.stringify({ t: "watchers", devs: this.watching(session) }));
    }
    const kept = this.db.get<{ snapshot: string | null }>("SELECT snapshot FROM sessions WHERE sid = ?", sid);
    if (kept && kept.snapshot) sock.conn.send(kept.snapshot); // stored as the frame it is, `cached` included
    if (session.stream) session.stream.write(JSON.stringify({ t: "want", what: "snapshot", dev: device.id }));
  }

  /** Stop watching whatever this socket was watching, and tell that computer if the audience changed. */
  private leave(sock: Sock): void {
    const session = sock.sid ? this.sessions.get(sock.sid) : undefined;
    sock.sid = null;
    if (!session || !sock.dev) return;
    session.watchers.delete(sock);
    const after = this.watching(session);
    if (!after.includes(sock.dev.id) && session.stream) session.stream.write(JSON.stringify({ t: "watchers", devs: after }));
  }

  private order(sock: Sock, frame: Record<string, unknown>): void {
    const device = sock.dev as Device;
    const n = frame.n;
    if (typeof n !== "number" || !Number.isSafeInteger(n) || n <= 0) return; // no `n`, nothing to answer to
    const sid = typeof frame.sid === "string" && RE_SID.test(frame.sid) ? frame.sid : "";
    const reply = (error: string): void => sock.conn.send(JSON.stringify({ t: "result", sid, n, ok: false, error }));
    if (!sealed(frame.body, LIMITS.frame) || typeof frame.sig !== "string" || !RE_SIG.test(frame.sig)) return reply(TEXT.malformed);
    if (sid === "" || sock.sid !== sid) return reply(TEXT.notWatching);
    const session = this.sessions.get(sid);
    if (!session || !session.stream) return reply(TEXT.noPc);
    // As it came: the relay cannot open `body` (it has no E) nor check the signature (it has no K).
    session.stream.write(JSON.stringify({ t: "order", dev: device.id, n, body: frame.body, sig: frame.sig }));
  }

  // ---- waking the computer ----------------------------------------------------------------------

  private wakeOf(pc: string): WakeTarget | null {
    return this.db.get<WakeTarget>("SELECT mac, dest AS \"to\" FROM wakes WHERE pc = ?", pc) ?? null;
  }

  /** Can the phones of this computer switch it on from here? */
  canWake(pc: string): boolean {
    return this.waker !== null && this.wakeOf(pc) !== null;
  }

  /** Returns whether what the phones should be told changed. */
  private setWake(pc: string, target: WakeTarget | null, now: number): boolean {
    const was = this.wakeOf(pc);
    if (!target) {
      if (!was) return false;
      this.db.run("DELETE FROM wakes WHERE pc = ?", pc);
      this.log(`ordenador ${pc}: ya no se enciende desde el relé`);
      return true;
    }
    if (was && was.mac === target.mac && was.to === target.to) return false;
    this.db.run("INSERT OR REPLACE INTO wakes (pc, mac, dest, at) VALUES (?, ?, ?, ?)", pc, target.mac, target.to, now);
    this.log(`ordenador ${pc}: se puede encender desde el relé`);
    return !was;
  }

  /** `{t:"wake", n}`: a phone asks for its computer to be switched on. Only its own computer, only while
   * none of its sessions is connected, and once in a while: the answer is the relay's own, in the clear
   * (`woke`), because the computer it is about is not there to give one. */
  private wake(sock: Sock, frame: Record<string, unknown>): void | Promise<void> {
    const device = sock.dev as Device;
    const n = frame.n;
    if (typeof n !== "number" || !Number.isSafeInteger(n) || n <= 0) return;
    const reply = (ok: boolean, error?: string): void => sock.conn.send(JSON.stringify({ t: "woke", n, ok, ...(error ? { error } : {}) }));
    const target = this.wakeOf(device.pc);
    if (!this.waker || !target) return reply(false, TEXT.wakeNone);
    for (const s of this.sessions.values()) if (s.pc === device.pc && s.online) return reply(false, TEXT.wakeOn);
    const now = this.clock.now();
    const last = this.wokeAt.get(device.pc) ?? -Infinity;
    if (now - last < WAKE_AGAIN_MS) return reply(true);
    this.wokeAt.set(device.pc, now);
    this.log(`ordenador ${device.pc}: encendido pedido por ${device.id}`);
    return this.waker(device.pc, target).then((ok) => {
      if (!ok) this.wokeAt.delete(device.pc);
      if (sock.open) reply(ok, ok ? undefined : TEXT.wakeFailed);
    }, () => {
      this.wokeAt.delete(device.pc);
      if (sock.open) reply(false, TEXT.wakeFailed);
    });
  }

  /**
   * `{"t":"forget","sid","n"}`: a phone takes an offline session of its own computer out of the list (without it,
   * one opened once in a folder that was a mistake stayed there for ever). Only the relay's record goes: what the
   * computer keeps of it is untouched, and if orq opens there again it comes back. Never a session that is on.
   */
  private forgetSession(sock: Sock, frame: Record<string, unknown>): void {
    const device = sock.dev as Device;
    const n = frame.n;
    if (typeof n !== "number" || !Number.isSafeInteger(n) || n <= 0) return;
    const reply = (ok: boolean, error?: string): void => sock.conn.send(JSON.stringify({ t: "forgot", n, ok, ...(error ? { error } : {}) }));
    const sid = typeof frame.sid === "string" ? frame.sid : "";
    const session = this.sessions.get(sid);
    if (!session || session.pc !== device.pc) return reply(false, TEXT.forgetUnknown);
    if (session.online || session.stream) return reply(false, TEXT.forgetOnline);
    this.clock.clearTimeout(session.offline);
    this.clock.clearTimeout(session.stale);
    this.clock.clearTimeout(session.ping);
    this.db.tx(() => {
      this.db.run("DELETE FROM notices WHERE sid = ?", sid);
      this.db.run("DELETE FROM sessions WHERE sid = ?", sid);
    });
    this.sessions.delete(sid);
    this.log(`sesión ${sid.slice(0, 8)}…: quitada de la lista por ${device.id}`);
    reply(true);
    this.toPhones(device.pc, this.sessionsFrame(device.pc));
  }

  /** Say why, then close. Every `error` frame is the last one on its socket. */
  private refuse(sock: Sock, code: string, text: string): void {
    if (!sock.open) return;
    sock.conn.send(JSON.stringify({ t: "error", code, text }));
    this.drop(sock, 1008, code);
  }

  private drop(sock: Sock, code: number, reason: string): void {
    if (!sock.open) return;
    this.forget(sock);
    sock.conn.close(code, reason);
  }

  private stopWaiting(sock: Sock): void {
    if (!sock.waiting) return;
    sock.waiting = false;
    const left = (this.waiting.get(sock.place) ?? 1) - 1;
    if (left > 0) this.waiting.set(sock.place, left);
    else this.waiting.delete(sock.place);
    this.waitingAll = Math.max(0, this.waitingAll - 1);
  }

  private forget(sock: Sock): void {
    if (!sock.open) return;
    sock.open = false;
    this.clock.clearTimeout(sock.timer);
    sock.timer = null;
    this.stopWaiting(sock);
    this.leave(sock);
    sock.door = null;
    this.socks.delete(sock);
  }

  // ---- what goes to the phones ------------------------------------------------------------------

  /** The devices watching a session, each once. */
  private watching(session: Session): string[] {
    const devs = new Set<string>();
    for (const sock of session.watchers) if (sock.dev) devs.add(sock.dev.id);
    return [...devs];
  }

  /** A session as the phones are told. `seen` is the computer's last sign of life. */
  private info(s: Session): SessionInfo {
    return { sid: s.sid, pc: s.pc, kid: s.kid, card: s.card, online: s.online, since: s.since, seen: s.seen };
  }

  private sessionList(pc: string): SessionInfo[] {
    const list: SessionInfo[] = [];
    for (const s of this.sessions.values()) if (s.pc === pc) list.push(this.info(s));
    return list.sort((a, b) => b.seen - a.seen || (a.sid < b.sid ? -1 : 1));
  }

  private sessionsFrame(pc: string): string {
    return JSON.stringify({ t: "sessions", sessions: this.sessionList(pc), wake: this.canWake(pc) });
  }

  private presenceFrame(session: Session): string {
    const { sid, online, since, seen } = this.info(session);
    return JSON.stringify({ t: "presence", sid, online, since, seen });
  }

  /** A new app was published: every phone connected now hears it, instead of on its next connection.
   * The same `app` the welcome carries. */
  announceApp(): number {
    const app = this.app();
    if (!app) return 0;
    const text = JSON.stringify({ t: "app", app: { code: app.code, name: app.name } });
    let told = 0;
    for (const sock of this.socks) {
      if (!sock.dev) continue;
      sock.conn.send(text);
      told += 1;
    }
    return told;
  }

  /** To every phone of one computer that is in, watching or not. */
  private toPhones(pc: string, text: string): void {
    for (const sock of this.socks) if (sock.dev && sock.dev.pc === pc) sock.conn.send(text);
  }

  // ---- notices and push subscriptions -----------------------------------------------------------

  /** `GET /notices`: what waits for this device. Handing them over marks them as delivered. */
  takeNotices(dev: string): SealedNotice[] {
    return this.db.tx(() => {
      const rows = this.db.all<SealedNotice>("SELECT id, sid, at, k, c FROM notices WHERE dev = ? AND delivered = 0 ORDER BY at, rowid", dev);
      if (rows.length > 0) this.db.run("UPDATE notices SET delivered = ? WHERE dev = ? AND delivered = 0", this.seconds(), dev);
      return rows;
    });
  }

  /** `GET /notices?wait=`: what waits for this device or, if nothing does, the first thing that comes in
   * the next `seconds` (50 at most); nothing if nothing comes. This is how the Android app listens
   * without anybody's push service. "busy": that device, or the relay, already holds as many of these
   * as it will. */
  waitNotices(dev: string, seconds: number): Poll | "busy" {
    const ready = this.takeNotices(dev);
    const ms = Math.min(Math.max(0, seconds), MAX_POLL_S) * 1000;
    if (ready.length > 0 || ms <= 0) return { result: Promise.resolve(ready), cancel: () => {} };
    let mine = 0;
    for (const other of this.polls) if (other.dev === dev) mine += 1;
    if (mine >= MAX_POLLS_EACH || this.polls.size >= MAX_POLLS) return "busy";
    let settle: (list: SealedNotice[]) => void = () => {};
    const result = new Promise<SealedNotice[]>((resolve) => {
      settle = resolve;
    });
    const waiter: Waiter = {
      dev,
      timer: null,
      done: (take) => {
        if (!this.polls.delete(waiter)) return; // answered already
        this.clock.clearTimeout(waiter.timer);
        settle(take ? this.takeNotices(dev) : []);
      },
    };
    waiter.timer = this.clock.setTimeout(() => waiter.done(false), ms);
    this.polls.add(waiter);
    return { result, cancel: () => waiter.done(false) };
  }

  /** Keep a push subscription for a device. The endpoint has been checked by the caller. */
  subscribe(dev: string, endpoint: string, p256dh: string, auth: string): void {
    this.db.tx(() => {
      this.db.run("INSERT OR REPLACE INTO push (endpoint, dev, p256dh, auth, created) VALUES (?, ?, ?, ?, ?)", endpoint, dev, p256dh, auth, this.seconds());
      this.db.run(
        "DELETE FROM push WHERE dev = ? AND endpoint NOT IN (SELECT endpoint FROM push WHERE dev = ? ORDER BY created DESC, endpoint LIMIT ?)",
        dev, dev, MAX_PUSH_EACH);
    });
  }

  unsubscribe(dev: string, endpoint: string): void {
    this.db.run("DELETE FROM push WHERE dev = ? AND endpoint = ?", dev, endpoint);
  }

  /** The push service says this subscription is gone. */
  forgetEndpoint(endpoint: string): void {
    this.db.run("DELETE FROM push WHERE endpoint = ?", endpoint);
  }

  endpoints(devs: string[]): string[] {
    const found: string[] = [];
    for (const dev of devs) for (const row of this.db.all<{ endpoint: string }>("SELECT endpoint FROM push WHERE dev = ?", dev)) found.push(row.endpoint);
    return found;
  }

  // ---- housekeeping -----------------------------------------------------------------------------

  /** Now and then: forget old failures, old notices and passes that have expired. */
  sweep(): void {
    const now = this.clock.now();
    this.pcFails.sweep(now);
    this.phoneFails.sweep(now);
    this.doorLocks.sweep(now);
    const seconds = this.seconds();
    this.db.run("DELETE FROM notices WHERE at < ? OR (delivered > 0 AND delivered < ?)", seconds - NOTICE_KEEP_S, seconds - NOTICE_DELIVERED_KEEP_S);
    this.db.run("DELETE FROM passes WHERE expires <= ?", seconds);
  }

  /** The relay is stopping: write what is pending and let everyone go. */
  shutdown(): void {
    for (const session of this.sessions.values()) {
      this.clock.clearTimeout(session.ping);
      this.clock.clearTimeout(session.offline);
      this.clock.clearTimeout(session.stale);
      const out = session.stream;
      session.stream = null;
      if (out) out.close();
      if (session.seen !== session.saved) this.save(session);
    }
    for (const waiter of [...this.polls]) waiter.done(false);
    for (const asker of [...this.askers]) asker.done(null);
    for (const sock of [...this.socks]) this.drop(sock, 1001, "el relé se detiene");
  }
}
