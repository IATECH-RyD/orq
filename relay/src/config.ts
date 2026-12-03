/** What the relay is told when it starts: the environment variables of the protocol's section 9. */

import { join } from "node:path";

export interface Config {
  /** The secret the computer presents. */
  token: string;
  port: number;
  dataDir: string;
  /** The public URL, without a trailing slash; null when not given. */
  url: string | null;
  /** Its origin (`https://host`), which `Origin` is checked against; null: no check. */
  origin: string | null;
  /** The name whose address is the home's public IP; null: anyone may come in. */
  home: string | null;
  /** The same, for the computer's routes only (`/pc/*`); null: they are open to whoever `home` lets in. */
  pcHome: string | null;
  /** The gateway in front of the relay: a host name, an address or a network (`a.b.c.d/n`). Only its
   * `X-Real-IP` is believed; null: the header is ignored. */
  proxy: string | null;
  /** The door of the protocol's section 10; null: off. `rp` is the relay's host name (what a door key is
   * made for), `origin` the page a proof must come from, `hours` how long having passed it is good for. */
  door: { rp: string; origin: string; hours: number } | null;
  cacheBytes: number;
  /** Where whisper.cpp listens, without a trailing slash; null: no voice. */
  voiceUrl: string | null;
  /** Waking the computer from the network: where the requests are left for the `wake` service. null: off. */
  wakeDir: string | null;
}

/** The shortest token accepted: it is the only thing between the network and the relay. */
export const MIN_TOKEN = 16;
/** What a token should be at least: 32 random bytes are 43 characters. Shorter starts, with a warning. */
export const GOOD_TOKEN = 32;
/** How long a pass may be made to last, at most: a month. */
export const MAX_DOOR_HOURS = 720;

export class ConfigError extends Error {}

function httpUrl(name: string, value: string): URL {
  let url: URL;
  try {
    url = new URL(value);
  } catch {
    throw new ConfigError(`${name} no es una URL válida.`);
  }
  if (url.protocol !== "https:" && url.protocol !== "http:") throw new ConfigError(`${name} tiene que empezar por https:// o http://.`);
  if (url.username || url.password) throw new ConfigError(`${name} no puede llevar usuario ni contraseña.`);
  return url;
}

/** Read and check the variables. Throws `ConfigError`, in words for the person, when one is wrong. */
export function loadConfig(env: Record<string, string | undefined>): Config {
  const text = (name: string): string => (env[name] ?? "").trim();

  const token = text("ORQ_RELAY_TOKEN");
  if (!token) throw new ConfigError("Falta ORQ_RELAY_TOKEN: es el mismo valor que [rc] token en el ordenador.");
  if (/\s/.test(token)) throw new ConfigError("ORQ_RELAY_TOKEN no puede llevar espacios.");
  if (token.length < MIN_TOKEN) throw new ConfigError(`ORQ_RELAY_TOKEN es demasiado corto: al menos ${MIN_TOKEN} caracteres al azar.`);

  const port = text("ORQ_RELAY_PORT") === "" ? 8000 : Number(text("ORQ_RELAY_PORT"));
  if (!Number.isInteger(port) || port < 0 || port > 65535) throw new ConfigError("ORQ_RELAY_PORT no es un puerto.");

  const gb = text("ORQ_RELAY_CACHE_GB") === "" ? 5 : Number(text("ORQ_RELAY_CACHE_GB"));
  if (!Number.isFinite(gb) || gb <= 0) throw new ConfigError("ORQ_RELAY_CACHE_GB tiene que ser un número mayor que cero.");

  let url: string | null = null;
  let origin: string | null = null;
  let host: string | null = null;
  if (text("ORQ_RELAY_URL")) {
    const parsed = httpUrl("ORQ_RELAY_URL", text("ORQ_RELAY_URL"));
    origin = parsed.origin;
    host = parsed.hostname;
    url = parsed.href.replace(/\/+$/, "");
  }

  let voiceUrl: string | null = null;
  if (text("ORQ_VOICE_URL")) voiceUrl = httpUrl("ORQ_VOICE_URL", text("ORQ_VOICE_URL")).href.replace(/\/+$/, "");

  const home = text("ORQ_RELAY_HOME") || null;
  if (home && !/^[A-Za-z0-9.:_-]{1,253}$/.test(home)) throw new ConfigError("ORQ_RELAY_HOME tiene que ser un nombre de máquina o una dirección IP.");

  const pcHome = text("ORQ_RELAY_PC_HOME") || null;
  if (pcHome && !/^[A-Za-z0-9.:_-]{1,253}$/.test(pcHome)) throw new ConfigError("ORQ_RELAY_PC_HOME tiene que ser un nombre de máquina o una dirección IP.");

  const proxy = text("ORQ_RELAY_PROXY") || null;
  if (proxy && !/^[A-Za-z0-9.:_/-]{1,253}$/.test(proxy)) throw new ConfigError("ORQ_RELAY_PROXY tiene que ser un nombre de máquina, una dirección IP o una red (a.b.c.d/n).");

  // The door is on unless it is turned off in so many words: a typo must not leave it open.
  const doorSetting = text("ORQ_RELAY_DOOR").toLowerCase() || "on";
  if (doorSetting !== "on" && doorSetting !== "off") throw new ConfigError("ORQ_RELAY_DOOR tiene que ser on u off.");
  const hours = text("ORQ_RELAY_DOOR_HOURS") === "" ? 12 : Number(text("ORQ_RELAY_DOOR_HOURS"));
  if (!Number.isFinite(hours) || hours <= 0 || hours > MAX_DOOR_HOURS) {
    throw new ConfigError(`ORQ_RELAY_DOOR_HOURS tiene que ser un número de horas mayor que cero y como mucho ${MAX_DOOR_HOURS}.`);
  }
  let door: Config["door"] = null;
  if (doorSetting === "on") {
    // A door key is made for one site and proves itself to that site only: the relay has to know its own name.
    if (origin === null || host === null) {
      throw new ConfigError("La puerta necesita ORQ_RELAY_URL (la URL pública del relé). Ponla, o apaga la puerta con ORQ_RELAY_DOOR=off.");
    }
    door = { rp: host, origin, hours };
  }

  const wakeSetting = text("ORQ_RELAY_WAKE").toLowerCase() || "off";
  if (wakeSetting !== "on" && wakeSetting !== "off") throw new ConfigError("ORQ_RELAY_WAKE tiene que ser on u off.");
  const dataDir = text("ORQ_RELAY_DATA") || "/data";

  return {
    token,
    port,
    dataDir,
    url,
    origin,
    home,
    pcHome,
    proxy,
    door,
    cacheBytes: Math.floor(gb * 1024 * 1024 * 1024),
    voiceUrl,
    wakeDir: wakeSetting === "on" ? join(dataDir, "wake") : null,
  };
}
