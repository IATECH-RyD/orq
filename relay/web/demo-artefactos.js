// What the Maestro published in the demo (`orq artefacto add`), to see Artefactos and its viewer without a
// computer: a long implementation plan in Markdown (tables, code, task lists, notes, an image of its own), a
// preview page (a folder with its image, and things that must not load or run), a style guide in two versions,
// and data as CSV and JSON. demo.js serves them as the PC would (`artifact.list`, `file.get`).

const PLAN = `# Plan de implementación · Reservas v1

> [!NOTE]
> Este plan reparte la primera versión de las reservas en tres tickets que no se pisan. **Falta que confirmes si
> seguimos con él**: mientras tanto, el calendario y los recordatorios siguen en marcha. Lo que puede salir mal está
> en [Riesgos](#riesgos).

## Resumen

La primera versión deja **reservar una hora, pagarla y recibir un recordatorio**. Todo lo demás (bonos, listas de
espera, varias sedes) queda para la segunda. El orden importa: el calendario y el cobro tocan la base de datos y van
uno detrás de otro con el cerrojo \`db\`; los recordatorios pueden ir en paralelo.

| Pieza | Qué incluye | Queda fuera | Ticket |
| --- | --- | --- | --- |
| Calendario | Horas libres, apartar 10 min, zona horaria del negocio | Varias sedes | T-012 |
| Cobro | Pasarela en modo de pruebas, devolución al cancelar | Bonos y descuentos | T-013 |
| Recordatorios | Correo 24 h antes, enlace para cancelar | SMS | T-014 |

## Arquitectura

![Esquema de la arquitectura: navegador, API, cola de trabajos y base de datos](esquema-arquitectura.png)

La API es la única que escribe en la base de datos. Los correos salen de una **cola de trabajos**, nunca dentro de la
petición: una reserva no tarda más porque el servicio de correo vaya lento.

## Fases

1. **Calendario** (T-012): la tabla \`hora\`, la transacción con bloqueo de fila y la vista de la semana.
2. **Cobro** (T-013): el pago se pide al apartar la hora; si no llega en 10 minutos, la hora vuelve a estar libre.
3. **Recordatorios** (T-014): un trabajo programado por reserva; cancelar la reserva lo borra de la cola.
4. **Pulido**: textos, estados vacíos y accesibilidad (las ilustraciones las genera T-015).

## Tareas

- [x] Modelo de datos de horas y reservas
- [x] Reservar en una transacción (sin reservas dobles)
- [x] Apartar la hora 10 minutos mientras se paga
- [ ] Webhook de la pasarela con firma verificada
- [ ] Devolución al cancelar con más de 24 h
- [ ] Recordatorio 24 h antes en la zona del negocio
- [ ] Prueba de Playwright con dos navegadores a la vez

## Modelo de datos

\`\`\`sql
-- una hora del calendario: libre, apartada mientras se paga, o reservada
create table hora (
  id          uuid primary key,
  recurso     uuid not null references recurso(id),
  inicio      timestamptz not null,
  estado      text not null default 'libre',   -- libre | apartada | reservada
  apartada_en timestamptz,
  unique (recurso, inicio)
);
\`\`\`

## API

\`\`\`ts
// Reserva una hora libre. Dos peticiones a la vez: solo una gana; la otra recibe 409.
export async function reservarHora(id: string, cliente: string): Promise<Reserva> {
  return db.transaction(async (tx) => {
    const hora = await tx.hora.findFirst({ where: { id, estado: 'libre' }, lock: 'update' });
    if (!hora) throw new Conflicto('ya reservada');
    await tx.hora.update({ where: { id }, data: { estado: 'apartada', apartada_en: new Date() } });
    return tx.reserva.create({ data: { hora: id, cliente, pagada: false } });
  });
}
\`\`\`

## Configuración

\`\`\`yaml
reservas:
  zona_horaria: Europe/Madrid   # la del negocio, no la del servidor
  apartar_minutos: 10
  cancelar_gratis_horas: 24
pasarela:
  modo: pruebas
  webhook_secreto: ${'${'}PASARELA_SECRETO}
\`\`\`

## Riesgos

| Riesgo | Probabilidad | Impacto | Señal temprana | Mitigación | Quién | Ticket |
| --- | :---: | :---: | --- | --- | --- | --- |
| Dos personas reservan la misma hora | Media | Alto | Un 409 en los registros que no esperábamos | Bloqueo de fila y restricción única | Calendario | T-012 |
| La pasarela no avisa del pago | Baja | Alto | Horas apartadas que caducan con pago hecho | Conciliar cada noche contra la pasarela | Cobro | T-013 |
| Horas desplazadas por la zona horaria | Media | Medio | Quejas de horas «una antes» en invierno | Guardar en UTC y mostrar en la zona del negocio | Calendario | T-012 |
| Correos en la carpeta de spam | Media | Medio | Tasa de apertura por debajo del 20 % | Dominio con SPF, DKIM y DMARC | Recordatorios | T-014 |
| La cola de trabajos se atasca | Baja | Medio | Más de 100 trabajos pendientes | Alerta y reintento con espera creciente | Recordatorios | T-014 |

> [!WARNING]
> El cobro **no** sale del modo de pruebas hasta que la persona lo decida: cambiar \`modo\` a \`real\` es una decisión
> suya, no de un ticket.

## Calendario

| Semana | Calendario | Cobro | Recordatorios |
| --- | --- | --- | --- |
| 1 | Hecho y revisado | Empieza al soltar \`db\` | En revisión |
| 2 | Integrado | En revisión | Integrado |
| 3 | — | Integrado | — |

## Pruebas

\`\`\`bash
npm test                      # unitarias de reservas y cobro
npx playwright test reservar  # dos navegadores a la vez sobre la misma hora
\`\`\`

## Preguntas abiertas

- ¿Hasta cuándo se puede cancelar sin coste? (D-004: mientras tanto, 24 h)
- ¿Con qué se mandan los correos? (D-005: mientras tanto, un servicio con API)

## Anexo: glosario

**Apartar**: dejar una hora retenida mientras se paga. **Conciliar**: comparar lo cobrado con lo que dice la
pasarela. El esquema, en grande: [esquema-arquitectura.png](esquema-arquitectura.png).
`;

const PREVIEW = `<!doctype html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta http-equiv="refresh" content="0; url=https://example.com/">
<title>Reservas · vista previa</title>
<link rel="stylesheet" href="https://example.com/estilos.css">
<style>
  :root { --tinta: #12202c; --marca: #0f7c6e; --suave: #e9f4f1; }
  * { box-sizing: border-box; }
  body { margin: 0; font: 16px/1.5 system-ui, sans-serif; color: var(--tinta); background: #fbfaf7; }
  header { padding: 44px 24px 36px; background: linear-gradient(135deg, #0f7c6e, #1d4e89); color: #fff; }
  header h1 { margin: 0 0 6px; font-size: 30px; letter-spacing: -.02em; }
  header p { margin: 0; opacity: .85; max-width: 34em; }
  .logo { width: 56px; height: 56px; border-radius: 14px; margin-bottom: 16px; display: block; }
  main { padding: 24px; display: grid; gap: 16px; max-width: 880px; margin: 0 auto; }
  .semana { display: grid; grid-template-columns: repeat(5, 1fr); gap: 8px; }
  .hora { padding: 12px 6px; border-radius: 12px; text-align: center; background: var(--suave); border: 1px solid #cfe6df; font-weight: 600; }
  .hora.ocupada { background: #eceff2; color: #8a96a3; border-color: #e1e5ea; text-decoration: line-through; }
  .hora.elegida { background: var(--marca); color: #fff; border-color: var(--marca); }
  .tarjeta { padding: 18px; border-radius: 16px; background: #fff; box-shadow: 0 6px 20px -12px rgba(18,32,44,.35); }
  .boton { display: inline-block; padding: 12px 18px; border-radius: 999px; background: var(--marca); color: #fff; text-decoration: none; font-weight: 600; }
  .fondo { background-image: url(https://example.com/rastreador.png); }
  table { width: 100%; border-collapse: collapse; }
  td, th { padding: 8px; border-bottom: 1px solid #e6e2da; text-align: left; }
</style>
<script>document.title = 'esto no debe ejecutarse'; fetch('https://example.com/robar');</script>
</head>
<body>
<header>
  <img class="logo" src="img/logo.png" alt="Logotipo">
  <h1>Reserva tu hora</h1>
  <p>Elige un hueco libre de esta semana, págalo en un minuto y te recordamos la cita el día antes.</p>
</header>
<main>
  <section class="tarjeta">
    <h2>Martes 9</h2>
    <div class="semana">
      <div class="hora">09:00</div><div class="hora ocupada">10:00</div><div class="hora elegida">11:00</div>
      <div class="hora">12:00</div><div class="hora ocupada">13:00</div>
    </div>
  </section>
  <section class="tarjeta fondo">
    <h2>Tu reserva</h2>
    <table><tr><th>Hora</th><td>martes 9, 11:00</td></tr><tr><th>Precio</th><td>25 €</td></tr><tr><th>Cancelación</th><td>gratis hasta 24 h antes</td></tr></table>
    <p style="margin-top:16px"><a class="boton" href="https://example.com/pagar" onclick="alert('no')">Pagar y reservar</a></p>
    <img src="https://example.com/pixel.gif" alt="" width="1" height="1">
  </section>
  <form action="https://example.com/enviar"><button>Enviar</button></form>
</main>
</body>
</html>
`;

const GUIDE_V1 = `# Guía de estilo de la interfaz

## Colores

| Uso | Color |
| --- | --- |
| Marca | verde azulado |
| Texto | tinta |

## Botones

- Uno principal por pantalla.
- Verbos: «Reservar», «Pagar», «Cancelar».
`;

const GUIDE_V2 = `# Guía de estilo de la interfaz

> [!TIP]
> Cambios desde la v01: estados vacíos y tono de los textos.

## Colores

| Uso | Color | Contraste sobre blanco |
| --- | --- | --- |
| Marca | verde azulado | 4,9:1 |
| Texto | tinta | 15,8:1 |
| Ocupado | gris | 3,1:1 (solo con tachado) |

## Botones

- Uno principal por pantalla.
- Verbos: «Reservar», «Pagar», «Cancelar».

## Estados vacíos

Una ilustración (T-015) y una frase que diga qué hacer: «No quedan horas esta semana. Mira la siguiente».

## Tono

De tú, frases cortas, sin tecnicismos.
`;

function csv() {
  const days = ['lun 1', 'mar 2', 'mié 3', 'jue 4', 'vie 5', 'lun 8', 'mar 9', 'mié 10', 'jue 11', 'vie 12', 'lun 15', 'mar 16', 'mié 17', 'jue 18', 'vie 19', 'lun 22', 'mar 23', 'mié 24', 'jue 25', 'vie 26', 'lun 29', 'mar 30'];
  const rows = ['día;sala;horas ofrecidas;reservadas;ocupación;canceladas;sin presentarse;ingresos (€);"nota, si la hay"'];
  days.forEach((d, k) => {
    for (const sala of ['A', 'B']) {
      const offered = 8;
      const booked = (k * 3 + (sala === 'A' ? 5 : 2)) % 9;
      const cancelled = (k + (sala === 'A' ? 1 : 0)) % 3;
      rows.push(`${d};${sala};${offered};${booked};${Math.round((booked / offered) * 100)} %;${cancelled};${k % 4 === 0 ? 1 : 0};${booked * 25};${k === 6 && sala === 'A' ? '"festivo local; abrió solo la sala A"' : ''}`);
    }
  });
  return rows.join('\n') + '\n';
}

/** The same month by quarter of an hour: a sheet wider than a phone draws whole (the viewer cuts it, and says so). */
function csvByQuarter() {
  const quarters = Array.from({ length: 96 }, (_, q) => `${String(Math.floor(q / 4)).padStart(2, '0')}:${String((q % 4) * 15).padStart(2, '0')}`);
  const rows = [['día', 'sala', ...quarters].join(',')];
  for (let day = 1; day <= 30; day++) {
    for (const sala of ['A', 'B']) rows.push([day, sala, ...quarters.map((_, q) => (q >= 36 && q < 80 ? (day * 7 + q * 3 + (sala === 'A' ? 1 : 0)) % 3 : 0))].join(','));
  }
  return rows.join('\n') + '\n';
}

const SUMMARY = {
  mes: '2026-11',
  salas: { A: { horas: 176, reservadas: 109, ocupacion: 0.62 }, B: { horas: 176, reservadas: 88, ocupacion: 0.5 } },
  picos: [{ dia: 'martes', hora: '11:00', ocupacion: 0.93 }, { dia: 'jueves', hora: '18:00', ocupacion: 0.88 }],
  cancelaciones: { total: 21, gratis: 17, con_cargo: 4, motivos: { enfermedad: 9, otra_cita: 7, sin_motivo: 5 } },
  ingresos_eur: 4925,
  notas: null,
  revisado: true,
};

/** `[{id, title, version, note, by, ago, files: [{name, type, text?|draw?}]}]`, ago in seconds before the demo's start. */
export const PUBLISHED = [
  { id: 'A-001', title: 'Plan de implementación', version: 1, by: 'maestro', ago: 1480,
    note: 'Falta que confirmes si seguimos con este plan (te lo pregunto en Te esperan).',
    files: [{ name: 'maestro/A-001/plan-implementacion.md', type: 'text', text: PLAN },
      { name: 'maestro/A-001/esquema-arquitectura.png', type: 'image', draw: 'diagram' }] },
  { id: 'A-002', title: 'Vista previa de la página de reservas', version: 1, by: 'maestro', ago: 600,
    note: 'Así quedaría la página de reservar. Mírala en el teléfono y dime si el orden te convence.',
    files: [{ name: 'maestro/A-002/preview/index.html', type: 'text', text: PREVIEW },
      { name: 'maestro/A-002/preview/img/logo.png', type: 'image', draw: 'logo' }] },
  { id: 'A-003', title: 'Ocupación de noviembre', version: 1, by: 'humano', ago: 86400 + 5400, note: '',
    files: [{ name: 'maestro/A-003/ocupacion-noviembre.csv', type: 'text', text: csv() },
      { name: 'maestro/A-003/resumen.json', type: 'text', text: JSON.stringify(SUMMARY, null, 1) },
      { name: 'maestro/A-003/ocupacion-por-cuarto-de-hora.csv', type: 'text', text: csvByQuarter() }] },
  { id: 'A-004', title: 'Guía de estilo de la interfaz', version: 1, by: 'maestro', ago: 3 * 86400 + 7200, note: '',
    files: [{ name: 'maestro/A-004/guia-estilo.md', type: 'text', text: GUIDE_V1 }] },
  { id: 'A-005', title: 'Guía de estilo de la interfaz', version: 2, by: 'maestro', ago: 86400 + 3600,
    note: 'La v02 añade los estados vacíos y el tono de los textos.',
    files: [{ name: 'maestro/A-005/guia-estilo.md', type: 'text', text: GUIDE_V2 }] },
];

/** The plan as a decision and a notice name it. */
export const PLAN_REF = { id: 'A-001', title: 'Plan de implementación', version: 1, name: 'maestro/A-001/plan-implementacion.md' };

/** The index rows of what the Maestro published (core/artefactos.py `index`). */
export function maestroRows(t0) {
  const rows = [];
  for (const a of PUBLISHED) {
    a.files.forEach((f, k) => rows.push({
      name: f.name, file: f.name.split('/').pop(), title: a.title, type: f.type,
      bytes: f.text != null ? new TextEncoder().encode(f.text).length : f.draw === 'diagram' ? 48210 : 9120,
      at: Math.round((t0 - a.ago) * 10) / 10, version: a.version, attachment: k > 0,
      // the note only on the main row, as the computer sends it (core/artefactos.py `index`)
      origin: { kind: 'maestro', id: a.id, title: a.title, by: a.by, main: k === 0, ...(k === 0 ? { note: a.note } : {}) },
    }));
  }
  return rows;
}

export function findFile(id, name) {
  const a = PUBLISHED.find((x) => x.id === id);
  return a ? a.files.find((f) => f.name === name) || null : null;
}

/** The images of the demo's artefacts, drawn: the architecture diagram and the preview's logo. */
export function drawn(kind) {
  const canvas = document.createElement('canvas');
  const ctx = canvas.getContext('2d');
  if (kind === 'logo') {
    canvas.width = canvas.height = 128;
    const g = ctx.createLinearGradient(0, 0, 128, 128);
    g.addColorStop(0, '#ffffff');
    g.addColorStop(1, '#cfe9e3');
    ctx.fillStyle = g;
    ctx.fillRect(0, 0, 128, 128);
    ctx.fillStyle = '#0f7c6e';
    ctx.beginPath();
    ctx.arc(64, 64, 40, 0, Math.PI * 2);
    ctx.fill();
    ctx.fillStyle = '#fff';
    ctx.font = '600 44px system-ui, sans-serif';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText('R', 64, 67);
  } else {
    canvas.width = 1200;
    canvas.height = 560;
    ctx.fillStyle = '#0d1520';
    ctx.fillRect(0, 0, 1200, 560);
    const box = (x, y, w, h, title, sub, color) => {
      ctx.fillStyle = '#152233';
      ctx.strokeStyle = color;
      ctx.lineWidth = 3;
      ctx.beginPath();
      ctx.roundRect(x, y, w, h, 18);
      ctx.fill();
      ctx.stroke();
      ctx.fillStyle = '#eef2f8';
      ctx.font = '600 28px system-ui, sans-serif';
      ctx.fillText(title, x + 24, y + 48);
      ctx.fillStyle = '#9aa6ba';
      ctx.font = '20px system-ui, sans-serif';
      ctx.fillText(sub, x + 24, y + 82);
    };
    const arrow = (x1, y1, x2, y2) => {
      ctx.strokeStyle = '#3cc8f0';
      ctx.lineWidth = 3;
      ctx.beginPath();
      ctx.moveTo(x1, y1);
      ctx.lineTo(x2, y2);
      ctx.stroke();
      const a = Math.atan2(y2 - y1, x2 - x1);
      ctx.beginPath();
      ctx.moveTo(x2, y2);
      ctx.lineTo(x2 - 16 * Math.cos(a - 0.4), y2 - 16 * Math.sin(a - 0.4));
      ctx.lineTo(x2 - 16 * Math.cos(a + 0.4), y2 - 16 * Math.sin(a + 0.4));
      ctx.closePath();
      ctx.fillStyle = '#3cc8f0';
      ctx.fill();
    };
    box(40, 60, 300, 120, 'Navegador', 'calendario y pago', '#3cc8f0');
    box(450, 60, 300, 120, 'API', 'única que escribe', '#3dd68c');
    box(860, 60, 300, 120, 'Pasarela', 'modo de pruebas', '#f5b84a');
    box(450, 340, 300, 120, 'Base de datos', 'horas y reservas', '#b49cff');
    box(860, 340, 300, 120, 'Cola de trabajos', 'recordatorios', '#ff9d5c');
    arrow(340, 120, 448, 120);
    arrow(750, 120, 858, 120);
    arrow(600, 180, 600, 338);
    arrow(750, 400, 858, 400);
    ctx.fillStyle = '#6f7c92';
    ctx.font = '18px system-ui, sans-serif';
    ctx.fillText('Esquema de la arquitectura · Reservas v1', 40, 530);
  }
  return new Promise((resolve, reject) => canvas.toBlob((b) => (b ? resolve(b) : reject(new Error('sin imagen'))), 'image/png'));
}
