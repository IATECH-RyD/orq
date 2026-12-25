// Demo mode (`?demo`): a scripted session that stands in for the relay and the PC, so every screen
// can be seen without a backend. It speaks to the store with the same messages the relay would
// send (snapshot, state, ev, presence, notice) and answers orders by changing its own state.
//
// `?demo=<variant>` shows the other states: unpaired, pairing, door, expired, pair_failed, home_only,
// unauthorized, unreachable (no relay, nothing kept), sinrele (no relay, last picture kept),
// offline (PC off, picture from the relay), vacio (no tickets), sinmaestro, antiguo (a computer whose orq predates
// the full power, «Integrar todos», «Te toca» and the same-lab mark: it sends none of them).
//
// The plain demo has one of everything the palette has a colour for: a permission (violet), two
// questions (amber), a ticket ready (green), one that failed (red), one held by a quota (orange), one
// queued and two at work. The nova says the most urgent, the permission. To see what it says of the
// rest, these variants leave the session with only what makes that tone win (the Maestro waiting,
// the agents still at work):
//   fallo     a ticket has just failed: red, with its two flashes (for two minutes; then it is `atasco`)
//   atasco    a ticket failed a while ago and still waits: red, with a ring
//   cuota     a ticket is held by a quota: orange
//   pregunta  the Maestro's questions wait: amber
//   listo     a ticket is ready to be integrated: green
//   reposo    nothing waits and nobody works: the quiet cyan

import { S, apply, emit, setPhase, setLink, setSid } from './state.js';
import { OrderError, fileKind } from './net.js';
import { PLAN_REF, maestroRows, findFile, drawn } from './demo-artefactos.js';

const SID = '9f2c41aa07b3-5e1d0c77';
const SID2 = '9f2c41aa07b3-a41c9e02';
const SID3 = '9f2c41aa07b3-0b77e5d1';   // a session opened once by mistake, offline for days

const now = () => Date.now() / 1000;
const clone = (x) => JSON.parse(JSON.stringify(x));

const LAB_NAME = { anthropic: 'Anthropic', google: 'Google', openai: 'OpenAI', alibaba: 'Alibaba (Qwen)', stability: 'Stability AI' };
function req(label, lab) {
  const [model, effort] = label.slice(label.indexOf(':') + 1).split('@');
  return { label, model, effort: effort || null, lab, lab_name: LAB_NAME[lab] };
}

const NEON = req('agy:gemini-4-neon@high', 'google');
const FLASH = req('agy:gemini-3.8-flash', 'google');
const SONNET = req('claude:sonnet@medium', 'anthropic');
const HAIKU = req('claude:haiku', 'anthropic');
const GPT = req('codex:gpt-5.5@high', 'openai');
const QWEN = req('ollama:qwen3-coder:30b', 'alibaba');
const SDXL = req('comfy:sdxl-base-1.0', 'stability');

// -- the deliveries of T-012 ---------------------------------------------------

const REPORT = `# T-012 · Calendario de horas libres sin reservas dobles

**Estado:** listo para revisar · rama \`orq/t-012\` · 5 archivos, +248 −37

## Qué se hizo

1. \`reservarHora()\` trabaja en una transacción con bloqueo de fila sobre la hora: dos personas que pulsan a la vez no pueden quedarse la misma.
2. Al elegir una hora queda **apartada 10 minutos** mientras se paga; si no se paga, vuelve a estar libre.
3. Las horas se guardan en UTC y se enseñan en la zona horaria del navegador.
4. Pruebas unitarias de la reserva y una de Playwright con dos navegadores a la vez.

## Cómo probarlo

- \`npm run dev\` y abre \`/reservar\` en dos ventanas.
- Elige la misma hora en las dos y pulsa «Reservar» a la vez: una lo consigue, la otra ve «Esa hora acaba de ocuparse».
- Cambia la zona horaria del sistema: las horas se mueven de sitio, la reserva no.

| Caso | Antes | Ahora |
| --- | --- | --- |
| Dos reservas a la vez | 1 de cada 12 duplicada | 0 de 200 |
| Carga del calendario | 1,4 s | 0,6 s |
| Consultas por página | 31 | 2 |

## Lo que no toqué

- El plazo para cancelar: depende de la decisión **D-004**.
- El cobro: va en su propio ticket (T-013).

> Nota para quien revise: \`APARTADO_MINUTOS\` está en \`src/config.ts\`, así que se ajusta sin tocar la lógica.

\`\`\`ts
const hora = await tx.hora.findFirst({ where: { id, estado: 'libre' }, lock: 'update' });
\`\`\`

Más detalle del patrón en https://www.postgresql.org/docs/current/explicit-locking.html

![captura del calendario](https://example.invalid/captura.png)
`;

const VERDICT_R0 = `# Veredicto de codex:gpt-5.5@high: REQUEST_CHANGES

T-012 Calendario de horas libres sin reservas dobles · ronda 0 · commit \`8c41f0e\`

El calendario hace lo pedido, pero la reserva comprueba y luego inserta sin transacción, y las fechas dependen de la zona horaria del servidor.

## Hallazgos

### 1. blocker · \`src/reservas/reservar.ts:42\` · cita verificada

\`\`\`ts
const libre = await db.hora.count({ where: { id, estado: 'libre' } });
if (libre) await db.reserva.create({ data: { horaId: id, usuarioId } });
\`\`\`

Dos peticiones a la vez ven la hora libre y las dos la reservan. **Arreglo:** una transacción con bloqueo de fila, o un índice único sobre \`horaId\`.

### 2. major · \`src/calendario/semana.ts:18\` · cita verificada

\`\`\`ts
const inicio = new Date(fecha.getFullYear(), fecha.getMonth(), fecha.getDate());
\`\`\`

Usa la zona horaria del servidor: a quien reserva desde otra zona se le corren las horas. **Arreglo:** trabajar en UTC y convertir en el cliente.

### 3. minor · \`tests/reservar.test.ts:9\` · cita verificada

\`\`\`ts
test('reserva', () => { /* TODO */ });
\`\`\`

La prueba no comprueba nada.

## Criterios

- [x] Se ven las horas libres de la semana
- [ ] Dos personas no pueden reservar la misma hora
- [x] El calendario carga en menos de 1 s

**Independencia:** comprobada: escribió gemini-4-neon (Google), revisa gpt-5.5 (OpenAI)
`;

const VERDICT_R1 = `# Veredicto de codex:gpt-5.5@high: APPROVE

T-012 Calendario de horas libres sin reservas dobles · ronda 1 · commit \`e27b9d4\`

Los tres hallazgos de la ronda anterior están resueltos. Queda uno menor que no bloquea.

## Hallazgos

### 1. minor · \`src/config.ts:7\` · cita verificada

\`\`\`ts
export const APARTADO_MINUTOS = Number(process.env.APARTADO_MINUTOS);
\`\`\`

Sin valor por defecto: si falta la variable, sale \`NaN\` y ninguna hora se aparta.

## Criterios

- [x] Se ven las horas libres de la semana
- [x] Dos personas no pueden reservar la misma hora
- [x] El calendario carga en menos de 1 s
`;

const PATCH = `diff --git a/src/reservas/reservar.ts b/src/reservas/reservar.ts
index 3f1c2aa..e27b9d4 100644
--- a/src/reservas/reservar.ts
+++ b/src/reservas/reservar.ts
@@ -36,12 +36,21 @@ export async function reservarHora(id: string, usuarioId: string) {
-  const libre = await db.hora.count({ where: { id, estado: 'libre' } });
-  if (libre) await db.reserva.create({ data: { horaId: id, usuarioId } });
-  else throw new HoraOcupada();
+  return db.$transaction(async (tx) => {
+    // the row stays locked until the transaction ends: a second request waits, then sees it taken
+    const hora = await tx.hora.findFirst({ where: { id, estado: 'libre' }, lock: 'update' });
+    if (!hora) throw new HoraOcupada();
+    await tx.hora.update({ where: { id }, data: { estado: 'apartada', hasta: minutosDesdeAhora(APARTADO_MINUTOS) } });
+    return tx.reserva.create({ data: { horaId: id, usuarioId, estado: 'pendiente_de_pago' } });
+  });
 }
diff --git a/src/calendario/semana.ts b/src/calendario/semana.ts
index 91aa0b1..5c0e7f2 100644
--- a/src/calendario/semana.ts
+++ b/src/calendario/semana.ts
@@ -15,7 +15,7 @@ export function inicioDeSemana(fecha: Date) {
-  const inicio = new Date(fecha.getFullYear(), fecha.getMonth(), fecha.getDate());
+  const inicio = new Date(Date.UTC(fecha.getUTCFullYear(), fecha.getUTCMonth(), fecha.getUTCDate()));
diff --git a/tests/reservar.test.ts b/tests/reservar.test.ts
index 2b7d0c1..9a4e3f8 100644
--- a/tests/reservar.test.ts
+++ b/tests/reservar.test.ts
@@ -7,5 +7,14 @@ import { reservarHora } from '../src/reservas/reservar';
-test('reserva', () => { /* TODO */ });
+test('dos reservas a la vez: solo una gana', async () => {
+  const hora = await crearHoraLibre();
+  const [a, b] = await Promise.allSettled([reservarHora(hora.id, 'u1'), reservarHora(hora.id, 'u2')]);
+  expect([a.status, b.status].sort()).toEqual(['fulfilled', 'rejected']);
+});
`;

const LIGHTHOUSE = { pagina: '/reservar', rendimiento: 0.94, accesibilidad: 0.98, lcp_ms: 820, cls: 0.01, consultas_sql: 2, dispositivo: 'móvil simulado', muestras: 5 };

const FILES = [
  { name: 'T-012-autor-r1.md', type: 'text', bytes: REPORT.length, attachment: false },
  { name: 'T-012-revisor-r1.md', type: 'text', bytes: VERDICT_R1.length, attachment: false },
  { name: 'T-012-revisor-r0.md', type: 'text', bytes: VERDICT_R0.length, attachment: false },
  { name: 'T-012.patch', type: 'text', bytes: PATCH.length, attachment: false },
  { name: 'T-012-adjuntos/captura-calendario.png', type: 'image', bytes: 184320, attachment: true },
  { name: 'T-012-adjuntos/recorrido-reserva.webm', type: 'video', bytes: 412000, attachment: true },
  { name: 'T-012-adjuntos/sonido-aviso.wav', type: 'audio', bytes: 22094, attachment: true },
  { name: 'T-012-adjuntos/lighthouse-reservar.json', type: 'text', bytes: 190, attachment: true },
  { name: 'T-012-adjuntos/notas-de-diseno.pdf', type: 'pdf', bytes: 620, attachment: true },
  { name: 'T-012-adjuntos/reservas-preview.zip', type: 'other', bytes: 3874210, attachment: true },
];

const TEXTS = {
  'T-012-autor-r1.md': REPORT,
  'T-012-revisor-r1.md': VERDICT_R1,
  'T-012-revisor-r0.md': VERDICT_R0,
  'T-012.patch': PATCH,
  'T-012-adjuntos/lighthouse-reservar.json': JSON.stringify(LIGHTHOUSE),
  'T-009-autor-r0.md': '# T-009 · Inicio de sesión con enlace por correo\n\nEntrar sin contraseña: un enlace de un solo uso que caduca a los 15 minutos. La sesión queda en una cookie `HttpOnly` y `SameSite=Lax`.\n\n- [x] Enlace de un solo uso\n- [x] Caduca a los 15 min\n- [x] Cookie segura\n',
  'T-018-revisor-r0.md': '# Veredicto de claude:haiku: APPROVE\n\n- Ronda: 0\n- Modo: auditoría ciega\n- Independencia: NO, escribió claude:sonnet (Anthropic) y revisa claude:haiku (Anthropic)\n\n## Resumen\n\nEl aviso de cambio de hora se manda al reservar y al mover una reserva. Sin hallazgos que bloqueen.\n',
  'T-014-revisor-r0.md': '# Veredicto de ollama:qwen3-coder:30b: APPROVE\n\nLos recordatorios se programan 24 h antes en la zona horaria de la reserva, y una reserva cancelada borra el suyo de la cola. Sin hallazgos que bloqueen.\n',
};

/** The booking page, drawn: a week of slots, the busy ones grey, and a pointer that picks one. */
function scene(ctx, w, h, t) {
  ctx.fillStyle = '#0d1520';
  ctx.fillRect(0, 0, w, h);
  ctx.fillStyle = '#131f2e';
  ctx.fillRect(0, 0, w, h * 0.12);
  ctx.fillStyle = '#e9eff5';
  ctx.font = `600 ${Math.round(h / 22)}px system-ui, sans-serif`;
  ctx.fillText('Reservas · semana del 7', w * 0.04, h * 0.08);
  ctx.font = `${Math.round(h / 34)}px system-ui, sans-serif`;
  ctx.fillStyle = '#8aa0b4';
  ctx.fillText('hora local del navegador', w * 0.7, h * 0.08);
  const days = ['lun', 'mar', 'mié', 'jue', 'vie'];
  const rows = 6;
  const x0 = w * 0.1;
  const y0 = h * 0.22;
  const cw = (w * 0.86) / days.length;
  const ch = (h * 0.7) / rows;
  const busy = new Set(['0-1', '1-3', '2-0', '2-4', '3-2', '4-1', '4-5', '0-4']);
  const pick = [1, 2];
  ctx.font = `${Math.round(h / 30)}px ui-monospace, monospace`;
  days.forEach((d, i) => {
    ctx.fillStyle = '#8aa0b4';
    ctx.fillText(d, x0 + i * cw + cw * 0.36, y0 - h * 0.03);
  });
  for (let r = 0; r < rows; r++) {
    ctx.fillStyle = '#5f7488';
    ctx.fillText(`${9 + r}:00`, w * 0.015, y0 + r * ch + ch * 0.6);
    for (let i = 0; i < days.length; i++) {
      const taken = busy.has(`${i}-${r}`);
      const chosen = i === pick[0] && r === pick[1] && t > 0.55;
      ctx.fillStyle = chosen ? '#5fd7ff' : taken ? '#253142' : '#173a3a';
      ctx.fillRect(x0 + i * cw + 4, y0 + r * ch + 4, cw - 8, ch - 8);
      if (!taken && !chosen) {
        ctx.strokeStyle = 'rgba(95,215,135,.55)';
        ctx.lineWidth = 2;
        ctx.strokeRect(x0 + i * cw + 4, y0 + r * ch + 4, cw - 8, ch - 8);
      }
    }
  }
  // the pointer travels to the slot and taps it
  const tx = x0 + pick[0] * cw + cw * 0.5;
  const ty = y0 + pick[1] * ch + ch * 0.5;
  const k = Math.min(1, t / 0.5);
  const px = w * 0.85 + (tx - w * 0.85) * k;
  const py = h * 0.95 + (ty - h * 0.95) * k;
  ctx.fillStyle = '#ffffff';
  ctx.beginPath();
  ctx.moveTo(px, py);
  ctx.lineTo(px + 14, py + 30);
  ctx.lineTo(px + 20, py + 18);
  ctx.lineTo(px + 32, py + 16);
  ctx.closePath();
  ctx.fill();
  if (t > 0.55) {
    ctx.fillStyle = '#e9eff5';
    ctx.fillRect(tx - cw * 0.2, ty - ch * 1.25, cw * 1.6, ch * 0.62);
    ctx.fillStyle = '#0d1520';
    ctx.font = `600 ${Math.round(h / 32)}px system-ui, sans-serif`;
    ctx.fillText('mar 11:00 · apartada 10 min', tx - cw * 0.14, ty - ch * 0.86);
  }
}

function canvasBlob(canvas, type) {
  return new Promise((resolve, reject) => canvas.toBlob((b) => (b ? resolve(b) : reject(new Error('sin imagen'))), type));
}

async function demoImage() {
  const canvas = document.createElement('canvas');
  canvas.width = 1280;
  canvas.height = 720;
  scene(canvas.getContext('2d'), 1280, 720, 0.72);
  return canvasBlob(canvas, 'image/png');
}

function demoVideo() {
  return new Promise((resolve, reject) => {
    const canvas = document.createElement('canvas');
    canvas.width = 640;
    canvas.height = 360;
    if (!canvas.captureStream || !window.MediaRecorder) {
      reject(new OrderError('Este navegador no puede generar el vídeo de la demostración.', 'file'));
      return;
    }
    const ctx = canvas.getContext('2d');
    const type = ['video/webm;codecs=vp9', 'video/webm;codecs=vp8', 'video/webm'].find((t) => MediaRecorder.isTypeSupported(t));
    if (!type) {
      reject(new OrderError('Este navegador no puede generar el vídeo de la demostración.', 'file'));
      return;
    }
    const recorder = new MediaRecorder(canvas.captureStream(30), { mimeType: type });
    const chunks = [];
    recorder.ondataavailable = (e) => e.data.size && chunks.push(e.data);
    recorder.onstop = () => resolve(new Blob(chunks, { type: 'video/webm' }));
    const started = performance.now();
    const frame = () => {
      const p = (performance.now() - started) / 2600;
      scene(ctx, 640, 360, Math.min(1, p));
      if (p < 1.1) setTimeout(frame, 33);
      else recorder.stop();
    };
    recorder.start();
    frame();
  });
}

function demoAudio() {
  const rate = 22050;
  const count = Math.floor(rate * 0.5);
  const buffer = new ArrayBuffer(44 + count * 2);
  const view = new DataView(buffer);
  const text = (at, s) => [...s].forEach((c, k) => view.setUint8(at + k, c.charCodeAt(0)));
  text(0, 'RIFF');
  view.setUint32(4, 36 + count * 2, true);
  text(8, 'WAVEfmt ');
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, rate, true);
  view.setUint32(28, rate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  text(36, 'data');
  view.setUint32(40, count * 2, true);
  let phase = 0;
  for (let k = 0; k < count; k++) {
    const p = k / count;
    phase += (2 * Math.PI * (320 + 900 * p)) / rate;
    view.setInt16(44 + k * 2, Math.sin(phase) * (1 - p) ** 1.5 * 0.5 * 32767, true);
  }
  return new Blob([buffer], { type: 'audio/wav' });
}

function demoPdf() {
  const objects = [
    '<< /Type /Catalog /Pages 2 0 R >>',
    '<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
    '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 420 300] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>',
    null,
    '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
  ];
  const stream = 'BT /F1 20 Tf 40 230 Td (Notas de diseno: calendario) Tj 0 -34 Td /F1 12 Tf (Horas de 60 min; al elegir una queda apartada 10 min.) Tj 0 -20 Td (Todo en UTC; se muestra en la hora local. Demostracion de orq.) Tj ET';
  objects[3] = `<< /Length ${stream.length} >>\nstream\n${stream}\nendstream`;
  let out = '%PDF-1.4\n';
  const offsets = [];
  objects.forEach((body, k) => {
    offsets.push(out.length);
    out += `${k + 1} 0 obj\n${body}\nendobj\n`;
  });
  const xref = out.length;
  out += `xref\n0 ${objects.length + 1}\n0000000000 65535 f \n` + offsets.map((o) => String(o).padStart(10, '0') + ' 00000 n \n').join('');
  out += `trailer\n<< /Size ${objects.length + 1} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF`;
  return new Blob([out], { type: 'application/pdf' });
}

// -- the session ---------------------------------------------------------------

/**
 * What the demo was asked for, for the walk-through in Chrome (relay/test/e2e/recorrido.mjs), which imports this
 * same module: every file opened (`origin/name`), and a wait it may put before the index (to see that a file
 * which does not need the index does not wait for it).
 */
// what the walk (relay/test/e2e/recorrido.mjs) reads and steers: files asked for, how long the index takes, how
// many times the fingerprint was asked (`presence`), a fingerprint that fails, and a plan that changes under the person.
// `ev(agent, kind, summary, data)` is set by the demo: the walk uses it to make something arrive when it wants it.
export const demoLog = { files: [], indexWaitMs: 0, presence: 0, presenceFails: false, planChange: false };

export function createDemo(variant) {
  const t0 = now();
  const timers = new Set();
  let stopped = false;
  let streaming = null;       // the Maestro's turn in progress
  const urls = new Map();
  const dirty = new Set();

  const later = (ms, fn) => {
    const id = setTimeout(() => {
      timers.delete(id);
      if (!stopped) fn();
    }, ms);
    timers.add(id);
    return id;
  };

  const maestroReq = req('claude:fable@high', 'anthropic');
  const D = {
    maestro: { ...maestroReq, engine: 'claude', state: 'PENSANDO', activity: 'escribe', busy: true, context: { tokens: 86400, window: 200000 } },
    conversation: { id: 'C-003', title: 'Reservas: calendario, cobro y recordatorios', events: [] },
    tickets: [],
    fleet: [],
    decisions: [
      // a permission: an agent stopped mid-turn, as src/orq/core/permissions.py words it
      { id: 'D-006', kind: 'permiso', question: 'autor de T-013 (claude:sonnet) pide usar Bash: npm install --save-dev stripe-mock\nPara qué: Probar el webhook contra una pasarela simulada, sin tocar la de verdad.\n«Permitir siempre en este proyecto» añade la regla Bash(npm install*).',
        options: ['Permitir', 'Permitir siempre en este proyecto', 'Rechazar'], recommended: null, interim: null, tickets: ['T-013'], created: t0 - 134, expires: t0 - 134 + 1800 },
      { id: 'D-007', kind: 'decision', created: t0 - 1470, question: 'Falta que confirmes si seguimos con el Plan de implementación v01: tres tickets, el calendario y el cobro uno detrás de otro.', options: ['Seguir con el plan', 'Cambiar el orden de las fases', 'Esperar'], recommended: 'Seguir con el plan', interim: 'Seguir con el plan', tickets: [], artifacts: [PLAN_REF] },
      { id: 'D-004', kind: 'decision', created: t0 - 1800, question: '¿Hasta cuándo se puede cancelar una reserva sin coste?', options: ['Hasta 24 h antes', 'Hasta 2 h antes', 'Siempre'], recommended: 'Hasta 24 h antes', interim: 'Hasta 24 h antes', tickets: ['T-012'] },
      { id: 'D-005', kind: 'decision', created: t0 - 900, question: '¿Con qué se mandan los correos?', options: ['Un servicio de envío con API', 'Un servidor SMTP propio', 'Solo avisos dentro de la app'], recommended: 'Un servicio de envío con API', interim: 'Un servicio de envío con API', tickets: ['T-014'] },
    ],
    auto: { resume: true, held: [{ name: 'Gemini', until: t0 + 2400, tickets: ['T-011'], maestro: false }],
      // what this session works at a time and spends (bridge._limits): the profile's values; this computer has no Codex
      limits: { agents: 2, agents_chosen: false, engines: [
        { id: 'claude', name: 'Claude Code', stop: 0.85, chosen: false },
        { id: 'agy', name: 'Antigravity (Gemini, y Claude/GPT por agy)', stop: 0.85, chosen: false }] } },
    quota: [
      { name: 'Anthropic', windows: [{ key: '5h', used: 0.62, resets_at: t0 + 6480, status: 'allowed' }, { key: '7d', used: 0.38, resets_at: t0 + 3.2 * 86400, status: 'allowed' }] },
      { name: 'Gemini', windows: [{ key: '5h', used: 1, resets_at: t0 + 2400, status: 'rejected' }, { key: '7d', used: 0.11, resets_at: t0 + 5.1 * 86400, status: 'allowed' }] },
      { name: 'Codex', windows: [{ key: '5h', used: 0.87, resets_at: t0 + 2700, status: 'allowed_warning' }, { key: '7d', used: 0.44, resets_at: t0 + 1.4 * 86400, status: 'allowed' }] },
      { name: 'Local', windows: [] },
    ],
    spend: { project: 6.42, all: 11.8 },
    notice: '',
    agentEvents: new Map(),
    conversations: [
      { id: 'C-003', title: 'Reservas: calendario, cobro y recordatorios', maestro: 'claude:fable@high', messages: 14, updated: t0 - 40, current: true },
      { id: 'C-002', title: 'Inicio de sesión y cuentas', maestro: 'agy:gemini-4-neon@high', messages: 31, updated: t0 - 86400 * 1.2, current: false },
      { id: 'C-001', title: 'Arranque del proyecto', maestro: 'claude:fable@high', messages: 22, updated: t0 - 86400 * 4, current: false },
    ],
  };

  const stamp = (ago) => new Date((t0 - ago) * 1000).toTimeString().slice(0, 5);
  D.notice = `${stamp(240)}  T-012 te espera`;

  // full power (bridge.pleno_view): off, switched on once before (there is a summary to read)
  D.pleno = { active: false, may_on: true, max_hours: 24, trail: true };
  D.plenoTrail = [{ id: 'P-20261210-2310-a41c', start: t0 - 86400, until: t0 - 86400 + 8 * 3600, objective: 'Dejar el cobro listo para revisar', by: 'humano',
    end: { kind: 'apagado', by: 'maestro (poder pleno)', ts: t0 - 86400 + 5 * 3600, motivo: 'objetivo cumplido: T-013 en revisión' },
    actions: [[t0 - 86400 + 3600, 'permiso', 'Bash npm install --save-dev stripe-mock (D-003)', 'regla «Permitir siempre» Bash(npm install*)'],
      [t0 - 86400 + 2 * 3600, 'pregunta', 'D-002 contestada: «Una pasarela con modo de pruebas»', '']] }];
  // «Te toca» (bridge.todo_view): what the Maestro left the person to do
  D.todo = { rev: '3be07c51a9d2', updated: t0 - 600, note: '', steps: [
    { n: 1, text: 'Prueba el calendario en el móvil: reserva la misma hora desde dos pestañas a la vez', done: true, done_by: 'humano', done_at: t0 - 300 },
    { n: 2, text: 'Contesta D-004: hasta cuándo se puede cancelar gratis', done: false, done_by: '', done_at: null },
    { n: 3, text: 'Revisa tú T-018: lo auditó un modelo del mismo laboratorio', done: false, done_by: '', done_at: null },
  ] };
  D.lastBatch = null;

  // -- tickets ---------------------------------------------------------------

  /** What holds a ticket as the bridge sends it: `wait`, and the same in `waiting_for` (models.py). */
  function held(kind, text, since) {
    return { wait: { kind, text, since }, waiting_for: { kind, label: text, action: '', reason: kind, since } };
  }

  function ticket(id, kind, title, state, label, extra) {
    const t = {
      id, kind, title, state, label, needs_human: false, active: false, closed: false, round: 0,
      author: null, reviewers: [], cost: 0, files: [], merged: null, merge_requested: false, note: '', updated: t0 - 60,
      brief: '', criteria: [], gates: [], locks: [], history: [], verdicts: [], summary: '', runs: [], actions: [],
      ...extra,
    };
    D.tickets.push(t);
    return t;
  }

  ticket('T-009', 'implement', 'Inicio de sesión con enlace por correo', 'DONE', 'HECHO', {
    closed: true, author: FLASH, reviewers: [SONNET], cost: 0.31, merged: '3fa9c21d08', note: 'integrado en main como 3fa9c21', updated: t0 - 5400,
    files: [{ name: 'T-009-autor-r0.md', type: 'text', bytes: 310, attachment: false }],
    brief: 'Entrar sin contraseña: un enlace de un solo uso por correo, que caduca a los 15 minutos.', gates: ['lint', 'tests'],
    history: [{ ts: t0 - 9000, state: 'AUTHORING', label: 'AUTOR', by: 'orq', note: '' }, { ts: t0 - 7200, state: 'REVIEW', label: 'REVISION', by: 'orq', note: '' },
      { ts: t0 - 6400, state: 'AWAITING_HUMAN', label: 'TE ESPERA', by: 'orq', note: 'veredicto APPROVE: 0 hallazgos' }, { ts: t0 - 5400, state: 'DONE', label: 'HECHO', by: 'humano', note: 'integrado en main como 3fa9c21' }],
    verdicts: [{ reviewer: SONNET.label, mode: 'blind_audit', round: 0, verdict: 'APPROVE', summary: 'Cumple los tres criterios. Sin hallazgos.', findings: 0, verified: 0, report: 'T-009-revisor-r0.md', independence: 'comprobada: escribió gemini-3.8-flash (Google), revisa sonnet (Anthropic)' }],
    runs: [{ role: 'autor', model: FLASH.model, lab: 'google', lab_name: 'Google', turns: 18, cost: 0.19, started: t0 - 9000, ended: t0 - 7300, ok: true },
      { role: 'revisor', model: 'sonnet', effort: 'medium', lab: 'anthropic', lab_name: 'Anthropic', turns: 7, cost: 0.12, started: t0 - 7200, ended: t0 - 6500, ok: true }],
  });

  ticket('T-010', 'implement', 'Entorno de pruebas con Docker Compose', 'FAILED', 'FALLO', {
    needs_human: true, author: FLASH, reviewers: [HAIKU], cost: 0.08, note: 'compuerta e2e: la base de datos no arrancó (el puerto 5432 ya estaba en uso)', updated: t0 - 1900,
    brief: 'Un `docker compose up` que levante la app, Postgres y un buzón de correo de pruebas, para las pruebas de extremo a extremo.', gates: ['e2e'], locks: ['db'], actions: ['requeue', 'reassign', 'cancel'],
    history: [{ ts: t0 - 2600, state: 'AUTHORING', label: 'AUTOR', by: 'orq', note: '' }, { ts: t0 - 2000, state: 'GATE', label: 'COMPUERTAS', by: 'orq', note: 'e2e' },
      { ts: t0 - 1900, state: 'FAILED', label: 'FALLO', by: 'orq', note: 'compuerta e2e: la base de datos no arrancó (el puerto 5432 ya estaba en uso)' }],
    runs: [{ role: 'autor', model: FLASH.model, lab: 'google', lab_name: 'Google', turns: 9, cost: 0.08, started: t0 - 2600, ended: t0 - 2050, ok: true }],
  });

  // held by the quota of Gemini before starting, while Anthropic has margin (bridge._quota_alt)
  ticket('T-011', 'implement', 'Página de precios y planes', 'PAUSED_QUOTA', 'PAUSA CUOTA', {
    needs_human: true, author: FLASH, reviewers: [SONNET], cost: 0, note: 'ventana de 5h agotada en Gemini', updated: t0 - 1200,
    waiting_for: { kind: 'quota_reassign', label: 'Espera cuota de Gemini; Anthropic tiene margen', action: 'reassign_suggested', from_label: 'Gemini', to_label: 'Anthropic', agent: 'claude:sonnet@medium' },
    brief: 'Una página con los tres planes, sus precios y lo que incluye cada uno, enlazada desde la portada.', gates: ['lint', 'tests'], actions: ['reassign', 'requeue', 'cancel'],
    wait: { kind: 'quota', text: 'Espera cuota: ventana de 5h agotada en Gemini', since: t0 - 86400 * 3 },
    history: [{ ts: t0 - 86400 * 3 - 500, state: 'QUEUED', label: 'EN COLA', by: 'maestro', note: '' },
      { ts: t0 - 86400 * 3, state: 'PAUSED_QUOTA', label: 'PAUSA CUOTA', by: 'orq', note: 'ventana de 5h agotada en Gemini' }],
    runs: [],
  });

  ticket('T-012', 'implement', 'Calendario de horas libres sin reservas dobles', 'AWAITING_HUMAN', 'TE ESPERA', {
    needs_human: true, round: 1, author: NEON, reviewers: [GPT], cost: 1.27, note: 'veredicto APPROVE: 1 hallazgos, 1 con cita verificada', updated: t0 - 240,
    files: FILES, actions: ['approve', 'integrate', 'requeue', 'reassign', 'cancel'],
    waiting_for: { kind: 'ready', label: 'Listo para integrar', action: 'integrate' },
    evidence: [
      { gate: 'lint', ok: true, seconds: 8, totals: {}, xml: [], failed: [] },
      { gate: 'tests', ok: true, seconds: 41, totals: { passed: 128, failed: 0, skipped: 2 }, xml: [], failed: [] },
      { gate: 'e2e', ok: true, seconds: 96, totals: {}, xml: [{ file: 'test-results/junit.xml', total: 14, passed: 14, failed: 0, skipped: 0 }], failed: [] },
    ],
    evidence_skipped: ['migraciones'],
    brief: 'Enseñar las horas libres de la semana y reservar una **sin que dos personas puedan quedarse la misma**. Las horas, en la zona horaria de quien reserva.\n\nNo toques el plazo para cancelar: depende de D-004.',
    criteria: ['Se ven las horas libres de la semana', 'Dos personas no pueden reservar la misma hora', 'El calendario carga en menos de 1 s'],
    gates: ['lint', 'tests', 'e2e'], locks: ['db'],
    summary: 'Reserva en una transacción con bloqueo de fila, hora apartada 10 min mientras se paga y fechas en UTC. Una prueba de Playwright con dos navegadores a la vez.',
    history: [
      { ts: t0 - 4200, state: 'QUEUED', label: 'EN COLA', by: 'maestro', note: '' },
      { ts: t0 - 4100, state: 'AUTHORING', label: 'AUTOR', by: 'orq', note: 'toma db' },
      { ts: t0 - 2900, state: 'GATE', label: 'COMPUERTAS', by: 'orq', note: 'lint, tests, e2e' },
      { ts: t0 - 2700, state: 'REVIEW', label: 'REVISION', by: 'orq', note: 'copia de 8c41f0e lista (212 archivos)' },
      { ts: t0 - 2100, state: 'REWORK', label: 'CORRECCION', by: 'orq', note: 'veredicto REQUEST_CHANGES: 3 hallazgos, 3 con cita verificada' },
      { ts: t0 - 2050, state: 'AUTHORING', label: 'AUTOR', by: 'orq', note: 'ronda 1' },
      { ts: t0 - 900, state: 'REVIEW', label: 'REVISION', by: 'orq', note: 'copia de e27b9d4 lista (214 archivos)' },
      { ts: t0 - 240, state: 'AWAITING_HUMAN', label: 'TE ESPERA', by: 'orq', note: 'veredicto APPROVE: 1 hallazgos, 1 con cita verificada' },
    ],
    verdicts: [
      { reviewer: GPT.label, mode: 'blind_audit', round: 0, commit: '8c41f0e', verdict: 'REQUEST_CHANGES', summary: 'El calendario hace lo pedido, pero la reserva comprueba y luego inserta sin transacción, y las fechas dependen de la zona horaria del servidor.', findings: 3, verified: 3, report: 'T-012-revisor-r0.md', independence: 'comprobada: escribió gemini-4-neon (Google), revisa gpt-5.5 (OpenAI)' },
      { reviewer: GPT.label, mode: 'blind_audit', round: 1, commit: 'e27b9d4', verdict: 'APPROVE', summary: 'Los tres hallazgos de la ronda anterior están resueltos. Queda uno menor que no bloquea.', findings: 1, verified: 1, report: 'T-012-revisor-r1.md', independence: 'comprobada: escribió gemini-4-neon (Google), revisa gpt-5.5 (OpenAI)' },
    ],
    // what the PC sends with the whole ticket (bridge.review_rounds): each round with its criteria and findings
    reviews: [
      { round: 0, reviewer: GPT.label, mode: 'blind_audit', verdict: 'REQUEST_CHANGES', report: 'T-012-revisor-r0.md', author_report: '', independence: 'comprobada: escribió gemini-4-neon (Google), revisa gpt-5.5 (OpenAI)',
        summary: 'El calendario hace lo pedido, pero la reserva comprueba y luego inserta sin transacción, y las fechas dependen de la zona horaria del servidor. Con dos peticiones a la vez se pueden reservar dos veces la misma hora, que es justo lo que el ticket pide evitar. Además falta una prueba que lo demuestre.',
        criteria: [
          { criterion: 'Dos reservas a la misma hora no pueden confirmarse a la vez', status: 'FAIL', evidence: 'src/reservas/crear.ts comprueba con un SELECT y luego hace INSERT sin transacción ni restricción única.' },
          { criterion: 'Las horas libres se calculan en la zona horaria del negocio', status: 'FAIL', evidence: 'calendario.ts usa new Date() del servidor.' },
          { criterion: 'Hay pruebas de la concurrencia', status: 'NOT_CHECKED', evidence: 'La copia de solo lectura no deja ejecutar las pruebas.' },
        ],
        findings: [
          { n: 1, severity: 'blocker', file: 'src/reservas/crear.ts', line: 41, problem: 'Comprobar y luego insertar sin transacción permite dos reservas de la misma hora cuando llegan dos peticiones a la vez.', quote: 'const libre = await hayHueco(hora)\nif (libre) await db.insert(reserva)', fix: 'Una restricción única (recurso, hora) en la tabla y tratar el error de duplicado como «ya reservada».', citation: 'ok' },
          { n: 2, severity: 'major', file: 'src/calendario.ts', line: 18, problem: 'Las horas libres usan la zona horaria del servidor: en un servidor en UTC, el calendario de Madrid sale desplazado una o dos horas.', quote: 'const hoy = new Date()', fix: 'Calcular con la zona del negocio (Temporal o date-fns-tz) y guardar en UTC.', citation: 'ok' },
          { n: 3, severity: 'minor', file: 'src/calendario.ts', line: 77, problem: 'El nombre «getSlots2» no dice qué cambia frente a «getSlots».', quote: 'export function getSlots2(', fix: 'Renombrar a horasLibresDelDia.', citation: 'ok' },
        ], not_checked: ['Que las pruebas pasen: la copia de solo lectura no deja ejecutarlas.'] },
      { round: 1, reviewer: GPT.label, mode: 'blind_audit', verdict: 'APPROVE', report: 'T-012-revisor-r1.md', author_report: '', independence: 'comprobada: escribió gemini-4-neon (Google), revisa gpt-5.5 (OpenAI)',
        summary: 'Los tres hallazgos de la ronda anterior están resueltos. Queda uno menor que no bloquea.',
        criteria: [
          { criterion: 'Dos reservas a la misma hora no pueden confirmarse a la vez', status: 'PASS', evidence: 'Restricción única nueva en la migración 0007 y prueba concurrente en crear.test.ts.' },
          { criterion: 'Las horas libres se calculan en la zona horaria del negocio', status: 'PASS', evidence: 'calendario.ts usa la zona del negocio.' },
          { criterion: 'Hay pruebas de la concurrencia', status: 'PASS', evidence: 'crear.test.ts lanza 20 reservas a la vez y comprueba que solo una se confirma.' },
        ],
        findings: [
          { n: 1, severity: 'minor', file: 'src/calendario.ts', line: 12, line_given: 9, problem: 'La zona del negocio está escrita en el código («Europe/Madrid») en vez de venir de la configuración.', quote: "const ZONA = 'Europe/Madrid'", fix: 'Leerla de la configuración del negocio.', citation: 'ok' },
        ], not_checked: [] },
    ],
    runs: [
      { role: 'autor', model: NEON.model, effort: 'high', lab: 'google', lab_name: 'Google', turns: 34, cost: 0.52, started: t0 - 4100, ended: t0 - 2950, ok: true },
      { role: 'revisor', model: 'gpt-5.5', effort: 'high', lab: 'openai', lab_name: 'OpenAI', turns: 11, cost: 0.24, started: t0 - 2700, ended: t0 - 2120, ok: true },
      { role: 'autor', model: NEON.model, effort: 'high', lab: 'google', lab_name: 'Google', turns: 19, cost: 0.33, started: t0 - 2050, ended: t0 - 950, ok: true },
      { role: 'revisor', model: 'gpt-5.5', effort: 'high', lab: 'openai', lab_name: 'OpenAI', turns: 8, cost: 0.18, started: t0 - 900, ended: t0 - 250, ok: true },
    ],
  });

  // an audit of the same lab (`orq ticket new --mismo-laboratorio`: only audit_only and spec_review carry the mark,
  // models.py): its APPROVE is not an approval. As orq leaves it: waiting for the person to review it, to approve or
  // not, and nothing to integrate
  ticket('T-018', 'audit_only', 'Auditar el aviso por correo cuando cambia la hora de una reserva', 'AWAITING_HUMAN', 'TE ESPERA', {
    needs_human: true, author: SONNET, reviewers: [HAIKU], cost: 0.64, updated: t0 - 700, same_lab_audit: true,
    note: 'veredicto APPROVE: 0 hallazgos (auditoría NO independiente: mismo laboratorio)',
    waiting_for: { kind: 'review', label: 'Listo para que lo revises', action: 'approve' },
    files: [{ name: 'T-018-revisor-r0.md', type: 'text', bytes: 300, attachment: false }],
    actions: ['approve', 'requeue', 'reassign', 'cancel'],
    brief: 'Mandar un correo a quien reservó cuando el negocio mueve su hora, con la hora nueva y un enlace para cancelar.', gates: ['lint', 'tests'],
    history: [{ ts: t0 - 2600, state: 'AUTHORING', label: 'AUTOR', by: 'orq', note: '' }, { ts: t0 - 1400, state: 'REVIEW', label: 'REVISION', by: 'orq', note: '' },
      { ts: t0 - 700, state: 'AWAITING_HUMAN', label: 'TE ESPERA', by: 'orq', note: 'veredicto APPROVE: 0 hallazgos (auditoría NO independiente: mismo laboratorio)' }],
    verdicts: [{ reviewer: HAIKU.label, mode: 'blind_audit', round: 0, verdict: 'APPROVE', summary: 'Hace lo pedido. Sin hallazgos.', findings: 0, verified: 0, report: 'T-018-revisor-r0.md',
      independence: 'NO independiente: escribió sonnet (Anthropic) y revisa haiku (Anthropic)' }],
    reviews: [{ round: 0, reviewer: HAIKU.label, mode: 'blind_audit', verdict: 'APPROVE', report: 'T-018-revisor-r0.md', author_report: '',
      independence: 'NO independiente: escribió sonnet (Anthropic) y revisa haiku (Anthropic)', summary: 'Hace lo pedido. Sin hallazgos.',
      criteria: [{ criterion: 'El correo sale al mover la hora', status: 'PASS', evidence: 'notificar.ts lo manda desde moverReserva().' }], findings: [], not_checked: [] }],
    runs: [{ role: 'autor', model: 'sonnet', effort: 'medium', lab: 'anthropic', lab_name: 'Anthropic', turns: 16, cost: 0.51, started: t0 - 2600, ended: t0 - 1450, ok: true },
      { role: 'revisor', model: 'haiku', lab: 'anthropic', lab_name: 'Anthropic', turns: 5, cost: 0.13, started: t0 - 1400, ended: t0 - 720, ok: true }],
  });
  for (const [id, title, ago] of [['T-019', 'Exportar las reservas del día en CSV', 1500], ['T-020', 'Horas de cierre por festivos', 1100]]) {
    ticket(id, 'implement', title, 'AWAITING_HUMAN', 'TE ESPERA', {
      needs_human: true, author: FLASH, reviewers: [GPT], cost: 0.3, updated: t0 - ago, note: 'veredicto APPROVE: 0 hallazgos',
      waiting_for: { kind: 'ready', label: 'Listo para integrar', action: 'integrate' }, actions: ['approve', 'integrate', 'requeue', 'reassign', 'cancel'],
      history: [{ ts: t0 - ago, state: 'AWAITING_HUMAN', label: 'TE ESPERA', by: 'orq', note: 'veredicto APPROVE: 0 hallazgos' }],
      verdicts: [{ reviewer: GPT.label, mode: 'blind_audit', round: 0, verdict: 'APPROVE', summary: 'Sin hallazgos.', findings: 0, verified: 0, independence: 'comprobada: escribió gemini-3.8-flash (Google), revisa gpt-5.5 (OpenAI)' }],
    });
  }

  // two stuck in the usual ways: no agreement after rounds, and a budget spent
  ticket('T-016', 'implement', 'Política de cancelación y devoluciones', 'ESCALATED', 'ESCALADO', {
    needs_human: true, round: 2, author: SONNET, reviewers: [NEON], cost: 3.84, updated: t0 - 600,
    note: 'no converge: 4 → 4 → 5 hallazgos que bloquean en las últimas rondas. revisor pide cambios. Decide si sigue, se acota o se integra como está.',
    waiting_for: { kind: 'no_agreement', label: 'Parado: sin acuerdo tras 2 revisiones', action: 'decide' },
    actions: ['approve', 'integrate', 'reassign', 'requeue', 'cancel'],
    brief: 'Cancelar gratis hasta 24 h antes; después, devolver el 50 %. Lo que diga D-004.', gates: ['lint', 'tests'],
    // method v3: orq gave it to a cheaper rung, and a cheaper shadow reviewer looked at the same rounds
    evaluation: { explored: { from: 'claude:sonnet@high', to: 'claude:sonnet@medium', skipped: false, would: null, rescued: null },
      shadow: { reviewer: 'agy:gemini-4-neon@medium', of: NEON.label, verdicts: [0, 1, 2].map((round) => ({ round, verdict: round < 2 ? 'REQUEST_CHANGES' : 'APPROVE', findings: [3, 2, 0][round], verified: [3, 2, 0][round], attempt: '' })) },
      difficulty: 'M', prior: 'S', exam: false },
    history: [
      { ts: t0 - 6000, state: 'AUTHORING', label: 'AUTOR', by: 'orq', note: '' },
      { ts: t0 - 4800, state: 'REVIEW', label: 'REVISION', by: 'orq', note: '' },
      { ts: t0 - 4300, state: 'REWORK', label: 'CORRECCION', by: 'orq', note: 'veredicto REQUEST_CHANGES: 4 hallazgos' },
      { ts: t0 - 3000, state: 'REVIEW', label: 'REVISION', by: 'orq', note: '' },
      { ts: t0 - 2500, state: 'REWORK', label: 'CORRECCION', by: 'orq', note: 'veredicto REQUEST_CHANGES: 4 hallazgos' },
      { ts: t0 - 1100, state: 'REVIEW', label: 'REVISION', by: 'orq', note: '' },
      { ts: t0 - 600, state: 'ESCALATED', label: 'ESCALADO', by: 'orq', note: 'no converge: 4 → 4 → 5 hallazgos que bloquean en las últimas rondas.' },
    ],
    verdicts: [0, 1, 2].map((round) => ({ reviewer: NEON.label, mode: 'blind_audit', round, verdict: 'REQUEST_CHANGES', findings: [4, 4, 5][round], verified: [4, 4, 5][round] })),
    reviews: [{ round: 2, reviewer: NEON.label, mode: 'blind_audit', verdict: 'REQUEST_CHANGES', report: '', author_report: '', independence: 'comprobada: escribió sonnet (Anthropic), revisa gemini-4-neon (Google)',
      summary: 'La regla del 50 % está, pero cada ronda aparecen casos de borde nuevos: zonas horarias, reservas pagadas a medias y reembolsos parciales.',
      criteria: [], not_checked: [],
      findings: [
        { n: 1, severity: 'major', file: 'src/reservas/cancelar.ts', line: 33, problem: 'El plazo de 24 h se mide en la hora del servidor, no en la del negocio.', quote: 'Date.now() - reserva.inicio', citation: 'ok' },
        { n: 2, severity: 'major', file: 'src/pagos/devolver.ts', line: 12, problem: 'Una reserva pagada a medias devuelve el 50 % del total, no de lo pagado.', quote: 'total * 0.5', citation: 'ok' },
        { n: 3, severity: 'minor', file: 'src/reservas/cancelar.ts', line: 5, problem: 'El mensaje de error dice «reembolso» y el resto de la app dice «devolución».', quote: "'Reembolso no disponible'", citation: 'ok',
          resolved: { by: 'maestro', why: 'Los textos de toda la app se unifican en T-019, ya en cola.' } },
        { n: 4, severity: 'minor', file: 'src/reservas/cancelar.ts', line: 48, problem: 'Falta una prueba del caso exacto de las 24 h.', quote: 'it(\'cancela gratis\'', citation: 'ok' },
        { n: 5, severity: 'blocker', file: 'src/pagos/devolver.ts', line: 30, problem: 'Si la pasarela rechaza la devolución, la reserva queda cancelada sin devolver nada.', quote: 'await cancelar(reserva)', citation: 'ok' },
      ] }],
    runs: [
      { role: 'autor', model: 'sonnet', effort: 'medium', lab: 'anthropic', lab_name: 'Anthropic', turns: 21, cost: 0.92, started: t0 - 6000, ended: t0 - 4850, ok: true },
      { role: 'revisor', model: NEON.model, effort: 'high', lab: 'google', lab_name: 'Google', turns: 9, cost: 0, started: t0 - 4800, ended: t0 - 4320, ok: true },
      { role: 'autor', model: 'sonnet', effort: 'medium', lab: 'anthropic', lab_name: 'Anthropic', turns: 17, cost: 1.31, started: t0 - 4300, ended: t0 - 3050, ok: true },
      { role: 'revisor', model: NEON.model, effort: 'high', lab: 'google', lab_name: 'Google', turns: 8, cost: 0, started: t0 - 3000, ended: t0 - 2520, ok: true },
      { role: 'autor', model: 'sonnet', effort: 'medium', lab: 'anthropic', lab_name: 'Anthropic', turns: 19, cost: 1.61, started: t0 - 2500, ended: t0 - 1150, ok: true },
      { role: 'revisor', model: NEON.model, effort: 'high', lab: 'google', lab_name: 'Google', turns: 10, cost: 0, started: t0 - 1100, ended: t0 - 620, ok: true },
    ],
  });

  ticket('T-017', 'implement', 'Panel de reservas para el negocio', 'ESCALATED', 'ESCALADO', {
    needs_human: true, round: 1, author: req('claude:opus@high', 'anthropic'), reviewers: [NEON], cost: 15.42, updated: t0 - 1500,
    note: 'presupuesto agotado (15.42 $ de 15 $). Para que siga, súbelo y devuélvelo a la cola; o cancélalo',
    waiting_for: { kind: 'budget', label: 'Parado: presupuesto agotado', action: 'budget' },
    actions: ['approve', 'integrate', 'budget', 'reassign', 'requeue', 'cancel'],
    brief: 'Un panel para el negocio: las reservas del día, cancelar una y bloquear horas.', gates: ['lint', 'tests', 'e2e'],
    history: [
      { ts: t0 - 9800, state: 'AUTHORING', label: 'AUTOR', by: 'orq', note: '' },
      { ts: t0 - 6100, state: 'REVIEW', label: 'REVISION', by: 'orq', note: '' },
      { ts: t0 - 5600, state: 'REWORK', label: 'CORRECCION', by: 'orq', note: 'veredicto REQUEST_CHANGES: 2 hallazgos' },
      { ts: t0 - 3200, state: 'REWORK', label: 'CORRECCION', by: 'maestro', note: 'el Maestro subió el presupuesto a 15 $: le queda un hallazgo y la segunda ronda va bien' },
      { ts: t0 - 1500, state: 'ESCALATED', label: 'ESCALADO', by: 'orq', note: 'presupuesto agotado (15.42 $ de 15 $)' },
    ],
    // what it may spend and where that comes from (src/orq/core/presupuesto.py view)
    budget: { usd: 15, default_usd: 12, manual: true, band: 'L', factor: 3, source: '15 $, puesto a mano (sin eso serían 12 $: 4 $ × 3 por L)', why: '4 $ × 3 por L', maestro_max_usd: 36, spent_usd: 15.42 },
    runs: [
      { role: 'autor', model: 'opus', effort: 'high', lab: 'anthropic', lab_name: 'Anthropic', turns: 64, cost: 9.87, started: t0 - 9800, ended: t0 - 6150, ok: true },
      { role: 'revisor', model: NEON.model, effort: 'high', lab: 'google', lab_name: 'Google', turns: 12, cost: 0, started: t0 - 6100, ended: t0 - 5620, ok: true },
      { role: 'autor', model: 'opus', effort: 'high', lab: 'anthropic', lab_name: 'Anthropic', turns: 41, cost: 5.55, started: t0 - 5600, ended: t0 - 1520, ok: true },
    ],
  });

  ticket('T-013', 'implement', 'Cobro de la reserva con la pasarela en modo de pruebas', 'AUTHORING', 'AUTOR', {
    active: true, author: SONNET, reviewers: [GPT], cost: 0.41, updated: t0 - 20, gates: ['lint', 'tests', 'e2e'], locks: ['db'], actions: ['cancel'],
    brief: 'Cobrar la reserva con la pasarela de pagos en modo de pruebas: el pago, la devolución si se cancela a tiempo y el webhook que confirma el cobro.',
    criteria: ['Una reserva solo se confirma cuando llega el webhook del cobro', 'El webhook comprueba la firma', 'Cancelar a tiempo devuelve el dinero'],
    history: [{ ts: t0 - 700, state: 'QUEUED', label: 'EN COLA', by: 'maestro', note: '' }, { ts: t0 - 640, state: 'AUTHORING', label: 'AUTOR', by: 'orq', note: 'toma db' }],
    runs: [{ role: 'autor', model: 'sonnet', effort: 'medium', lab: 'anthropic', lab_name: 'Anthropic', turns: 14, cost: 0.41, started: t0 - 640, ended: null, ok: null }],
  });

  ticket('T-014', 'implement', 'Recordatorios por correo 24 h antes', 'REVIEW', 'REVISION', {
    active: true, author: FLASH, reviewers: [QWEN], cost: 0.22, updated: t0 - 95, gates: ['lint', 'tests'], actions: ['cancel'],
    brief: 'Un correo 24 h antes de cada reserva, con un enlace para cancelar. Se programa en una cola de trabajos, no dentro de la petición.',
    criteria: ['Se manda 24 h antes en la zona horaria de la reserva', 'Una reserva cancelada no manda recordatorio', 'Programarlo no alarga la petición más de 20 ms'],
    history: [{ ts: t0 - 1500, state: 'AUTHORING', label: 'AUTOR', by: 'orq', note: '' }, { ts: t0 - 420, state: 'GATE', label: 'COMPUERTAS', by: 'orq', note: 'lint, tests' },
      { ts: t0 - 300, state: 'REVIEW', label: 'REVISION', by: 'orq', note: 'copia de 51be0a7 lista (209 archivos)' }],
    runs: [{ role: 'autor', model: FLASH.model, lab: 'google', lab_name: 'Google', turns: 22, cost: 0.22, started: t0 - 1500, ended: t0 - 430, ok: true },
      { role: 'revisor', model: QWEN.model, lab: 'alibaba', lab_name: 'Alibaba (Qwen)', turns: 4, cost: 0, started: t0 - 300, ended: null, ok: null }],
  });

  ticket('T-015', 'asset', 'Ilustraciones para el calendario vacío', 'WAITING_LOCK', 'ESPERA CERROJO', {
    author: SDXL, reviewers: [HAIKU], note: 'espera la tarjeta gráfica: la usa qwen en local (T-014)', updated: t0 - 500, actions: ['cancel'],
    ...held('card', 'Espera la tarjeta gráfica: la usa qwen en local (T-014)', t0 - 500),
    brief: 'Tres ilustraciones planas, con los colores de la marca, para la pantalla «No quedan horas libres esta semana».', locks: ['gpu'],
    history: [{ ts: t0 - 520, state: 'QUEUED', label: 'EN COLA', by: 'maestro', note: '' }, { ts: t0 - 500, state: 'WAITING_LOCK', label: 'ESPERA CERROJO', by: 'orq', note: 'espera la tarjeta gráfica: la usa qwen en local (T-014)' }],
  });

  // at work and not going on: its author delivered, its reviewer has no seat
  ticket('T-021', 'implement', 'Avisar al negocio de cada reserva nueva', 'REVIEW', 'REVISION', {
    active: true, author: SONNET, reviewers: [GPT], cost: 0.27, updated: t0 - 800, gates: ['lint', 'tests'], actions: ['cancel'],
    brief: 'Un aviso al negocio cuando entra una reserva, con la hora y el nombre.',
    ...held('seat', 'Espera plaza para lanzar revisor: ya hay 2 agentes de OpenAI en marcha (tope 2)', t0 - 780),
    history: [{ ts: t0 - 1400, state: 'AUTHORING', label: 'AUTOR', by: 'orq', note: '' }, { ts: t0 - 800, state: 'REVIEW', label: 'REVISION', by: 'orq', note: '' }],
  });
  ticket('T-022', 'implement', 'Recibo del pago por correo', 'QUEUED', 'EN COLA', {
    author: FLASH, reviewers: [SONNET], updated: t0 - 300, actions: ['reassign', 'cancel'],
    brief: 'Mandar el recibo cuando el cobro se confirma.',
    ...held('after', 'Espera a T-013', t0 - 300),
    history: [{ ts: t0 - 300, state: 'QUEUED', label: 'EN COLA', by: 'maestro', note: '' }],
  });

  const summary = (t) => {
    const { brief, criteria, gates, locks, history, verdicts, reviews, summary: _s, runs, actions, files, evidence, evidence_skipped: _e, evaluation: _v, ...rest } = t;
    return { ...rest, files: files.length };
  };
  const byId = (id) => D.tickets.find((t) => t.id === id);

  function move(t, state, label, note = '', by = 'orq') {
    t.waiting_for = null;        // the PC says it again on every summary: a demo ticket that moves stops waiting
    t.wait = null;
    t.state = state;
    t.label = label;
    t.note = note;
    t.updated = now();
    t.active = ['PREPARING', 'AUTHORING', 'GATE', 'REVIEW', 'REWORK', 'MERGING'].includes(state);
    t.needs_human = ['AWAITING_HUMAN', 'ESCALATED', 'INTERRUPTED', 'FAILED'].includes(state);
    t.closed = ['DONE', 'CANCELLED'].includes(state);
    t.actions = state === 'AWAITING_HUMAN' ? (t.kind === 'implement' ? ['approve', 'integrate', 'requeue', 'cancel'] : ['approve', 'requeue', 'cancel'])
      : state === 'FAILED' || state === 'INTERRUPTED' ? ['requeue', 'cancel']
      : ['QUEUED', 'PAUSED_QUOTA', 'WAITING_LOCK', 'ESCALATED'].includes(state) && t.kind !== 'asset' ? ['reassign', 'cancel']
      : t.closed ? [] : ['cancel'];
    t.history.push({ ts: now(), state, label, by, note });
    dirty.add('tickets');
    orqNote(`${t.id}: ${label}` + (note ? `. ${note}` : ''));
  }

  // -- fleet -----------------------------------------------------------------

  function agent(id, number, role, r, engine, ticketId, extra) {
    const a = {
      id, number, role, engine, model: r.model, effort: r.effort, lab: r.lab, lab_name: r.lab_name, ticket: ticketId, parent: null,
      state: 'PENSANDO', activity: '', live: true, conversation: false, started: t0 - 60, ended: null, turns: 1, cost: 0,
      tokens_in: 0, tokens_out: 0, context: 0, tools: 0, error: '', ...extra,
    };
    D.fleet.push(a);
    return a;
  }

  const M = agent('maestro-c003', 'M', 'maestro', maestroReq, 'claude', null, { conversation: true, started: t0 - 4, state: 'PENSANDO', activity: 'escribe', turns: 9, cost: 1.84, tokens_in: 412000, tokens_out: 9300, context: 0.43, tools: 31 });
  agent('T-012-autor-101502-1', '1', 'autor', NEON, 'agy', 'T-012', { state: 'ENTREGO', live: false, activity: 'informe y parche entregados', started: t0 - 2050, ended: t0 - 950, turns: 19, cost: 0.33, tokens_in: 310000, tokens_out: 14200, context: 0.31, tools: 47 });
  agent('T-012-revisor-103420-2', '2', 'revisor', GPT, 'codex', 'T-012', { state: 'ENTREGO', live: false, activity: 'veredicto APPROVE', started: t0 - 900, ended: t0 - 250, turns: 8, cost: 0.18, tokens_in: 96000, tokens_out: 3100, context: 0.22, tools: 15 });
  const A1 = agent('T-013-autor-104812-3', '3', 'autor', SONNET, 'claude', 'T-013', { state: 'HERRAMIENTA', activity: 'Edit src/pagos/webhook.ts', started: t0 - 640, turns: 14, cost: 0.41, tokens_in: 188000, tokens_out: 7400, context: 0.37, tools: 26 });
  const A1a = agent('T-013-autor-104812-3/a81f02', '3a', 'Explore', HAIKU, 'claude', 'T-013', { parent: A1.id, state: 'HERRAMIENTA', activity: 'Grep "verificarFirma" src', started: t0 - 38 });
  agent('T-014-autor-102207-4', '4', 'autor', FLASH, 'agy', 'T-014', { state: 'ENTREGO', live: false, activity: 'recordatorios entregados', started: t0 - 1500, ended: t0 - 430, turns: 22, cost: 0.22, tokens_in: 142000, tokens_out: 8800, context: 0.19, tools: 33 });
  const A3 = agent('T-014-revisor-105330-5', '5', 'revisor', QWEN, 'ollama', 'T-014', { state: 'PENSANDO', activity: 'lee el parche', started: t0 - 300, turns: 4, cost: 0, tokens_in: 41000, tokens_out: 1900, context: 0.58, tools: 7 });

  // -- messages --------------------------------------------------------------

  /** What a computer with an older orq would send of the same: without the fields it did not know. */
  const aged = (m) => {
    if (variant !== 'antiguo') return m;
    const out = { ...m };
    delete out.pleno;
    delete out.todo;
    delete out.batch;
    if (Array.isArray(out.tickets)) out.tickets = out.tickets.map(({ same_lab_audit: _a, batch: _b, wait: _w, ...rest }) => rest);
    if (Array.isArray(out.decisions)) out.decisions = out.decisions.map(({ expires: _x, ...rest }) => rest);
    return out;
  };

  const send = (m) => {
    if (!stopped) apply(clone(aged({ ...m, sid: SID })));
  };

  function snapshot(cached = false) {
    return { t: 'snapshot', v: 1, at: now(), cached, project: { name: 'reservas', title: D.title || '' }, maestro: D.maestro, conversation: D.conversation,
      tickets: D.tickets.map(summary), fleet: D.fleet, decisions: D.decisions, quota: D.quota, auto: D.auto, spend: D.spend, notice: D.notice,
      artifacts: { count: index().length, last: 'A-005' }, pleno: D.pleno, todo: D.todo, batch: batchView() };
  }

  /** The index as the PC gives it (core/artefactos.py `index`): what tickets delivered and what the Maestro published. */
  function index() {
    const rows = maestroRows(t0);
    for (const t of D.tickets) {
      (t.files || []).forEach((f, k) => {
        const base = f.name.split('/').pop();
        const report = /^T-\d+-(.+?)-r(\d+)\.md$/.exec(base);
        const role = report ? ({ autor: 'Informe del autor', revisor: 'Veredicto del revisor' }[report[1]] || 'Informe (' + report[1] + ')') + ' · ronda ' + report[2] : base;
        rows.push({ name: f.name, file: base, title: role, type: f.type, bytes: f.bytes, at: Math.round(((t.updated || t0) - 60 * k) * 10) / 10,
          version: 0, attachment: !!f.attachment, origin: { kind: 'ticket', id: t.id, title: t.title } });
      });
    }
    return rows.sort((a, b) => b.at - a.at);
  }

  function flush() {
    if (!dirty.size || S.sid !== SID) return;
    const m = { t: 'state', at: now() };
    if (dirty.has('tickets')) dirty.add('batch');       // how many could go in changes with them
    for (const key of dirty) m[key] = key === 'tickets' ? D.tickets.map(summary) : key === 'batch' ? batchView() : D[key];
    dirty.clear();
    send(m);
  }

  function ev(agentId, kind, summaryText = '', data = {}, parent = null) {
    const e = { ts: Math.round(now() * 1000) / 1000, agent_id: agentId, kind, summary: summaryText, parent, data };
    if (agentId === 'maestro' || agentId === 'orq') {
      if (kind !== 'text_delta' && kind !== 'thinking') D.conversation.events.push(clone(e));
    } else {
      if (!D.agentEvents.has(agentId)) D.agentEvents.set(agentId, []);
      const log = D.agentEvents.get(agentId);
      if (kind !== 'text_delta') log.push(clone(e));
      if (log.length > 60) log.shift();
    }
    if (S.sid === SID) send({ t: 'ev', ev: e });
  }

  function orqNote(text) {
    D.notice = `${new Date().toTimeString().slice(0, 5)}  ${text}`;
    dirty.add('notice');
    ev('orq', 'status', text, { orq: true });
  }

  demoLog.ev = ev;

  // -- the conversation so far ------------------------------------------------
  // With one of everything the chat leaves to «Actividad»: what the Maestro ran, orq's notices to it, a message from
  // another session and the Maestro's log (lines that start with «[registro]»).

  function past(ago, agentId, kind, summaryText, data = {}, parent = null) {
    D.conversation.events.push({ ts: t0 - ago, agent_id: agentId, kind, summary: summaryText, parent, data });
  }

  past(5400, 'maestro', 'user', '', { text: 'Antes de empezar: ¿qué tiene ya el proyecto?' });
  past(5380, 'maestro', 'text', '', { text: 'Hay poco y está ordenado:\n\n- La página de inicio y el registro con correo, ya publicados.\n- La base de datos, con las tablas de usuarios y de salas.\n- Pruebas unitarias y un recorrido en el navegador que pasan.\n\nFalta todo lo de reservar: el calendario, el cobro y los avisos.' });
  past(5378, 'maestro', 'result', 'turno terminado', { ok: true });
  past(4300, 'maestro', 'user', '', { text: 'Quiero la primera versión de las reservas esta semana: calendario con horas libres, cobro con la pasarela en modo de pruebas y recordatorios por correo. ¿Cómo lo repartes?' });
  past(4280, 'maestro', 'text', '', { text: 'Lo parto en **tres tickets** que no se pisan, cada uno con un autor y un revisor de laboratorios distintos:\n\n| Ticket | Escribe | Revisa |\n| --- | --- | --- |\n| Calendario sin reservas dobles | neon (Google) | gpt-5.5 (OpenAI) |\n| Cobro con la pasarela | sonnet (Anthropic) | gpt-5.5 (OpenAI) |\n| Recordatorios por correo | flash (Google) | qwen local (Alibaba) |\n\nEl calendario y el cobro tocan la base de datos y sus migraciones, así que van **uno detrás de otro** con el cerrojo `db`. Los recordatorios pueden ir en paralelo.' });
  past(4260, 'maestro', 'tool_start', 'Bash orq ticket new --kind implement --title "Calendario de horas libres sin reservas dobles"', { id: 'tu_01', name: 'Bash', input: { command: 'orq ticket new --kind implement --title "Calendario de horas libres sin reservas dobles" --author agy:gemini-4-neon@high --review codex:gpt-5.5@high --lock db --gate lint --gate tests --gate e2e' } });
  past(4258, 'maestro', 'tool_end', '', { id: 'tu_01', name: 'Bash', is_error: false, output: 'T-012 creado' });
  past(4256, 'orq', 'status', 'T-012: AUTOR. toma db', { orq: true });
  past(1520, 'maestro', 'tool_start', 'Bash orq ticket new --kind implement --title "Recordatorios por correo 24 h antes"', { id: 'tu_02', name: 'Bash', input: { command: 'orq ticket new --kind implement --title "Recordatorios por correo 24 h antes" --author agy:gemini-3.8-flash --review ollama:qwen3-coder:30b' } });
  past(1518, 'maestro', 'tool_end', '', { id: 'tu_02', name: 'Bash', is_error: false, output: 'T-014 creado' });
  past(1500, 'orq', 'status', 'T-014: AUTOR', { orq: true });
  past(1490, 'maestro', 'text', '', { text: 'Ya están en marcha el calendario y los recordatorios. El cobro entra en cuanto el calendario suelte la base de datos.\n\nTe dejo el **Plan de implementación v01** en Artefactos: falta que confirmes si seguimos con él. Las preguntas están en **Te esperan**; mientras no contestes sigo con la opción recomendada.' });
  past(1486, 'maestro', 'tool_start', 'Bash orq artefacto add docs/plan-implementacion.md docs/esquema-arquitectura.png --titulo "Plan de implementación"', { id: 'tu_07', name: 'Bash', input: { command: 'orq artefacto add docs/plan-implementacion.md docs/esquema-arquitectura.png --titulo "Plan de implementación" --nota "Falta que confirmes si seguimos con este plan"' } });
  past(1485, 'maestro', 'tool_end', '', { id: 'tu_07', name: 'Bash', is_error: false, output: 'A-001 publicado como «Plan de implementación v01»' });
  past(1485, 'orq', 'status', 'Artefacto publicado: «Plan de implementación v01» (A-001)', { orq: true, artifact: PLAN_REF });
  past(1489, 'maestro', 'result', 'turno terminado', { ok: true });
  past(700, 'maestro', 'user', '', { text: '[aviso de orq] T-012 pasó las compuertas y está en revisión. db queda libre.', internal: 'aviso' });
  past(690, 'maestro', 'tool_start', 'Bash orq ticket new --kind implement --title "Cobro de la reserva con la pasarela en modo de pruebas"', { id: 'tu_03', name: 'Bash', input: { command: 'orq ticket new --kind implement --title "Cobro de la reserva con la pasarela en modo de pruebas" --author claude:sonnet@medium --review codex:gpt-5.5@high --lock db' } });
  past(688, 'maestro', 'tool_end', '', { id: 'tu_03', name: 'Bash', is_error: false, output: 'T-013 creado' });
  past(686, 'maestro', 'tool_start', 'Bash orq ticket new --kind asset --title "Ilustraciones para el calendario vacío"', { id: 'tu_04', name: 'Bash', input: { command: 'orq ticket new --kind asset --asset-type concept --name ilustracion-calendario-vacio --variants 3' } });
  past(684, 'maestro', 'tool_end', '', { id: 'tu_04', name: 'Bash', is_error: false, output: 'T-015 creado' });
  past(682, 'maestro', 'tool_start', 'Read docs/producto.md', { id: 'tu_05', name: 'Read', input: { file_path: 'docs/producto.md' } });
  past(681, 'maestro', 'tool_end', '', { id: 'tu_05', name: 'Read', is_error: false, output: '148 líneas' });
  past(680, 'maestro', 'tool_start', 'Bash orq status', { id: 'tu_06', name: 'Bash', input: { command: 'orq status' } });
  past(679, 'maestro', 'tool_end', '', { id: 'tu_06', name: 'Bash', is_error: false, output: '3 agentes en marcha, 5 tickets abiertos' });
  past(640, 'orq', 'status', 'T-013: AUTOR. toma db', { orq: true });
  past(630, 'maestro', 'result', 'turno terminado', { ok: true });
  past(430, 'maestro', 'user', '', { text: '[aviso de orq] T-013 lleva 4 min con el autor y T-014 está en revisión.', internal: 'aviso' });
  past(428, 'maestro', 'tool_start', 'Bash orq ticket show T-014', { id: 'tu_08', name: 'Bash', input: { command: 'orq ticket show T-014' } });
  past(427, 'maestro', 'tool_end', '', { id: 'tu_08', name: 'Bash', is_error: false, output: 'T-014 · REVISION · ronda 0' });
  past(425, 'maestro', 'text', '', { text: '[registro] Miré T-014: sigue su revisión, sin nada que decidir.' });
  past(424, 'maestro', 'result', 'turno terminado', { ok: true });
  past(330, 'maestro', 'user', '', { text: '[mensaje de Inicio] El ordenador se reinicia mañana a las 8 por una actualización.', internal: 'aviso' });
  past(326, 'maestro', 'text', '', { text: '[registro] Anoté el aviso de Inicio en la memoria del proyecto.\nAviso: **el ordenador se reinicia mañana a las 8**. Lo que esté trabajando sigue solo al volver; no tienes que hacer nada.' });
  past(325, 'maestro', 'result', 'turno terminado', { ok: true });
  past(240, 'orq', 'status', 'T-012: TE ESPERA. veredicto APPROVE: 1 hallazgos, 1 con cita verificada', { orq: true });
  past(8, 'maestro', 'user', '', { text: '¿Cómo va todo? ¿Me toca decidir algo?' });

  D.agentEvents.set(A1.id, [
    { ts: t0 - 640, agent_id: A1.id, kind: 'init', summary: 'sesión iniciada', parent: null, data: { model: 'claude-sonnet-5-5' } },
    { ts: t0 - 600, agent_id: A1.id, kind: 'tool_start', summary: 'Read src/pagos/pasarela.ts', parent: null, data: { id: 'a1', name: 'Read' } },
    { ts: t0 - 520, agent_id: A1.id, kind: 'text', summary: '', parent: null, data: { text: 'La pasarela ya tiene cliente en modo de pruebas. Confirmo la reserva en el webhook, no al volver del pago: quien paga puede cerrar la pestaña antes.' } },
    { ts: t0 - 410, agent_id: A1.id, kind: 'tool_start', summary: 'Write src/pagos/webhook.ts', parent: null, data: { id: 'a2', name: 'Write' } },
    { ts: t0 - 300, agent_id: A1.id, kind: 'tool_start', summary: 'Bash npm test -- pagos', parent: null, data: { id: 'a3', name: 'Bash' } },
    { ts: t0 - 240, agent_id: A1.id, kind: 'tool_end', summary: '', parent: null, data: { id: 'a3', name: 'Bash', is_error: true, output: '1 de 9 pruebas falló: webhook › rechaza una firma falsa' } },
    { ts: t0 - 60, agent_id: A1.id, kind: 'subagent_start', summary: 'subagente Explore', parent: null, data: { id: 'a81f02', role: 'Explore', description: 'buscar cómo se comprueban las firmas en el resto del código' } },
    { ts: t0 - 38, agent_id: A1.id, kind: 'tool_start', summary: 'Grep "verificarFirma" src', parent: 'a81f02', data: { id: 'a4', name: 'Grep' } },
  ]);

  // -- the Maestro's turns -----------------------------------------------------

  function setMaestro(state, activity, busy) {
    Object.assign(D.maestro, { state, activity, busy });
    Object.assign(M, { state, activity, live: busy });
    dirty.add('maestro');
    dirty.add('fleet');
  }

  /** The Maestro writes `text` a few words at a time, then closes the turn. */
  function maestroSays(text, done) {
    if (streaming) clearTimeout(streaming.timer);
    setMaestro('PENSANDO', 'escribe', true);
    flush();
    const words = text.split(/(?<=\s)/);
    let at = 0;
    const turn = { timer: 0, text, sent: '' };
    streaming = turn;
    const step = () => {
      if (streaming !== turn) return;
      if (at >= words.length) {
        streaming = null;
        ev('maestro', 'text', '', { text });
        ev('maestro', 'result', 'turno terminado', { ok: true });
        D.maestro.context.tokens += 900 + Math.round(text.length / 3);
        M.tokens_out += Math.round(text.length / 4);
        M.turns += 1;
        M.cost = Math.round((M.cost + 0.06) * 100) / 100;
        setMaestro('LISTO', 'espera tu mensaje', false);
        flush();
        if (done) done();
        return;
      }
      const piece = words.slice(at, at + 3).join('');
      at += 3;
      turn.sent += piece;
      ev('maestro', 'text_delta', '', { text: piece });
      turn.timer = later(70 + Math.random() * 70, step);
    };
    turn.timer = later(350, step);
  }

  // -- the agents at work -------------------------------------------------------

  const SCRIPT = {
    [A1.id]: ['Edit src/pagos/webhook.ts', 'Bash npm test -- pagos', 'Read src/pagos/pasarela.ts',
      'Edit src/reservas/confirmar.ts', 'Write tests/pagos/webhook.test.ts', 'Grep "PAGOS_" src', 'Bash npx playwright test e2e/pago.spec.ts'],
    [A3.id]: ['read_file .orq/DIFF.patch', 'read_file src/recordatorios/programar.ts', 'grep "zonaHoraria" src/recordatorios', 'read_file src/cola/trabajos.ts', 'read_file tests/recordatorios.test.ts'],
  };
  const THOUGHT = {
    [A1.id]: ['La firma no se comprobaba porque el cuerpo llegaba ya convertido a JSON. ', 'Leo el cuerpo en bruto solo en la ruta del webhook. ', 'Falta devolver el dinero si se cancela a tiempo. '],
    [A3.id]: ['El recordatorio se programa con la zona horaria de la reserva. ', 'Al cancelar se borra el trabajo de la cola: bien. ', 'Programarlo tarda 3 ms: no alarga la petición. '],
  };
  const step = new Map();

  function work(a, base) {
    if (!a.live || stopped) return;
    const k = (step.get(a.id) || 0);
    step.set(a.id, k + 1);
    const list = SCRIPT[a.id];
    const tool = list[k % list.length];
    const id = `${a.number}-${k}`;
    ev(a.id, 'tool_start', tool, { id, name: tool.split(' ')[0], input: { target: tool.split(' ').slice(1).join(' ') } });
    Object.assign(a, { state: 'HERRAMIENTA', activity: tool, tools: a.tools + 1, tokens_in: a.tokens_in + 2600 + Math.round(Math.random() * 3000), context: Math.min(0.92, a.context + 0.006) });
    dirty.add('fleet');
    later(700 + Math.random() * 900, () => {
      if (!a.live) return;
      ev(a.id, 'tool_end', '', { id, name: tool.split(' ')[0], is_error: false, output: 'ok' });
      Object.assign(a, { state: 'PENSANDO', activity: 'revisa el resultado', tokens_out: a.tokens_out + 120 + Math.round(Math.random() * 200) });
      dirty.add('fleet');
      if (k % 2 === 1) {
        const text = THOUGHT[a.id][(k >> 1) % THOUGHT[a.id].length];
        later(300, () => a.live && ev(a.id, 'text_delta', '', { text }));
        later(900, () => {
          if (!a.live) return;
          ev(a.id, 'text', '', { text: text.trim() });
          a.activity = 'dice: ' + text.trim();
          dirty.add('fleet');
        });
      }
      later(base + Math.random() * 1600, () => work(a, base));
    });
  }

  function childWork() {
    if (!A1a.live || stopped) return;
    const tools = ['Grep "verificarFirma" src', 'Read src/auth/enlace.ts', 'Read src/lib/firmas.ts'];
    const k = step.get(A1a.id) || 0;
    step.set(A1a.id, k + 1);
    if (k >= tools.length) {
      Object.assign(A1a, { state: 'ENTREGO', live: false, ended: now(), activity: '' });
      ev(A1.id, 'subagent_end', 'subagente terminado', { id: 'a81f02', status: 'completed' });
      dirty.add('fleet');
      return;
    }
    A1a.activity = tools[k];
    ev(A1.id, 'tool_start', tools[k], { id: 'c' + k, name: tools[k].split(' ')[0] }, 'a81f02');
    dirty.add('fleet');
    later(2600, childWork);
  }

  function reviewLands() {
    const t = byId('T-014');
    if (!t || t.state !== 'REVIEW' || !A3.live) return;
    Object.assign(A3, { state: 'ENTREGO', live: false, ended: now(), activity: 'veredicto APPROVE' });
    ev(A3.id, 'result', 'veredicto entregado', { ok: true, text: 'APPROVE' });
    t.verdicts.push({ reviewer: QWEN.label, mode: 'blind_audit', round: 0, commit: '51be0a7', verdict: 'APPROVE', summary: 'Se programan 24 h antes en la zona horaria de la reserva y una cancelada no manda nada. Sin hallazgos que bloqueen.', findings: 0, verified: 0, report: 'T-014-revisor-r0.md', independence: 'comprobada: escribió gemini-3.8-flash (Google), revisa qwen3-coder (Alibaba)' });
    t.files.push({ name: 'T-014-revisor-r0.md', type: 'text', bytes: TEXTS['T-014-revisor-r0.md'].length, attachment: false });
    t.runs[1].ended = now();
    t.runs[1].ok = true;
    dirty.add('fleet');
    move(t, 'AWAITING_HUMAN', 'TE ESPERA', 'veredicto APPROVE: 0 hallazgos');
    flush();
    send({ t: 'notice', id: 'N-' + Date.now(), event: 'awaiting', title: 'Listo para integrar: Recordatorios por correo 24 h antes', text: 'Aprobado por qwen3-coder. · T-014', ticket: 'T-014', group: 'T-014', level: 'normal' });
    later(1500, () => {
      ev('maestro', 'user', '', { text: '[aviso de orq] T-014 te espera: veredicto APPROVE de ollama:qwen3-coder:30b.', internal: 'aviso' });
      maestroSays('Los recordatorios pasaron la revisión de **qwen** sin hallazgos. Cuando quieras los integras desde *Te esperan*; no dependen de nada más.');
    });
  }

  function newTicket() {
    if (byId('T-016')) return;
    setMaestro('HERRAMIENTA', 'Bash orq ticket new --kind research', true);
    ev('maestro', 'tool_start', 'Bash orq ticket new --kind research --title "Comparar Postgres y SQLite para la primera versión"', { id: 'tu_20', name: 'Bash', input: { command: 'orq ticket new --kind research --title "Comparar Postgres y SQLite para la primera versión" --author agy:gemini-3.8-flash' } });
    flush();
    later(900, () => {
      const t = ticket('T-016', 'research', 'Comparar Postgres y SQLite para la primera versión', 'QUEUED', 'EN COLA', {
        author: HAIKU, updated: now(), actions: ['cancel'], brief: 'Medir las dos bases de datos con 10 000 reservas y 200 a la vez, y recomendar una para empezar.',
        history: [{ ts: now(), state: 'QUEUED', label: 'EN COLA', by: 'maestro', note: '' }],
      });
      ev('maestro', 'tool_end', '', { id: 'tu_20', name: 'Bash', is_error: false, output: 'T-016 creado' });
      ev('maestro', 'text', '', { text: '[registro] Encargué T-016: comparar las dos bases de datos antes del cobro.' });
      orqNote('T-016: EN COLA');
      dirty.add('tickets');
      setMaestro('LISTO', 'espera tu mensaje', false);
      ev('maestro', 'result', 'turno terminado', { ok: true });
      flush();
      later(2400, () => {
        const a = agent('T-016-autor-' + Date.now(), '6', 'autor', HAIKU, 'claude', 'T-016', { started: now(), state: 'ARRANCANDO', activity: 'arrancó' });
        SCRIPT[a.id] = ['Read prisma/schema.prisma', 'Bash npm run bench -- reservas', 'Read docs/producto.md', 'Write docs/investigacion/base-de-datos.md'];
        THOUGHT[a.id] = ['Con SQLite las escrituras a la vez se ponen en fila. ', 'Postgres aguanta 200 reservas a la vez sin errores; SQLite, unas 40. '];
        move(t, 'AUTHORING', 'AUTOR');
        dirty.add('fleet');
        flush();
        later(1800, () => work(a, 2600));
      });
    });
  }

  // -- orders ------------------------------------------------------------------

  const CHOICES = [
    { engine: 'claude', model: 'fable', label: 'claude:fable', name: 'Claude Fable 5.2', efforts: ['low', 'medium', 'high', 'xhigh', 'max'], lab: 'anthropic', lab_name: 'Anthropic', confirm: false },
    { engine: 'claude', model: 'opus', label: 'claude:opus', name: 'Claude Opus 5.5', efforts: ['low', 'medium', 'high', 'xhigh', 'max'], lab: 'anthropic', lab_name: 'Anthropic', confirm: false },
    { engine: 'claude', model: 'sonnet', label: 'claude:sonnet', name: 'Claude Sonnet 5.5', efforts: ['low', 'medium', 'high', 'xhigh', 'max'], lab: 'anthropic', lab_name: 'Anthropic', confirm: false },
    { engine: 'agy', model: 'gemini-4-neon', label: 'agy:gemini-4-neon', name: 'Gemini 4 Neon', efforts: ['low', 'medium', 'high'], lab: 'google', lab_name: 'Google', confirm: false },
    { engine: 'agy', model: 'gemini-3.8-flash', label: 'agy:gemini-3.8-flash', name: 'Gemini 3.8 Flash', efforts: [], lab: 'google', lab_name: 'Google', confirm: false },
    { engine: 'agy', model: 'claude-opus-5-5', label: 'agy:claude-opus-5-5', name: 'Claude Opus 5.5 (Thinking)', efforts: [], lab: 'anthropic', lab_name: 'Anthropic', confirm: true },
    { engine: 'ollama', model: 'qwen3-coder:30b', label: 'ollama:qwen3-coder:30b', name: 'local · 30.5B Q4_K_M 18 GB', efforts: [], lab: 'alibaba', lab_name: 'Alibaba (Qwen)', confirm: false },
  ];

  // the projects of the demo's computer, for «Abrir un proyecto» (rc/projects.py)
  const ROOTS = [{ id: '0', name: 'proyectos', path: 'C:\\proyectos' }];
  const PROJECTS = [
    { id: 'a1b2c3d4e5f6', name: 'reservas', sid: SID, used: t0 - 40 },
    { id: 'b2c3d4e5f6a1', name: 'api-pagos', sid: '', used: t0 - 86400 * 2 },
    { id: 'c3d4e5f6a1b2', name: 'landing', sid: '', used: t0 - 86400 * 6 },
    { id: 'd4e5f6a1b2c3', name: 'app-movil', sid: '', used: t0 - 86400 * 12 },
    { id: 'e5f6a1b2c3d4', name: 'scripts-datos', sid: '', used: 0 },
  ];
  const NEW_NAME = /^[A-Za-z0-9][A-Za-z0-9 ._-]{0,59}$/;

  /** A project opens as `orq rc` would: a session that shows up in Sesiones a moment later. */
  function openProject(project) {
    project.sid = '9f2c41aa07b3-' + Math.random().toString(16).slice(2, 10).padEnd(8, '0');
    project.used = now();
    later(1500, () => {
      sessions.push({ sid: project.sid, pc: '9f2c41aa07b3', name: 'PC de escritorio', project: project.name, online: true, since: Math.round(now()), seen: Math.round(now()) });
      S.sessions = clone(sessions);
      emit('sessions');
    });
    return { text: `${project.name} abierto: aparece en Sesiones en unos segundos.`, opened: true };
  }

  const fail = (text, extra) => {
    throw new OrderError(text, 'rejected', { ok: false, error: text, ...extra });
  };

  // -- full power, «Integrar todos», «Te toca»: as the computer does them (rc/bridge.py), with the same checks ----

  const hhmm = (ts) => new Date(ts * 1000).toTimeString().slice(0, 5);
  const day = (ts) => { const d = new Date(ts * 1000); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')} ${hhmm(ts)}`; };

  function plenoSummary() {
    const g = D.plenoTrail[D.plenoTrail.length - 1];
    const lines = [`Poder pleno ${g.id}: encendido por ${g.by}${g.device ? ` desde el teléfono «${g.device}»` : ''} el ${day(g.start)} hasta el ${day(g.until)}. Objetivo: ${g.objective}`];
    if (D.pleno.active && D.pleno.id === g.id) lines.push(`Estado: activo hasta el ${day(g.until)}.`);
    else if (g.end) lines.push(`Estado: ${g.end.kind} por ${g.end.by} el ${day(g.end.ts)}` + (g.end.motivo ? `. Motivo: ${g.end.motivo}` : '') + '.');
    lines.push('', `Lo que hizo el Maestro con él (${g.actions.length}):`);
    lines.push(...(g.actions.length ? g.actions.map(([ts, kind, what]) => `  ${hhmm(ts)} ${kind}: ${what}`) : ['  (nada)']));
    lines.push('', 'Sigue vigente después de apagarse (reglas «Permitir siempre» y claves sensibles del perfil):');
    const lasting = g.actions.filter((a) => a[3]);
    lines.push(...(lasting.length ? lasting.map((a) => '  - ' + a[3]) : ['  (nada)']));
    return lines.join('\n') + '\n';
  }

  const batchCandidates = () => D.tickets.filter((x) => x.kind === 'implement' && x.state === 'AWAITING_HUMAN' && !x.merge_requested);
  const batchView = () => ({ candidates: batchCandidates().length, last: D.lastBatch });

  /** The plan (core/lote.py), in the demo: by arrival, and T-020 clashes with T-019 unless the plan changed. */
  function batchPlan() {
    const found = batchCandidates().sort((a, b) => a.updated - b.updated);
    const commit = (x) => (x.id.replace('T-', '') + 'c0ffee1d2e3f4a5b6c7d8e9f0a1b2c3d4e5f6a7').slice(0, 40);
    const clash = found.some((x) => x.id === 'T-019') && !D.rebased;
    const places = [];
    const left = [];
    for (const x of found) {
      if (x.id === 'T-020' && clash) {
        left.push({ id: x.id, title: x.title, reason: 'no entra limpio después de T-019: chocan en src/reservas/horario.ts. Pide a su autor que lo rehaga sobre lo que haya en main y vuelve a intentarlo.',
          files: ['src/reservas/horario.ts'], clashes_with: ['T-019'] });
        continue;
      }
      const before = places.length ? places[places.length - 1].id : '';
      places.push({ id: x.id, title: x.title, commit: commit(x),
        reason: before ? `después de ${before}: llegó a esperarte más tarde` : 'el primero que llegó a esperarte; no depende de ningún otro' });
    }
    return { target: 'main', problem: '', rehearsed: true, publishes: false, ahead: [], places, left, left_total: left.length };
  }

  /** The batch, in the demo: each one in its turn; the first fails its gate, and the rest are not tried. */
  function runBatch(places) {
    const id = 'L-' + day(now()).replace(/[-:]/g, '').replace(' ', '-') + String(new Date().getSeconds()).padStart(2, '0');   // local time, as lote.py
    places.forEach((p, i) => {
      const x = byId(p.id);
      x.merge_requested = true;
      x.actions = ['cancel'];
      x.batch = { id, pos: i + 1, total: places.length, running: false, wait: i ? `antes va ${places[i - 1].id}` : '' };
      x.merge = { phase: 'queued', steps: [], waiting: '' };
      move(x, 'AWAITING_HUMAN', 'POR INTEGRAR', `integración pedida (lote ${id}, ${i + 1} de ${places.length})`, 'humano');
      x.actions = ['cancel'];
    });
    const first = byId(places[0].id);
    later(1200, () => {
      first.batch = { ...first.batch, running: true, wait: '' };
      first.merge_requested = false;
      first.merge = { phase: 'running', waiting: '', steps: [{ key: 'check', label: 'Comprobar la rama del proyecto', state: 'ok' }, { key: 'squash', label: 'Fusionar en una carpeta aparte', state: 'ok' },
        { key: 'gate:tests', label: 'Compuerta «tests»', state: 'run', start: now() }, { key: 'advance', label: 'Avanzar main', state: 'todo' }] };
      move(first, 'MERGING', 'INTEGRANDO', 'integrando');
      flush();
    });
    later(demoLog.batchMs || 5200, () => {
      const why = 'la compuerta «tests» falló (2 de 131 pruebas: exportar.test.ts)';
      first.merge = null;
      delete first.batch;
      move(first, 'AWAITING_HUMAN', 'TE ESPERA', 'no se integró: ' + why);
      const rest = places.slice(1).map((p) => byId(p.id));
      for (const x of rest) {
        x.merge_requested = false;
        x.merge = null;
        delete x.batch;
        move(x, 'AWAITING_HUMAN', 'TE ESPERA', `no se intentó: ${first.id}, del mismo lote, no se integró: ${why}`);
      }
      D.lastBatch = { batch: id, at: now(), failed: first.id, stopped: true,
        text: `Lote parado: 0 de ${places.length} integrados. no entró ${first.id}: ${why}` + (rest.length ? `; no se intentaron ${rest.map((x) => x.id).join(', ')}.` : '.') };
      dirty.add('batch');
      orqNote(`${id}: ${D.lastBatch.text}`);
      flush();
    });
    return id;
  }

  function handle(body) {
    const t = body.id ? byId(body.id) : null;
    switch (body.op) {
      case 'say': {
        // as the computer does (bridge._op_say): /clear and its kin open a new conversation
        if (/^\s*\/(clear|nuevo|nueva|new|limpiar|reset)\s*$/i.test(String(body.text))) return handle({ op: 'conversation.new' });
        ev('maestro', 'user', '', { text: String(body.text) });
        const said = String(body.text).replace(/\s+/g, ' ').slice(0, 80);
        later(500, () => maestroSays(`Entendido: «${said}».\n\nLo tengo en cuenta. Ahora mismo hay **${D.fleet.filter((a) => a.live && !a.conversation && !a.parent).length} agentes** trabajando y **${D.tickets.filter((x) => x.needs_human).length + D.decisions.length}** cosas esperándote; te aviso en cuanto haya algo nuevo que mirar.`));
        return {};
      }
      case 'maestro.stop':
        if (streaming) {
          clearTimeout(streaming.timer);
          const partial = streaming.sent;
          streaming = null;
          if (partial.trim()) ev('maestro', 'text', '', { text: partial });
          ev('maestro', 'result', 'turno detenido', { ok: false, error: 'detenido' });
        }
        setMaestro('LISTO', 'espera tu mensaje', false);
        return { text: 'Turno detenido.' };
      case 'maestro.choices':
        return { choices: CHOICES };
      case 'maestro.switch': {
        const base = String(body.label).split('@')[0];
        const choice = CHOICES.find((c) => c.label === base);
        if (!choice) fail(`orq no conoce el modelo ${body.label}.`);
        if (choice.confirm && !body.confirm) fail(`${choice.model} por agy se cobra aparte de la suscripción de Google (créditos de Antigravity).`, { needs_confirm: true });
        const r = { label: String(body.label), model: choice.model, effort: String(body.label).split('@')[1] || null, lab: choice.lab, lab_name: choice.lab_name };
        Object.assign(D.maestro, r, { engine: choice.engine, context: { tokens: 9800, window: choice.lab === 'google' ? 1000000 : 200000 } });
        Object.assign(M, { engine: choice.engine, model: r.model, effort: r.effort, lab: r.lab, lab_name: r.lab_name });
        dirty.add('maestro');
        dirty.add('fleet');
        orqNote(`Relevo: el Maestro ahora es ${body.label}; lleva un resumen de la conversación`);
        return { text: `El Maestro ahora es ${body.label}. El relevo costó 9,8k tokens de resumen.` };
      }
      case 'session.close': {
        const here = sessions.find((x) => x.sid === S.sid);
        later(800, () => { here.online = false; here.seen = Math.round(now()); S.sessions = clone(sessions); emit('sessions'); });
        return { text: 'Se cierra en un momento.' };
      }
      case 'conversation.new':
        D.conversations.forEach((c) => { c.current = false; });
        D.conversation = { id: 'C-004', title: 'Conversación nueva', events: [] };
        D.conversations.unshift({ id: 'C-004', title: 'Conversación nueva', maestro: D.maestro.label, messages: 0, updated: now(), current: true });
        later(60, () => send({ t: 'conversation', ...D.conversation }));
        return { text: 'Conversación nueva, con el contexto limpio.' };
      case 'conversation.compact':
        D.maestro.context.tokens = 12400;
        dirty.add('maestro');
        orqNote('Relevo: orq pidió un resumen y el Maestro sigue en una sesión limpia');
        return { text: 'Conversación compactada: de 86k a 12k tokens.' };
      case 'conversation.list':
        return { conversations: D.conversations };
      case 'conversation.open': {
        const c = D.conversations.find((x) => x.id === body.id);
        if (!c) fail('Esa conversación ya no existe.');
        D.conversations.forEach((x) => { x.current = x === c; });
        D.conversation = { id: c.id, title: c.title, events: c.id === 'C-003' ? D.conversation.events : [{ ts: c.updated, agent_id: 'orq', kind: 'status', summary: `Conversación ${c.id} retomada con ${c.maestro}`, parent: null, data: { orq: true } }] };
        later(60, () => send({ t: 'conversation', ...D.conversation }));
        return { text: `Conversación «${c.title}» retomada.` };
      }
      case 'ticket.get':
        if (!t) fail(`No existe el ticket ${body.id}.`);
        return { ticket: { ...summary(t), brief: t.brief, criteria: t.criteria, gates: t.gates, locks: t.locks, history: t.history, verdicts: t.verdicts, reviews: t.reviews || [], summary: t.summary, runs: t.runs, files: t.files, actions: t.actions, evidence: t.evidence || [], evidence_skipped: t.evidence_skipped || [], evaluation: t.evaluation || null, budget: t.budget || null } };
      case 'ticket.resolve': {
        // the person sets a finding aside, with its reason (src/orq/rc/bridge.py _op_ticket_resolve)
        if (!t) fail(`No existe el ticket ${body.id}.`);
        const last = t && (t.reviews || []).length ? t.reviews[t.reviews.length - 1] : null;
        const f = last && last.findings.find((x) => x.n === Number(body.n));
        if (!f) fail('No hay ese hallazgo en la última ronda.');
        f.resolved = { by: 'humano', why: String(body.why || '') };
        t.history.push({ ts: now(), state: t.state, label: t.label, by: 'humano', note: `hallazgo ${f.n} (${f.severity}) resuelto: ${body.why}` });
        t.updated = now();
        dirty.add('tickets');
        return { text: `Hallazgo ${f.n} dado por resuelto.` };
      }
      case 'ticket.budget': {
        if (!t) fail(`No existe el ticket ${body.id}.`);
        t.waiting_for = null;
        t.actions = ['cancel'];
        if (t.budget) Object.assign(t.budget, { usd: Number(body.usd), manual: true, source: `${body.usd} $, puesto a mano (sin eso serían ${t.budget.default_usd} $: ${t.budget.why})` });
        move(t, 'QUEUED', 'EN COLA', `vuelve a la cola con ${body.usd} $ de presupuesto`, 'humano');
        return { text: `${t.id} vuelve a la cola con ${body.usd} $.` };
      }
      case 'ticket.approve':
        if (!t || !t.actions.includes('approve')) fail(`${body.id} no está para aprobar.`);
        move(t, 'DONE', 'HECHO', 'aprobado desde el teléfono', 'humano');
        return {};
      case 'ticket.integrate': {
        if (!t || !t.actions.includes('integrate')) fail(`${body.id} está en ${t ? t.label : '?'}: se integra cuando te espera.`);
        // as orq does it (src/orq/core/integrate.py): its turn first, then each step, kept on the ticket
        t.merge_requested = true;
        const other = D.tickets.find((x) => x !== t && (x.state === 'MERGING' || (x.merge_requested && x.merge)));
        t.merge = { phase: 'queued', steps: [], waiting: other ? `main está ocupado por ${other.id} (integrando)` : 'espera su turno' };
        move(t, 'AWAITING_HUMAN', 'POR INTEGRAR', 'integración pedida desde el teléfono', 'humano');
        t.actions = ['cancel'];
        const plan = [['check', 'Comprobar la rama del proyecto', 1], ['squash', 'Fusionar en una carpeta aparte', 2],
          ['gate:tests', 'Compuerta «tests»', 16], ['advance', 'Avanzar main', 1], ['after:build', 'Cierre «build»', 12],
          ['cleanup', 'Borrar la rama y la carpeta del ticket', 1]];
        // one at a time, as orq does: it waits while another one is going in
        D.mergeQueue = (D.mergeQueue || []).concat(t.id);
        const begin = () => {
          if (D.mergeQueue[0] !== t.id || D.tickets.some((x) => x !== t && x.state === 'MERGING')) {
            later(1500, begin);
            return;
          }
          t.merge_requested = false;
          t.merge = { phase: 'running', waiting: '', steps: plan.map(([key, label]) => ({ key, label, state: 'todo' })) };
          move(t, 'MERGING', 'INTEGRANDO', 'integrando');
          flush();
          let at = 0;
          plan.forEach(([key, , secs], i) => {
            later(at * 1000, () => {
              const steps = t.merge.steps;
              if (i) Object.assign(steps[i - 1], { state: 'ok', end: now() });
              Object.assign(steps[i], { state: 'run', start: now() });
              t.updated = now();
              dirty.add('tickets');
              flush();
            });
            at += secs;
          });
          D.mergeQueue = D.mergeQueue.filter((x) => x !== t.id);
          later(at * 1000, () => {
            t.merge = null;
            t.merged = 'a94e1c07b2';
            move(t, 'DONE', 'HECHO', 'integrado en main como a94e1c0');
            flush();
          });
        };
        later(2500, begin);
        return { text: `${t.id} irá a main en un commit; las compuertas corren antes.` };
      }
      case 'ticket.requeue':
        if (!t || !t.actions.includes('requeue')) fail(`${body.id} no se puede devolver ahora.`);
        move(t, 'QUEUED', 'EN COLA', body.note ? 'nota para el autor: ' + body.note : 'devuelto a la cola', 'humano');
        return {};
      case 'ticket.reassign': {
        if (!t) fail(`No existe el ticket ${body.id}.`);
        const okStates = ['DRAFT', 'QUEUED', 'PAUSED_QUOTA', 'WAITING_LOCK', 'ESCALATED', 'INTERRUPTED', 'FAILED', 'AWAITING_HUMAN'];
        if (!okStates.includes(t.state) || t.kind === 'asset' || t.merge_requested || t.merged) {
          fail(`${t.id} está ${t.label}: no se puede reasignar ahora.`);
        }
        const raw = String(body.agent || '').trim();
        const hasReview = Boolean(Array.isArray(body.review) ? body.review.filter(Boolean).length : String(body.review || '').trim());
        if (!raw && !hasReview) fail('Indica un motor/modelo o un revisor.');
        const before = t.author ? t.author.label : 'nadie';
        let nextAuthor = t.author;
        let authorLab = t.author ? t.author.lab : '';
        if (raw) {
          const base = raw.split('@')[0];
          const choice = CHOICES.find((c) => c.label === base);
          if (!choice) fail(`orq no conoce el modelo ${raw}.`);
          nextAuthor = req(raw, choice.lab);
          authorLab = choice.lab;
        }
        const priorLabs = new Set((t.runs || []).filter((r) => r && r.role === 'autor' && r.lab).map((r) => r.lab));
        const forbidden = new Set([authorLab, ...priorLabs].filter(Boolean));
        let revNote = '';
        if (hasReview) {
          const revRaw = String(Array.isArray(body.review) ? body.review[0] : body.review).trim();
          const revChoice = CHOICES.find((c) => c.label === revRaw.split('@')[0]);
          if (!revChoice) fail(`orq no conoce el modelo ${revRaw}.`);
          if (forbidden.has(revChoice.lab)) fail('El revisor tiene que ser de otro laboratorio.');
          t.reviewers = [req(revRaw, revChoice.lab)];
          revNote = ` (revisor: ${revRaw})`;
        } else if (raw && (t.reviewers || []).some((r) => r && forbidden.has(r.lab))) {
          const cross = CHOICES.find((c) => !forbidden.has(c.lab) && c.engine !== 'ollama');
          if (!cross) fail('El revisor es del mismo laboratorio y no hay otro disponible.');
          const crossLabel = cross.efforts.length ? `${cross.label}@${cross.efforts.includes('high') ? 'high' : cross.efforts[0]}` : cross.label;
          t.reviewers = [req(crossLabel, cross.lab)];
          revNote = ` (revisor: ${crossLabel})`;
        }
        const motivo = String(body.motivo || '').trim();
        let note = '';
        let summaryText = '';
        if (raw) {
          t.author = nextAuthor;
          if (t.evaluation && t.evaluation.explored && t.evaluation.explored.to && !t.evaluation.explored.rescued) {
            t.evaluation = { ...t.evaluation, explored: null };
          }
          note = `reasignado de ${before} a ${raw}` + (motivo ? `: ${motivo}` : '') + revNote;
          summaryText = `${t.id} reasignado de ${before} a ${raw}${revNote}.`;
        } else {
          const afterRev = (t.reviewers || []).map((r) => r.label).join(', ');
          note = `revisor reasignado a ${afterRev}` + (motivo ? `: ${motivo}` : '');
          summaryText = `${t.id}: revisor reasignado a ${afterRev}.`;
        }
        if (D.auto && Array.isArray(D.auto.held)) {
          D.auto.held = D.auto.held.map((h) => ({ ...h, tickets: (h.tickets || []).filter((x) => x !== t.id) })).filter((h) => h.tickets.length || h.maestro);
          dirty.add('auto');
        }
        const nextState = t.state === 'DRAFT' ? 'DRAFT' : 'QUEUED';
        const nextLabel = nextState === 'DRAFT' ? 'BORRADOR' : 'EN COLA';
        move(t, nextState, nextLabel, note, 'humano');
        return { text: summaryText };
      }
      case 'ticket.cancel':
        if (!t || !t.actions.includes('cancel')) fail(`${body.id} no se puede cancelar ahora.`);
        for (const a of D.fleet.filter((x) => x.ticket === t.id && x.live)) Object.assign(a, { live: false, state: 'DETENIDO', ended: now(), activity: 'ticket cancelado' });
        dirty.add('fleet');
        move(t, 'CANCELLED', 'CANCELADO', 'cancelado desde el teléfono', 'humano');
        return {};
      case 'ticket.note':
        if (!t) fail(`No existe el ticket ${body.id}.`);
        t.history.push({ ts: now(), state: t.state, label: t.label, by: 'humano', note: 'nota: ' + body.text });
        t.updated = now();
        dirty.add('tickets');
        return {};
      case 'artifact.list': {
        const rows = index();
        const offset = Number(body.offset) || 0;
        const limit = Math.min(500, Number(body.limit) || 500);
        return { artifacts: rows.slice(offset, offset + limit), total: rows.length, capped: false,
          next: offset + limit < rows.length ? offset + limit : null, mark: { count: rows.length, last: 'A-005' } };
      }
      case 'decision.answer': {
        const d = D.decisions.find((x) => x.id === body.id);
        if (!d) fail('Esa decisión ya estaba contestada.');
        D.decisions = D.decisions.filter((x) => x !== d);
        dirty.add('decisions');
        orqNote(`Decisión ${d.id}: «${body.answer}»`);
        return {};
      }
      case 'agent.get': {
        const a = D.fleet.find((x) => x.id === body.id);
        if (!a) fail('Ese agente ya no está en la flota.');
        const mine = D.agentEvents.get(a.id) || [];
        const written = mine.filter((e) => /^(Edit|Write|write_file)/.test(e.summary)).map((e) => e.summary.split(' ').slice(1).join(' '));
        const read = mine.filter((e) => /^(Read|read_file)/.test(e.summary)).map((e) => e.summary.split(' ').slice(1).join(' '));
        const lastText = [...mine].reverse().find((e) => e.kind === 'text');
        return { agent: { ...a, files_written: [...new Set(written)], files_read: [...new Set(read)], skills: a.engine === 'claude' && !a.conversation ? ['pruebas-e2e'] : [], last_text: lastText ? lastText.data.text : '' }, events: mine.slice(-40) };
      }
      case 'agent.stop': {
        const a = D.fleet.find((x) => x.id === body.id);
        if (!a || !a.live) fail('Ese agente ya no está en marcha.');
        for (const x of D.fleet.filter((y) => y === a || y.parent === a.id)) Object.assign(x, { live: false, state: 'DETENIDO', ended: now(), activity: 'detenido' });
        ev(a.id, 'exit', 'detenido desde el teléfono', { ok: false, reason: 'detenido' });
        dirty.add('fleet');
        const owner = byId(a.ticket);
        if (owner && owner.active) move(owner, 'INTERRUPTED', 'INTERRUMPIDO', `${a.role} detenido desde el teléfono`, 'humano');
        return {};
      }
      case 'auto.resume':
        D.auto = { ...D.auto, resume: !!body.on };
        dirty.add('auto');
        return { text: body.on ? 'Lo que la cuota corte se reanudará solo.' : 'Lo que la cuota corte quedará en pausa hasta que lo devuelvas a la cola.' };
      case 'limits.set': {
        // as the computer does (bridge._op_limits_set): the same checks and the same words
        const lim = D.auto.limits;
        const { agents, stop } = body;
        if (agents === undefined && !stop) fail('Falta decir qué cambia: los agentes por laboratorio o la parte de una cuota.');
        if (agents !== undefined && !(Number.isInteger(agents) && agents >= 1 && agents <= 8)) fail('Los agentes a la vez por laboratorio van de 1 a 8.');
        if (stop !== undefined && (typeof stop !== 'object' || Array.isArray(stop) || !stop)) fail('La parte de la cuota llega en un formato que no entiendo.');
        for (const [id, share] of Object.entries(stop || {})) {
          const engine = { claude: 'Claude Code', agy: 'Antigravity (Gemini, y Claude/GPT por agy)', codex: 'Codex' }[id];
          if (!engine) fail(`No conozco el motor «${String(id).slice(0, 20)}».`);
          if (typeof share !== 'number' || !(share >= 0.5 - 1e-9 && share <= 1 + 1e-9)) fail(`La parte de la cuota de ${engine} va de 50 % a 100 %.`);
        }
        const said = [];
        if (agents !== undefined) {
          const fewer = agents < lim.agents;
          D.auto.limits = { ...D.auto.limits, agents, agents_chosen: true };
          said.push(`Hasta ${agents} agente${agents !== 1 ? 's' : ''} a la vez por laboratorio en esta sesión.` + (fewer ? ' Los que ya trabajan terminan lo suyo.' : ''));
          orqNote(`Agentes por laboratorio: ${agents}, desde el teléfono.`);
        }
        for (const [id, share] of Object.entries(stop || {})) {
          const row = D.auto.limits.engines.find((e) => e.id === id);
          const name = row ? row.name : id;
          if (row) Object.assign(row, { stop: Math.round(share * 100) / 100, chosen: true });
          const whole = share >= 1 - 1e-9;
          const how = whole ? 'sin límite (puede gastarla entera)' : `hasta el ${Math.round(share * 100)} %`;
          said.push(`${name}: ` + (whole ? 'sin límite, puede gastar su cuota entera.' : `hasta el ${Math.round(share * 100)} % de su cuota.`));
          orqNote(`Cuota de ${name}: ${how}, desde el teléfono.`);
        }
        D.auto = { ...D.auto, limits: { ...D.auto.limits, engines: D.auto.limits.engines.map((e) => ({ ...e })) } };
        dirty.add('auto');
        return { text: said.join(' ') };
      }
      case 'pleno.on': {
        const hours = body.hours;
        if (D.pleno.may_on === false) fail('Este proyecto no deja encender el poder pleno desde el teléfono. Para permitirlo, en el ordenador: orq perfil cambiar pleno.phone_on true --por "<motivo>" (solo tú puedes). O enciéndelo allí con orq piloto pleno.');
        if (!Number.isInteger(hours) || hours < 1 || hours > 24) fail('Las horas del poder pleno son un número entero de 1 a 24.');
        // as pendientes.clean: control and format characters are spaces, and spaces collapse
        const goal = typeof body.objective === 'string' ? body.objective.replace(/[\p{Cc}\p{Cf}\u2028\u2029]/gu, ' ').split(/\s+/).filter(Boolean).join(' ') : '';
        if (body.objective != null && typeof body.objective !== 'string') fail('El objetivo llega en un formato que no entiendo.');
        if (goal.length > 1000) fail('El objetivo es demasiado largo: como mucho 1000 caracteres.');
        const on = D.pleno.active;
        if (!on && !goal) fail('Escribe el objetivo: es lo que el Maestro tiene que conseguir con el poder pleno.');
        const start = now();
        if (on && start + hours * 3600 < D.pleno.until - 60) {
          const left = D.pleno.until - start;
          fail(`Eso lo acortaría: le quedan ${Math.floor(left / 3600)} h ${String(Math.floor((left % 3600) / 60)).padStart(2, '0')} min y alargar cuenta desde ahora, así que pide al menos ${Math.min(24, Math.ceil((left - 60) / 3600))} h. Apágalo si quieres que acabe antes.`);
        }
        const g = on ? D.plenoTrail[D.plenoTrail.length - 1] : { id: 'P-' + day(start).replace(/[-:]/g, '').replace(' ', '-') + '-d3m0', by: 'humano', actions: [] };
        Object.assign(g, { start, until: start + hours * 3600, objective: goal || g.objective, device: g.device || 'Teléfono de la demostración' });
        if (!on) D.plenoTrail.push(g);
        D.pleno = { active: true, may_on: true, max_hours: 24, trail: true, id: g.id, by: 'humano', start, until: g.until, objective: g.objective };
        dirty.add('pleno');
        orqNote(`Poder pleno ${on ? 'alargado' : 'encendido'} desde el teléfono hasta las ${hhmm(g.until)}. Objetivo: ${g.objective}`);
        return { text: `Poder pleno ${on ? 'alargado' : 'encendido'} hasta el ${day(g.until)}. El Maestro puede con orq lo que puedes tú, menos encenderlo o alargarlo. Todo queda en su resumen.`, pleno: D.pleno };
      }
      case 'pleno.off': {
        if (!D.pleno.active) return { text: 'El poder pleno ya estaba apagado.', pleno: D.pleno };
        const g = D.plenoTrail[D.plenoTrail.length - 1];
        g.end = { kind: 'apagado', by: 'humano', ts: now(), motivo: '' };
        D.pleno = { active: false, may_on: true, max_hours: 24, trail: true };
        dirty.add('pleno');
        orqNote('Poder pleno apagado desde el teléfono.');
        return { text: 'Poder pleno apagado: el Maestro vuelve a dejarte lo que es tuyo. Su resumen dice qué hizo con él.', pleno: D.pleno };
      }
      case 'pleno.summary':
        return { text: plenoSummary() };
      case 'batch.plan':
        return { plan: batchPlan() };
      case 'batch.run': {
        const shown = body.shown;
        if (!Array.isArray(shown) || !shown.length || shown.some((x) => !x || typeof x.id !== 'string' || typeof x.commit !== 'string')) fail('Falta el plan que viste: pídelo otra vez.');
        if (demoLog.planChange) {         // another ticket went back to its author and returned meanwhile
          demoLog.planChange = false;
          D.rebased = true;
        }
        const now2 = batchPlan();
        const same = JSON.stringify(shown.map((x) => [x.id, x.commit])) === JSON.stringify(now2.places.map((x) => [x.id, x.commit]));
        if (!same) fail('El plan cambió mientras lo mirabas: no se pidió nada. Mira el nuevo.', { changed: true, plan: now2 });
        const id = runBatch(now2.places);
        const asked = now2.places.map((x) => x.id);
        return { text: `Integración pedida de ${asked.join(', ')}, en ese orden y de una en una. Si una no se integra, las que quedan no se intentan y te llega un aviso.`, batch: id, asked, stopped: '' };
      }
      case 'todo.mark': {
        const { n, done, rev } = body;
        if (!Number.isInteger(n) || n < 1 || n > 12) fail('Di qué paso: un número de 1 a 12.');
        if (typeof done !== 'boolean') fail('Falta decir si el paso está hecho o se deshace.');
        if (typeof rev !== 'string' || !/^[0-9a-f]{1,40}$/.test(rev)) fail('Falta la versión de la lista que viste: vuelve a abrirla.');
        if (rev !== D.todo.rev) fail('La lista cambió mientras la mirabas: no se marcó nada. Mira la nueva.', { changed: true, todo: clone(D.todo) });
        const step = D.todo.steps[n - 1];
        if (!step) fail(`No hay un paso ${n}: la lista tiene ${D.todo.steps.length}.`, { changed: false, todo: clone(D.todo) });
        if (step.done === done) return { text: 'Ya estaba así.', todo: clone(D.todo) };
        Object.assign(step, { done, done_by: done ? 'humano' : '', done_at: done ? now() : null });
        D.todo = { ...D.todo, updated: now() };
        dirty.add('todo');
        orqNote(`Te toca: paso ${n} ${done ? 'hecho' : 'por hacer otra vez'}, desde el teléfono.`);
        return { text: done ? `Paso ${n} hecho.` : `Paso ${n} otra vez por hacer.`, todo: clone(D.todo) };
      }
      case 'quota.refresh':
        for (const pool of D.quota) for (const w of pool.windows) w.used = Math.min(0.99, Math.max(0.01, w.used + (Math.random() - 0.4) * 0.04));
        dirty.add('quota');
        return {};
      case 'snapshot':
        later(50, () => send(snapshot()));
        return {};
      case 'project.list':
        return {
          projects: PROJECTS.map((x) => ({ id: x.id, name: x.name, where: 'proyectos', open: !!x.sid && sessions.some((y) => y.sid === x.sid && y.online),
            here: !!x.sid && x.sid === S.sid, used: x.used || null })).sort((a, b) => Number(b.open) - Number(a.open) || (b.used || 0) - (a.used || 0)),
          roots: ROOTS,
        };
      case 'session.rename': {
        const name = String(body.name || '').trim().replace(/\s+/g, ' ').slice(0, 60);
        D.title = name;
        return { text: name ? `La sesión se llama «${name}».` : 'La sesión vuelve a llamarse como el proyecto.', title: name };
      }
      case 'project.open': {
        const x = PROJECTS.find((y) => y.id === body.id);
        if (!x) fail('Ese proyecto ya no está en la lista de este ordenador.');
        if (x.sid) return { text: `${x.name} ya está abierto: búscalo en Sesiones.`, opened: false };
        return openProject(x);
      }
      case 'project.new': {
        const name = String(body.name || '').trim();
        if (!NEW_NAME.test(name) || /[. ]$/.test(name) || name.includes('..')) fail('El nombre solo puede llevar letras, números, espacios, puntos y guiones (hasta 60).');
        if (!ROOTS.some((r) => r.id === String(body.root || '0'))) fail('Esa carpeta de proyectos no existe.');
        if (PROJECTS.some((y) => y.name.toLowerCase() === name.toLowerCase())) fail(`Ya existe una carpeta ${name} en ${ROOTS[0].path}.`);
        const x = { id: Math.random().toString(16).slice(2, 14).padEnd(12, '0'), name, sid: '', used: 0 };
        PROJECTS.push(x);
        orqNote(`Proyecto nuevo desde el teléfono: ${ROOTS[0].path}\\${name}`);
        return openProject(x);
      }
      default:
        fail(`Orden desconocida: ${body.op}`);
    }
    return {};
  }

  async function order(body) {
    await new Promise((resolve) => setTimeout(resolve, 140 + Math.random() * 160));
    const here = sessions.find((x) => x.sid === S.sid);
    if (!here || !here.online || variant === 'offline') throw new OrderError('El ordenador no está conectado.', 'offline');
    if (variant === 'sinrele') throw new OrderError('Sin conexión con el relé.', 'link');
    if (S.sid !== SID) {
      // the other sessions of the demo only open projects: the scripted one is «reservas»
      if (body.op === 'snapshot') {
        later(50, () => apply(clone(other(here))));
        return { t: 'result', ok: true };
      }
      if (!/^project\.|^maestro\.choices$/.test(String(body.op))) {
        throw new OrderError('En la demostración esta sesión solo abre proyectos: lo demás se prueba en «reservas».', 'rejected', { ok: false });
      }
    }
    if (variant === 'antiguo' && /^(pleno|batch|todo)\./.test(String(body.op))) {
      throw new OrderError(`Orden desconocida: ${body.op}`, 'rejected', { ok: false, error: `Orden desconocida: ${body.op}` });
    }
    const result = handle(clone(body));
    if (variant === 'antiguo' && result && result.ticket) result.ticket = aged({ tickets: [result.ticket] }).tickets[0];
    later(30, flush);
    return { t: 'result', ok: true, ...clone(result) };
  }

  async function file(ticketId, name) {
    demoLog.files.push(ticketId + '/' + name);
    await new Promise((resolve) => setTimeout(resolve, 260));
    if (/^A-\d+$/.test(ticketId)) {
      if (variant === 'offline' && !urls.has(ticketId + '/' + name)) throw new OrderError('El ordenador no está conectado.', 'offline');
      const own = findFile(ticketId, name);
      if (!own) throw new OrderError(`El artefacto ${ticketId} no tiene ningún archivo llamado ${name}.`, 'rejected');
      const kind = fileKind(own.type, name);
      const key = ticketId + '/' + name;
      if (kind === 'text') return { name, kind, bytes: new TextEncoder().encode(own.text).length, url: '', text: async () => own.text };
      if (!urls.has(key)) urls.set(key, URL.createObjectURL(await drawn(own.draw)));
      return { name, kind, bytes: 0, url: urls.get(key), text: async () => '' };
    }
    const t = byId(ticketId);
    const entry = t && t.files.find((f) => f.name === name);
    if (!entry) throw new OrderError(`${ticketId} no tiene ninguna entrega llamada ${name}.`, 'rejected');
    const kind = fileKind(entry.type, name);
    const key = ticketId + '/' + name;
    const info = { name, kind, bytes: entry.bytes, url: '', text: async () => TEXTS[name] || `(${name}: contenido de demostración)\n` };
    if (kind === 'text') return info;
    if (!urls.has(key)) {
      const blob = kind === 'image' ? await demoImage() : kind === 'video' ? await demoVideo() : kind === 'audio' ? demoAudio()
        : kind === 'pdf' ? demoPdf() : new Blob(['demostración de orq\n'], { type: 'application/octet-stream' });
      urls.set(key, URL.createObjectURL(blob));
      if (kind !== 'other') entry.bytes = blob.size;
    }
    info.url = urls.get(key);
    info.bytes = entry.bytes;
    return info;
  }

  // -- sessions ----------------------------------------------------------------

  const sessions = [
    { sid: SID, pc: '9f2c41aa07b3', name: 'PC de escritorio', project: 'reservas', online: variant !== 'offline', since: Math.round(t0 - 5200), seen: Math.round(t0 - (variant === 'offline' ? 7400 : 2)) },
    { sid: SID2, pc: '9f2c41aa07b3', name: 'PC de escritorio', project: 'Inicio', home: true, online: variant !== 'offline', since: Math.round(t0 - 9000), seen: Math.round(t0 - (variant === 'offline' ? 7400 : 2)) },
    { sid: SID3, pc: '9f2c41aa07b3', name: 'PC de escritorio', project: 'pruebas-viejas', online: false, since: Math.round(t0 - 86400 * 3), seen: Math.round(t0 - 86400 * 3) },
  ];

  /** What another session of the demo shows: Inicio, or a project just opened, empty and waiting. */
  const other = (x) => {
    const home = !!x.home;
    const started = x.since || t0;
    return {
      t: 'snapshot', v: 1, sid: x.sid, cached: !x.online, at: x.online ? now() : x.seen, project: { name: x.project },
      maestro: { ...SONNET, engine: 'claude', state: 'LISTO', activity: 'espera tu mensaje', busy: false, context: { tokens: home ? 4200 : 1800, window: 200000 } },
      conversation: { id: 'C-001', title: home ? 'Inicio' : 'Arranque del proyecto', events: home ? [
        { ts: started, agent_id: 'orq', kind: 'status', summary: 'Sesión Inicio: desde el teléfono, Sesiones → Abrir un proyecto.', parent: null, data: { orq: true } },
      ] : [
        { ts: started, agent_id: 'orq', kind: 'status', summary: `Maestro: claude:sonnet@medium · conversación nueva (C-001).`, parent: null, data: { orq: true } },
      ] },
      tickets: [], fleet: [], decisions: [], quota: D.quota, spend: { project: 0, all: 11.8 }, notice: '',
    };
  };

  function attach(sid) {
    const x = sessions.find((y) => y.sid === sid);
    if (!x) return;
    setSid(sid);
    if (sid === SID) later(220, () => send(snapshot(variant === 'offline')));
    else later(220, () => apply(clone(other(x))));
  }

  function live() {
    send(snapshot());
    later(400, () => maestroSays('Va bien. Ahora mismo:\n\n- **T-013** (cobro): sonnet está arreglando el webhook, que no comprobaba la firma.\n- **T-014** (recordatorios): qwen los está revisando en local, sin gastar cuota.\n- **T-015** (ilustraciones) espera la tarjeta gráfica.\n\nTe tocan **tres cosas**: decidir sobre el calendario (T-012, aprobado en la segunda ronda), mirar por qué falló el entorno de pruebas (T-010) y dos preguntas mías.'));
    later(900, () => work(A1, 1900));
    later(1700, () => work(A3, 2600));
    later(2600, childWork);
    later(17000, reviewLands);
    later(31000, newTicket);
    const loop = () => {
      flush();
      later(1500, loop);
    };
    later(1200, loop);
  }

  /** One tone of the nova, alone: the Maestro waits, and only what makes that tone win is left to wait. */
  const TONES = ['fallo', 'atasco', 'cuota', 'pregunta', 'listo', 'reposo'];
  function settle(tone) {
    setMaestro('LISTO', 'espera tu mensaje', false);
    const drop = (...ids) => {
      D.tickets = D.tickets.filter((t) => !ids.includes(t.id));
      D.fleet = D.fleet.filter((a) => !ids.includes(a.ticket));
    };
    D.decisions = tone === 'pregunta' ? D.decisions.filter((d) => d.kind !== 'permiso') : [];
    if (tone === 'fallo') byId('T-010').updated = now();
    if (tone !== 'fallo' && tone !== 'atasco') drop('T-010');
    if (tone !== 'cuota' && tone !== 'fallo' && tone !== 'atasco') {
      drop('T-011');
      D.auto.held = [];
      Object.assign(D.quota[1].windows[0], { used: 0.24, resets_at: t0 + 11200, status: 'allowed' });
    }
    drop('T-018', 'T-019', 'T-020');
    D.todo = { ...D.todo, steps: [] };
    if (tone === 'pregunta' || tone === 'reposo') drop('T-012');
    if (tone === 'reposo') drop('T-013', 'T-014');
    D.notice = '';
    send(snapshot());
    if (tone === 'reposo') return;
    later(900, () => work(A1, 1900));
    later(1700, () => work(A3, 2600));
    const loop = () => {
      flush();
      later(1500, loop);
    };
    later(1200, loop);
  }

  return {
    demo: true,
    async start() {
      S.dev = 'd3m0d3m0d3m0';
      S.voice = true;
      S.pushKey = '';
      const blocked = { unpaired: ['unpaired'], pairing: ['pairing'], door: ['door', 'asking'], expired: ['pair_failed', 'expired', 'pairing expired'], pair_failed: ['pair_failed', 'unauthorized', 'unknown pairing'],
        home_only: ['home_only'], unauthorized: ['unauthorized', 'unauthorized', 'unknown device'] }[variant];
      if (blocked) {
        if (variant === 'home_only') setLink('waiting', Date.now() + 21000);
        setPhase(...blocked);
        return;
      }
      setPhase('ready');
      if (variant === 'unreachable' || variant === 'sinrele') {
        if (variant === 'sinrele') {
          S.sessions = clone(sessions).map((x) => ({ ...x, online: false }));
          setSid(SID);
          apply(clone({ ...snapshot(true), sid: SID, at: t0 - 1300 }));
        }
        setLink('waiting', Date.now() + 14000);
        const again = () => {
          setLink('connecting');
          later(1600, () => {
            setLink('waiting', Date.now() + 30000);
            later(30000, again);
          });
        };
        later(14000, again);
        return;
      }
      S.sessions = clone(sessions);
      S.wake = variant === 'offline';      // the relay knows how to switch this computer on
      setLink('open');
      emit('sessions');
      if (variant === 'vacio') {
        D.tickets.length = 0;
        D.todo = { ...D.todo, steps: [] };
        D.fleet.splice(1);
        D.decisions = [];
        D.conversation.events = [];
        setMaestro('LISTO', 'espera tu mensaje', false);
      }
      if (variant === 'sinmaestro') {
        D.maestro = null;
        D.fleet.shift();
        D.conversation.events = [];
      }
      setSid(SID);
      if (variant === 'offline') {
        setMaestro('LISTO', 'espera tu mensaje', false);
        for (const a of D.fleet) {
          a.started -= 7400;
          if (a.ended) a.ended -= 7400;
          if (a.live) Object.assign(a, { live: false, state: 'DETENIDO', ended: t0 - 7400, activity: 'sesión cerrada' });
        }
        send({ ...snapshot(true), at: t0 - 7400 });
      } else if (variant === 'vacio' || variant === 'sinmaestro') {
        send(snapshot());
      } else if (TONES.includes(variant)) {
        settle(variant);
      } else {
        live();
      }
    },
    stop() {
      stopped = true;
      for (const id of timers) clearTimeout(id);
      for (const url of urls.values()) URL.revokeObjectURL(url);
    },
    /** The door, in the demo: there is no fingerprint to check, and it says so. */
    enter() {
      setPhase('door', 'checking');
      later(1400, () => setPhase('door', 'cancelled', 'En la demostración no hay huella que comprobar.'));
    },
    kick() {
      if (S.link === 'waiting') {
        setLink('connecting');
        later(1500, () => setLink('waiting', Date.now() + 30000));
      }
    },
    attach,
    order,
    /** The fingerprint before a delicate order, in the demo: there is none to ask for; it counts that it was asked. */
    async presence() {
      demoLog.presence += 1;
      await new Promise((resolve) => setTimeout(resolve, 350));
      if (demoLog.presenceFails) throw new Error('No se confirmó la huella: no se mandó nada.');
      return true;
    },
    /** Switching the computer on, in the demo: the signal "leaves", and nothing comes of it. */
    async forget(sid) {
      const at = sessions.findIndex((x) => x.sid === sid);
      if (at < 0 || sessions[at].online) throw new OrderError(at < 0 ? 'Esa sesión ya no está en la lista.' : 'Esa sesión está abierta: ciérrala primero.', 'relay');
      sessions.splice(at, 1);
      S.sessions = clone(sessions);
      emit('sessions');
      return { ok: true };
    },
    async wake() {
      await new Promise((resolve) => setTimeout(resolve, 700));
      return { ok: true };
    },
    file,
    /** The whole index, page by page, as net.js asks for it. */
    async artifacts() {
      if (demoLog.indexWaitMs) await new Promise((resolve) => setTimeout(resolve, demoLog.indexWaitMs));
      const rows = [];
      let offset = 0;
      let last = null;
      while (offset != null) {
        last = await order({ op: 'artifact.list', offset });
        rows.push(...last.artifacts);
        offset = last.next;
      }
      return { rows, total: last.total, capped: last.capped, mark: last.mark };
    },
    async voice() {
      await new Promise((resolve) => setTimeout(resolve, 1100));
      return 'Integra el calendario y dile a sonnet que el webhook rechace las firmas falsas.';
    },
    ensureSession: async () => true,
    pushKey: async () => '',
    pushSubscribe: async () => true,
    pushUnsubscribe: async () => true,
    forgetLocal: async () => {},
  };
}
