// orq-voz: supervisor de whisper-server.
//
// whisper-server carga el modelo al arrancar y lo deja residente: no tiene carga
// perezosa ni descarga por inactividad. En una placa ARM con GPU NVIDIA y memoria
// compartida la RAM es una sola para CPU y GPU, así que este proceso lo lanza al primer pedido y lo mata tras
// VOZ_INACTIVO_MIN minutos sin uso. El relé habla con http://orq-voz:8080.
//
//   GET  /health     → {"modelo": "...", "cargado": true|false}  (no lo carga)
//   POST /inference  → se reenvía tal cual a whisper-server (multipart: file,
//                      language, response_format…); la primera vez espera la carga.

import { readFileSync } from "node:fs";

const PUERTO = Number(process.env.PORT ?? 8080);
const INTERNO = 8081;
const MODELO = process.env.VOZ_MODELO ?? "/models/ggml-large-v3-turbo.bin";
const INACTIVO_MS = Number(process.env.VOZ_INACTIVO_MIN ?? 10) * 60_000;
const HILOS = process.env.VOZ_HILOS ?? "4";
const IDIOMA = process.env.VOZ_IDIOMA ?? "es";
const ESPERA_CARGA_MS = 120_000;

let proc: ReturnType<typeof Bun.spawn> | null = null;
let listo: Promise<void> | null = null;
let temporizador: Timer | null = null;
let enCurso = 0;

function log(...a: unknown[]) {
  console.log(new Date().toISOString(), ...a);
}

async function responde(): Promise<boolean> {
  try {
    const r = await fetch(`http://127.0.0.1:${INTERNO}/`, { signal: AbortSignal.timeout(1000) });
    return r.ok;
  } catch {
    return false;
  }
}

// En placas ARM con GPU NVIDIA y memoria compartida, cudaMalloc puede fallar con «out of memory»
// aunque MemAvailable diga que sobra: la memoria está en caché de páginas y nvmap no espera a que el
// kernel la recupere. En pruebas con 8 GB compartidos falló así cada carga (aborto 134, luego
// «NvMapMemAllocInternalTagged … error 12» con reservas de 30-93 MiB) con 4,5 GB «disponibles» y solo
// ~280 MB libres de verdad. Esperar no basta: lo que la arregla es que un proceso ocupe memoria
// anónima y la suelte, porque eso obliga al kernel a vaciar caché. Con ~2,5 GB así, MemFree pasó de
// 272 MB a 2,9 GB y el modelo cargó al primer intento.
const INTENTOS = 3;
/** Memoria libre de verdad (MemFree) por debajo de la cual se hace sitio antes de cargar. */
const LIBRE_MIN_MB = Number(process.env.VOZ_LIBRE_MIN_MB ?? 1500);
/** Cuánta memoria anónima ocupa y suelta el proceso que hace sitio. Cabe en el límite de 2 GB del
 * contenedor con el modelo aún sin cargar. 0: no se hace sitio. */
const EXPRIMIR_MB = Number(process.env.VOZ_EXPRIMIR_MB ?? 1200);

function memLibreMb(): number | null {
  try {
    const m = /^MemFree:\s+(\d+) kB/m.exec(readFileSync("/proc/meminfo", "utf8"));
    return m ? Math.round(Number(m[1]) / 1024) : null;
  } catch {
    return null;
  }
}

/** Un proceso aparte toca cada página de EXPRIMIR_MB y termina: al salir, todo vuelve al sistema y el
 * kernel ya soltó la caché que hacía falta. Aparte, para no depender del recolector de Bun. */
async function hacerSitio(siempre: boolean): Promise<void> {
  if (EXPRIMIR_MB <= 0) return;
  const antes = memLibreMb();
  if (!siempre && antes !== null && antes >= LIBRE_MIN_MB) return;
  const t0 = performance.now();
  const p = Bun.spawn(["bun", "-e",
    `const n=${EXPRIMIR_MB}*1048576;const b=new Uint8Array(n);for(let i=0;i<n;i+=4096)b[i]=1;`],
    { stdout: "ignore", stderr: "inherit" });
  await p.exited;
  log(`sitio hecho: MemFree ${antes ?? "?"} → ${memLibreMb() ?? "?"} MB en ${((performance.now() - t0) / 1000).toFixed(1)} s`);
}

// Una sola carga a la vez: dos pedidos que llegan juntos esperan la misma.
let cargando: Promise<void> | null = null;

function arrancar(): Promise<void> {
  if (listo) return listo;
  cargando ??= cargar().finally(() => { cargando = null; });
  return cargando;
}

async function cargar(): Promise<void> {
  for (let i = 1; ; i++) {
    try {
      await hacerSitio(i > 1);
      return await arrancarUnaVez();
    } catch (e) {
      if (i >= INTENTOS) throw e;
      log(`intento ${i} fallido (${(e as Error).message}); reintento en ${i * 2} s`);
      await Bun.sleep(i * 2000);
    }
  }
}

function arrancarUnaVez(): Promise<void> {
  if (listo) return listo;
  const t0 = performance.now();
  log("cargando", MODELO);
  const p = Bun.spawn(
    ["whisper-server", "-m", MODELO, "--host", "127.0.0.1", "--port", String(INTERNO),
     "--convert", "--tmp-dir", "/tmp", "-l", IDIOMA, "-t", HILOS],
    { stdout: "inherit", stderr: "inherit" },
  );
  proc = p;
  p.exited.then((codigo) => {
    log("whisper-server terminó, código", codigo);
    if (proc === p) { proc = null; listo = null; }
  });
  listo = (async () => {
    while (performance.now() - t0 < ESPERA_CARGA_MS) {
      if (proc !== p) throw new Error("whisper-server terminó durante la carga");
      if (await responde()) {
        log(`modelo listo en ${((performance.now() - t0) / 1000).toFixed(1)} s`);
        return;
      }
      await Bun.sleep(200);
    }
    p.kill();
    throw new Error("whisper-server no respondió a tiempo");
  })();
  listo.catch(() => { if (proc === p) { proc = null; listo = null; } });
  return listo;
}

function soltar() {
  if (enCurso > 0 || !proc) return;
  log(`sin uso por ${INACTIVO_MS / 60_000} min: se suelta el modelo`);
  proc.kill("SIGTERM");
}

function reprogramar() {
  if (temporizador) clearTimeout(temporizador);
  temporizador = setTimeout(soltar, INACTIVO_MS);
}

Bun.serve({
  port: PUERTO,
  maxRequestBodySize: 26 * 1024 * 1024,
  idleTimeout: 255,
  async fetch(req) {
    const url = new URL(req.url);
    if (url.pathname === "/health") {
      return Response.json({ modelo: MODELO.split("/").pop(), cargado: proc !== null && (await responde()) });
    }
    if (url.pathname !== "/inference" || req.method !== "POST") {
      return new Response("no encontrado", { status: 404 });
    }
    enCurso++;
    try {
      await arrancar();
      const cuerpo = await req.arrayBuffer();
      return await fetch(`http://127.0.0.1:${INTERNO}/inference`, {
        method: "POST",
        headers: { "content-type": req.headers.get("content-type") ?? "" },
        body: cuerpo,
      });
    } catch (e) {
      log("error:", (e as Error).message);
      return Response.json({ error: "voz no disponible" }, { status: 503 });
    } finally {
      enCurso--;
      reprogramar();
    }
  },
});

for (const s of ["SIGTERM", "SIGINT"] as const) {
  process.on(s, () => { proc?.kill("SIGTERM"); process.exit(0); });
}

log(`orq-voz en :${PUERTO}, modelo ${MODELO}, se suelta tras ${INACTIVO_MS / 60_000} min sin uso`);
