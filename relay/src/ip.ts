/** Reading IP addresses. No network, no state: text in, bytes out.
 *
 * Addresses are compared as bytes, never as text: `::ffff:10.0.0.1`, `[::1]` and `10.0.0.1` each have
 * more than one spelling, and a filter that compares spellings can be walked around.
 */

/** An address as 4 or 16 bytes; an IPv4 inside IPv6 (`::ffff:a.b.c.d`) comes out as the IPv4. */
export function parseIp(text: string | null | undefined): Uint8Array | null {
  if (typeof text !== "string") return null;
  let value = text.trim();
  if (value.startsWith("[") && value.endsWith("]")) value = value.slice(1, -1);
  if (value.length === 0 || value.length > 64) return null;
  if (!value.includes(":")) return parseV4(value);
  const bytes = parseV6(value);
  if (!bytes) return null;
  const mapped = bytes.subarray(0, 10).every((b) => b === 0) && bytes[10] === 0xff && bytes[11] === 0xff;
  return mapped ? bytes.slice(12) : bytes;
}

function parseV4(value: string): Uint8Array | null {
  const parts = value.split(".");
  if (parts.length !== 4) return null;
  const bytes = new Uint8Array(4);
  for (let i = 0; i < 4; i++) {
    // no leading zeros: some readers take "010" as octal, and two readings of one address is a hole
    if (!/^(0|[1-9]\d{0,2})$/.test(parts[i])) return null;
    const n = Number(parts[i]);
    if (n > 255) return null;
    bytes[i] = n;
  }
  return bytes;
}

function parseV6(text: string): Uint8Array | null {
  const zone = text.indexOf("%");
  const value = zone >= 0 ? text.slice(0, zone) : text;
  const halves = value.split("::");
  if (halves.length > 2) return null;

  const groups = (part: string, last: boolean): number[] | null => {
    if (part === "") return [];
    const out: number[] = [];
    const items = part.split(":");
    for (let i = 0; i < items.length; i++) {
      if (items[i].includes(".")) {
        if (!last || i !== items.length - 1) return null; // a dotted IPv4 only closes the address
        const v4 = parseV4(items[i]);
        if (!v4) return null;
        out.push((v4[0] << 8) | v4[1], (v4[2] << 8) | v4[3]);
      } else {
        if (!/^[0-9a-fA-F]{1,4}$/.test(items[i])) return null;
        out.push(parseInt(items[i], 16));
      }
    }
    return out;
  };

  const head = groups(halves[0], halves.length === 1);
  const tail = halves.length === 2 ? groups(halves[1], true) : [];
  if (!head || !tail) return null;
  let all: number[];
  if (halves.length === 2) {
    const gap = 8 - head.length - tail.length;
    if (gap < 1) return null;
    all = [...head, ...new Array<number>(gap).fill(0), ...tail];
  } else {
    if (head.length !== 8) return null;
    all = head;
  }
  const bytes = new Uint8Array(16);
  for (let i = 0; i < 8; i++) {
    bytes[i * 2] = all[i] >> 8;
    bytes[i * 2 + 1] = all[i] & 0xff;
  }
  return bytes;
}

/** The one spelling of an address this relay uses (IPv6 in full, without `::`). */
export function spell(bytes: Uint8Array): string {
  if (bytes.length === 4) return Array.from(bytes).join(".");
  const groups: string[] = [];
  for (let i = 0; i < 16; i += 2) groups.push(((bytes[i] << 8) | bytes[i + 1]).toString(16));
  return groups.join(":");
}

/** One spelling per address, or null if `text` is not an address. */
export function canonicalIp(text: string | null | undefined): string | null {
  const bytes = parseIp(text);
  return bytes ? spell(bytes) : null;
}

/** Loopback, 10/8, 172.16/12, 192.168/16 and fc00::/7. */
export function isLocal(bytes: Uint8Array): boolean {
  if (bytes.length === 4) {
    return bytes[0] === 127 || bytes[0] === 10 || (bytes[0] === 172 && (bytes[1] & 0xf0) === 16) || (bytes[0] === 192 && bytes[1] === 168);
  }
  const loopback = bytes.subarray(0, 15).every((b) => b === 0) && bytes[15] === 1;
  return loopback || (bytes[0] & 0xfe) === 0xfc;
}

/** Whom an address counts as: an IPv4 as itself, an IPv6 as its /64. Whoever holds one IPv6 address
 * holds the 2^64 of its network, so counting (or letting in) single IPv6 addresses means nothing. */
export function keyOf(bytes: Uint8Array): string {
  if (bytes.length === 4) return spell(bytes);
  const groups: string[] = [];
  for (let i = 0; i < 8; i += 2) groups.push(((bytes[i] << 8) | bytes[i + 1]).toString(16));
  return `${groups.join(":")}::/64`;
}

/** `keyOf` for an address as text; null if it is not one. */
export function addressKey(text: string | null | undefined): string | null {
  const bytes = parseIp(text);
  return bytes ? keyOf(bytes) : null;
}

/** A network: an address and how many of its leading bits count. */
export interface Net {
  bytes: Uint8Array;
  bits: number;
}

/** `10.0.0.0/8`, `fd00::/8`, or a single address (which is a network of one). */
export function parseNet(text: string): Net | null {
  const slash = text.indexOf("/");
  const bytes = parseIp(slash >= 0 ? text.slice(0, slash) : text);
  if (!bytes) return null;
  const all = bytes.length * 8;
  if (slash < 0) return { bytes, bits: all };
  const size = text.slice(slash + 1);
  if (!/^\d{1,3}$/.test(size) || Number(size) > all) return null;
  return { bytes, bits: Number(size) };
}

export function inNet(net: Net, address: Uint8Array): boolean {
  if (address.length !== net.bytes.length) return false;
  const whole = net.bits >> 3;
  for (let i = 0; i < whole; i++) if (address[i] !== net.bytes[i]) return false;
  const rest = net.bits & 7;
  if (rest === 0) return true;
  const mask = (0xff << (8 - rest)) & 0xff;
  return (address[whole] & mask) === (net.bytes[whole] & mask);
}
