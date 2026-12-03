/** The relay as a process: `Bun.serve` around the routes of `http.ts` and the decisions of `core.ts`.
 *
 * This is the only file that needs Bun, and it is kept thin on purpose: it reads the configuration,
 * opens the database and the file cache, and binds three things the rest cannot do by itself: the
 * listening socket, the WebSocket upgrade, and each request's idle timeout.
 *
 * It listens on plain HTTP: TLS ends at the gateway in front of it, which also writes the client's real
 * address in `X-Real-IP` (believed only from that gateway: `ORQ_RELAY_PROXY`). Nothing here is published
 * to the host; the gateway reaches it by name.
 */

import { mkdir } from "node:fs/promises";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { AppStore } from "./apk.ts";
import { ConfigError, GOOD_TOKEN, loadConfig } from "./config.ts";
import { LIMITS, Relay, systemClock } from "./core.ts";
import type { Sock } from "./core.ts";
import { FileCache } from "./files.ts";
import { HomeFilter, ProxyTrust } from "./home.ts";
import type { Resolver } from "./home.ts";
import { createApp } from "./http.ts";
import type { SocketData } from "./http.ts";
import { generateVapidKeys, Pusher, Vapid } from "./push.ts";
import type { VapidKeys } from "./push.ts";
import { getMeta, openDb, setMeta } from "./store.ts";
import { requestWake } from "./wake.ts";

// The relay has no packages at all, Bun's type declarations included: the runtime is described here
// only as far as this file uses it.
interface BunSocket {
  data: SocketData;
  send(text: string): number; // bytes sent; -1: queued behind a slow reader; 0: dropped
  close(code?: number, reason?: string): void;
}
interface BunServer {
  port: number;
  requestIP(req: Request): { address: string } | null;
  upgrade(req: Request, options: { data: SocketData }): boolean;
  timeout(req: Request, seconds: number): void;
  stop(closeActiveConnections?: boolean): Promise<void>;
}
declare const Bun: { serve(options: Record<string, unknown>): BunServer };

export interface StartOptions {
  /** The variables to read instead of the process's own. */
  env?: Record<string, string | undefined>;
  /** The folder with the web client; by default, `web/` next to `src/`. */
  webDir?: string;
  fetch?: typeof fetch;
  resolver?: Resolver;
  log?: (line: string) => void;
}

export interface Running {
  port: number;
  stop(): Promise<void>;
}

/** Bun cuts a connection that is silent for this long (seconds; 255 is its ceiling). The stream to the
 * computer and the wait for the voice service set their own. */
const IDLE_S = 120;
const SWEEP_MS = 10 * 60_000;

export async function startRelay(options: StartOptions = {}): Promise<Running> {
  const log = options.log ?? ((line: string) => console.log(`[orq-relay] ${line}`));
  const config = loadConfig(options.env ?? process.env);
  const doFetch = options.fetch ?? fetch;

  await mkdir(config.dataDir, { recursive: true });
  const db = await openDb(join(config.dataDir, "relay.db"));

  // The VAPID pair is made once and kept: the phones subscribed with its public half.
  let keys: VapidKeys;
  const kept = getMeta(db, "vapid");
  if (kept) {
    keys = JSON.parse(kept) as VapidKeys;
  } else {
    keys = await generateVapidKeys();
    setMeta(db, "vapid", JSON.stringify(keys));
    log("avisos: par de claves VAPID creado");
  }
  // `sub` is the relay's own https URL, never an e-mail address; without one it is left out
  const vapid = await Vapid.load(keys, config.url !== null && config.url.startsWith("https://") ? config.url : null);

  const files = new FileCache(join(config.dataDir, "files"), db, config.cacheBytes, () => Date.now(), log);
  await files.init(); // also what clears from disk the deliveries an older version stored in the clear
  const apps = new AppStore(join(config.dataDir, "app"), db, () => Date.now(), log);
  await apps.init();

  const core = new Relay({
    db, token: config.token, clock: systemClock, voice: config.voiceUrl !== null, pushKey: vapid.publicKey,
    door: config.door, app: () => apps.current(), log,
    wake: config.wakeDir === null ? null : (pc, target) => requestWake(config.wakeDir as string, pc, target, Date.now()),
  });
  const pusher = new Pusher(vapid, doFetch, () => Date.now(), (endpoint) => core.forgetEndpoint(endpoint), log);
  core.onNotice = (devs) => void pusher.send(core.endpoints(devs));

  const home = config.home ? new HomeFilter(config.home, options.resolver, log) : null;
  if (home) {
    await home.refresh(); // known before the first request
    home.start();
  }
  // The computer's routes may stay at home while the rest is open to anybody.
  const pcHome = config.pcHome ? new HomeFilter(config.pcHome, options.resolver, log) : null;
  if (pcHome) {
    await pcHome.refresh();
    pcHome.start();
  }
  const proxy = config.proxy ? new ProxyTrust(config.proxy, options.resolver, log) : null;
  if (proxy) {
    await proxy.refresh();
    proxy.start();
  }

  const app = createApp({
    core,
    files,
    apps,
    pushKey: vapid.publicKey,
    home,
    pcHome,
    proxy,
    origin: config.origin,
    voiceUrl: config.voiceUrl,
    webDir: options.webDir ?? fileURLToPath(new URL("../web/", import.meta.url)),
    fetch: doFetch,
    now: () => Date.now(),
    log,
  });

  const server = Bun.serve({
    port: config.port,
    hostname: "0.0.0.0",
    development: false, // errors never render Bun's debug page
    idleTimeout: IDLE_S,
    // Bun's own ceiling for a body, above the largest the protocol allows (a file). Each route then
    // enforces its own, smaller, limit while it reads.
    maxRequestBodySize: LIMITS.file + 1024 * 1024,

    fetch(req: Request, srv: BunServer) {
      return app.handle(req, {
        address: srv.requestIP(req)?.address ?? null,
        upgrade: (data) => srv.upgrade(req, { data }),
        timeout: (seconds) => srv.timeout(req, seconds),
      });
    },

    websocket: {
      maxPayloadLength: LIMITS.frame, // a larger frame closes the socket (1009) before it is read whole
      idleTimeout: 60, // the phone pings every 25 s
      // What may wait for one phone that is not reading. Small on purpose: the container has 256 MB for
      // everything, and a phone that falls this far behind is better off reconnecting to a fresh picture.
      backpressureLimit: 2 * 1024 * 1024,
      perMessageDeflate: false, // what travels here carries secrets: no compression to measure them by

      open(ws: BunSocket) {
        ws.data.sock = core.connect(
          {
            send(text) {
              try {
                // 0: the phone is not reading and its queue is full. It would miss a message and never
                // know: closed instead, so that it reconnects and asks for a fresh picture.
                if (ws.send(text) === 0) ws.close(1013, "saturado");
              } catch {
                // closing
              }
            },
            close(code, reason) {
              try {
                ws.close(code, reason);
              } catch {
                // closed already
              }
            },
          },
          ws.data.addr,
          ws.data.dev,
        );
      },
      message(ws: BunSocket, message: unknown) {
        if (typeof message !== "string") {
          ws.close(1003, "solo texto");
          return;
        }
        // a reply at the door is checked in its own time; the core answers on the socket and never rejects
        if (ws.data.sock) void core.receive(ws.data.sock as Sock, message);
      },
      close(ws: BunSocket) {
        if (ws.data.sock) core.disconnect(ws.data.sock as Sock);
      },
    },

    error(error: Error) {
      log(`error sin atender: ${error.message}`);
      return new Response(JSON.stringify({ ok: false, error: "internal" }), {
        status: 500,
        headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff" },
      });
    },
  });

  const sweeper = setInterval(() => {
    core.sweep();
    app.sweep();
  }, SWEEP_MS);
  (sweeper as { unref?: () => void }).unref?.();

  log(`escuchando en el puerto ${server.port}; datos en ${config.dataDir}`);
  log(config.origin ? `URL pública: ${config.url}` : "ORQ_RELAY_URL no está puesta: no se comprueba Origin y los avisos pueden ser rechazados");
  log(config.home ? `filtro de casa activo (${config.home})` : "sin filtro de casa: atiende a cualquier red");
  log(config.pcHome
    ? `las rutas del ordenador (/pc/) solo se atienden desde casa (${config.pcHome})`
    : "ORQ_RELAY_PC_HOME no está puesta: las rutas del ordenador (/pc/) se atienden desde cualquier red que entre");
  // its length, never the token
  if (config.token.length < GOOD_TOKEN) log(`aviso: ORQ_RELAY_TOKEN tiene menos de ${GOOD_TOKEN} caracteres; conviene uno de 32 bytes al azar (openssl rand -base64 32)`);
  log(config.proxy
    ? `X-Real-IP se cree solo si viene de ${config.proxy}`
    : "ORQ_RELAY_PROXY no está puesta: X-Real-IP se ignora y el cliente es quien conecta (detrás de un gateway, todos serían el gateway)");
  log(config.door
    ? `puerta activa para ${config.door.rp}: haberla pasado vale ${config.door.hours} h`
    : "ORQ_RELAY_DOOR=off: sin puerta, basta la clave del teléfono para entrar");
  const published = apps.current();
  log(published ? `app de Android publicada: ${published.name} (${published.code})` : "sin app de Android publicada");
  log(config.voiceUrl ? `voz en ${config.voiceUrl}` : "sin servicio de voz");
  log(`caché de entregas: ${(files.total() / 1e9).toFixed(2)} de ${(config.cacheBytes / 1e9).toFixed(2)} GB`);

  return {
    port: server.port,
    async stop() {
      clearInterval(sweeper);
      home?.stop();
      pcHome?.stop();
      proxy?.stop();
      core.shutdown();
      await server.stop(true);
      db.close();
    },
  };
}

if (import.meta.main) {
  try {
    const running = await startRelay();
    const bye = (): void => {
      void running.stop().finally(() => process.exit(0));
    };
    process.on("SIGTERM", bye);
    process.on("SIGINT", bye);
  } catch (error) {
    const why = error instanceof ConfigError ? error.message : `no pudo arrancar: ${error instanceof Error ? error.message : String(error)}`;
    console.error(`[orq-relay] ${why}`);
    process.exit(1);
  }
}
