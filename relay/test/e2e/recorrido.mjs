// El recorrido de la app de punta a punta (2026-12-01): la app web en modo demostración, en un Chrome sin
// pantalla y a tamaño de teléfono, pantalla por pantalla y con las acciones de verdad, antes de cada APK.
//
//   node relay/test/e2e/recorrido.mjs            (ORQ_CHROME=<ruta de chrome.exe> si no lo encuentra)
//   ORQ_CAPTURAS=<carpeta> guarda además una captura en los pasos que la piden: para una propuesta visual
//
// Sin dependencias: Node 24 trae WebSocket y fetch, y Chrome habla el protocolo de DevTools. Falla si una
// pantalla no se pinta, si la consola enseña un error, si algo se sale del ancho o un botón corta su texto,
// o si una acción (resolver un hallazgo, subir un presupuesto, integrar) no deja lo que debe.

import { spawn } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:http';
import { tmpdir } from 'node:os';
import { extname, join, normalize, resolve, sep } from 'node:path';
import { fileURLToPath } from 'node:url';

const WEB = resolve(fileURLToPath(new URL('../../web/', import.meta.url)));
const PHONE = { width: 412, height: 892, deviceScaleFactor: 2, mobile: true };
const TYPES = {
  '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.mjs': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8', '.json': 'application/json', '.webmanifest': 'application/manifest+json',
  '.svg': 'image/svg+xml', '.png': 'image/png', '.woff2': 'font/woff2', '.woff': 'font/woff', '.ttf': 'font/ttf', '.ico': 'image/x-icon',
};

// -- the web client, served as the relay serves it ----------------------------------------------------------

function serve() {
  const server = createServer((req, res) => {
    const path = decodeURIComponent(new URL(req.url, 'http://x').pathname);
    const file = normalize(join(WEB, path === '/' ? 'index.html' : path));
    if (!file.startsWith(WEB + sep) && file !== WEB || !existsSync(file) || statSync(file).isDirectory()) {
      res.writeHead(404).end();
      return;
    }
    res.writeHead(200, { 'Content-Type': TYPES[extname(file)] || 'application/octet-stream', 'Cache-Control': 'no-store' });
    res.end(readFileSync(file));
  });
  return new Promise((ok) => server.listen(0, '127.0.0.1', () => ok(server)));
}

// -- Chrome, through its DevTools protocol --------------------------------------------------------------------

function findChrome() {
  const candidates = [
    process.env.ORQ_CHROME,
    'C:/Program Files/Google/Chrome/Application/chrome.exe',
    'C:/Program Files (x86)/Google/Chrome/Application/chrome.exe',
    join(process.env.LOCALAPPDATA || '', 'Google/Chrome/Application/chrome.exe'),
    'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
    '/usr/bin/google-chrome', '/usr/bin/chromium', '/usr/bin/chromium-browser',
  ].filter(Boolean);
  return candidates.find((p) => existsSync(p));
}

const sleep = (ms) => new Promise((ok) => setTimeout(ok, ms));

async function launch() {
  const chrome = findChrome();
  if (!chrome) throw new Error('No encuentro Chrome: dilo con ORQ_CHROME=<ruta>');
  const profile = mkdtempSync(join(tmpdir(), 'orq-recorrido-'));
  const proc = spawn(chrome, ['--headless=new', '--disable-gpu', '--no-first-run', '--no-default-browser-check',
    '--disable-extensions', '--remote-debugging-port=0', `--user-data-dir=${profile}`, 'about:blank'], { stdio: 'ignore' });
  const portFile = join(profile, 'DevToolsActivePort');
  for (let i = 0; i < 200 && !existsSync(portFile); i++) await sleep(100);
  if (!existsSync(portFile)) throw new Error('Chrome no abrió su puerto de depuración');
  await sleep(200);
  const port = readFileSync(portFile, 'utf8').split('\n')[0].trim();
  let pages = [];
  for (let i = 0; i < 50 && !pages.length; i++) {
    pages = (await (await fetch(`http://127.0.0.1:${port}/json/list`)).json()).filter((t) => t.type === 'page');
    if (!pages.length) await sleep(100);
  }
  const ws = new WebSocket(pages[0].webSocketDebuggerUrl);
  await new Promise((ok, ko) => { ws.onopen = ok; ws.onerror = () => ko(new Error('no se pudo hablar con Chrome')); });
  let id = 0;
  const waiting = new Map();
  const listeners = [];
  ws.onmessage = (event) => {
    const msg = JSON.parse(event.data);
    if (msg.id && waiting.has(msg.id)) {
      const { ok, ko } = waiting.get(msg.id);
      waiting.delete(msg.id);
      if (msg.error) ko(new Error(msg.error.message));
      else ok(msg.result);
    } else if (msg.method) {
      for (const fn of listeners) fn(msg);
    }
  };
  const send = (method, params = {}) => new Promise((ok, ko) => {
    const n = ++id;
    waiting.set(n, { ok, ko });
    ws.send(JSON.stringify({ id: n, method, params }));
  });
  const close = () => {
    try { ws.close(); } catch { /* already gone */ }
    proc.kill();
    setTimeout(() => { try { rmSync(profile, { recursive: true, force: true }); } catch { /* Chrome still holds it */ } }, 500);
  };
  return { send, on: (fn) => listeners.push(fn), close };
}

// -- the walk ---------------------------------------------------------------------------------------------------

const errors = [];
let done = 0;

async function main() {
  const server = await serve();
  const base = `http://127.0.0.1:${server.address().port}/index.html?demo`;
  const b = await launch();
  b.on((msg) => {
    if (msg.method === 'Runtime.exceptionThrown') {
      const d = msg.params.exceptionDetails;
      errors.push('excepción: ' + ((d.exception && d.exception.description) || d.text));
    } else if (msg.method === 'Runtime.consoleAPICalled' && msg.params.type === 'error') {
      errors.push('consola: ' + msg.params.args.map((a) => a.value ?? a.description ?? '').join(' ').slice(0, 600));
    }
  });
  await b.send('Runtime.enable');
  await b.send('Page.enable');
  await b.send('Emulation.setDeviceMetricsOverride', PHONE);
  await b.send('Emulation.setTouchEmulationEnabled', { enabled: true });

  const run = async (body) => {
    const res = await b.send('Runtime.evaluate', { expression: `(async () => { ${body} })()`, awaitPromise: true, returnByValue: true });
    if (res.exceptionDetails) throw new Error((res.exceptionDetails.exception && res.exceptionDetails.exception.description) || res.exceptionDetails.text);
    return res.result.value;
  };
  const until = async (what, body, ms = 8000) => {
    const end = Date.now() + ms;
    while (Date.now() < end) {
      if (await run(body).catch(() => false)) return;
      await sleep(120);
    }
    const seen = await run(`const d = document.querySelector('dialog[open]');
      return location.hash + (d ? ' · diálogo abierto: ' + d.innerText.replace(/\s+/g, ' ').slice(0, 200) : '') +
        ' · toasts: ' + [...document.querySelectorAll('.toast')].map((t) => t.innerText.replace(/\s+/g, ' ')).join(' / ');`).catch(() => '');
    throw new Error(`no llegó: ${what} (${seen})`);
  };
  const go = async (hash) => {
    await run(`location.hash = ${JSON.stringify(hash)}; return true;`);
    await sleep(350);
  };
  // the same checks on every screen: nothing wider than the phone, no button cutting its own label
  const tidy = async (where) => {
    const bad = await run(`
      const out = [];
      if (document.documentElement.scrollWidth > innerWidth + 1) out.push('la página es más ancha que el teléfono (' + document.documentElement.scrollWidth + ' px)');
      for (const b of document.querySelectorAll('.actions .btn, .perm-a .btn')) {
        const r = b.getBoundingClientRect();
        if (r.width && b.scrollWidth > b.clientWidth + 2) out.push('botón cortado: «' + b.textContent.trim() + '»');
        if (r.width && r.right > innerWidth + 1) out.push('botón fuera de la pantalla: «' + b.textContent.trim() + '»');
      }
      return out;`);
    if (bad.length) throw new Error(`${where}: ${bad.join('; ')}`);
  };
  // a setting with its slider under the text: the text keeps the row's width (2026-12-02: beside its slider, the
  // text of «Avisos con la app abierta» was squeezed to one word per line on the phone)
  const roomy = (rows) => run(`
    const rows = ${rows};
    if (!rows.length) return 'no está el ajuste';
    for (const row of rows) {
      row.scrollIntoView({ block: 'center' });
      const name = (row.querySelector('.set-t b') || {}).textContent || '?';
      const text = row.querySelector('.set-t').getBoundingClientRect(), all = row.getBoundingClientRect();
      const range = row.querySelector('.set-range').getBoundingClientRect();
      const value = row.querySelector('.set-v');
      if (text.width < all.width * 0.9) return name + ': el texto ocupa ' + Math.round(text.width) + ' de ' + Math.round(all.width) + ' px';
      if (range.top < text.bottom - 1) return name + ': la barra no va debajo del texto';
      if (range.top - text.bottom > 40) return name + ': hay un hueco de ' + Math.round(range.top - text.bottom) + ' px entre el texto y la barra';
      if (range.width < all.width * 0.5) return name + ': la barra mide ' + Math.round(range.width) + ' px';
      if (value && value.scrollWidth > value.clientWidth + 1) return name + ': el valor no cabe («' + value.textContent + '»)';
    }
    for (const r of document.querySelectorAll('.set-row:not(.set-col) .set-t')) {
      if (r.getBoundingClientRect().width < 150) return 'un ajuste deja su texto en ' + Math.round(r.getBoundingClientRect().width) + ' px';
    }
    return '';`);
  const shots = process.env.ORQ_CAPTURAS ? resolve(process.env.ORQ_CAPTURAS) : '';
  if (shots) mkdirSync(shots, { recursive: true });
  const shot = async (name) => {
    if (!shots) return;
    await sleep(350);   // the sheet's and the toast's own animation
    const { data } = await b.send('Page.captureScreenshot', { format: 'png' });
    writeFileSync(join(shots, name + '.png'), Buffer.from(data, 'base64'));
  };
  const step = async (name, fn) => {
    const before = errors.length;
    try {
      await fn();
    } catch (err) {
      throw new Error(`«${name}»: ${err.message}`);
    }
    if (errors.length > before) throw new Error(`«${name}»: ${errors.slice(before).join(' | ')}`);
    done += 1;
    console.log(`  ok  ${name}`);
  };
  const click = (scope, text) => run(`
    const all = [...document.querySelectorAll(${JSON.stringify(scope)})].filter((e) => e.offsetParent !== null);
    const hit = all.find((e) => e.textContent.trim() === ${JSON.stringify(text)}) || all.find((e) => e.textContent.trim().startsWith(${JSON.stringify(text)}));
    if (!hit) throw new Error('no está el botón «' + ${JSON.stringify(text)} + '»');
    if (hit.disabled) throw new Error('el botón «' + ${JSON.stringify(text)} + '» está desactivado');
    hit.click();
    return true;`);
  const fill = (value) => run(`
    const f = document.querySelector('dialog[open] textarea, dialog[open] input.field');
    if (!f) throw new Error('no hay campo');
    f.value = ${JSON.stringify(value)};
    f.dispatchEvent(new Event('input', { bubbles: true }));
    return true;`);

  try {
    await b.send('Page.navigate', { url: base + '#view=esquema' });
    await step('el esquema se pinta con el Maestro y los tickets', async () => {
      await until('el Maestro en el esquema', `return /MAESTRO/i.test(document.body.innerText) && /T-013/.test(document.body.innerText);`, 15000);
      await tidy('esquema');
    });
    await step('la vista espacial dibuja', async () => {
      await click('button', 'Espacio');
      await until('el lienzo del espacio', `return !!document.querySelector('canvas');`);
      await sleep(600);
      await click('button', 'Esquema');
    });
    await step('la conversación enseña mensajes y el campo para escribir', async () => {
      await go('#view=conversacion');
      await until('mensajes', `return document.querySelectorAll('textarea, [contenteditable]').length > 0 && document.body.innerText.length > 200;`);
      await tidy('conversación');
    });
    await step('Te esperan: permisos, preguntas, listos y atascos, cada uno con su acción', async () => {
      await go('#view=esperan');
      await until('las cuatro secciones', `return ['permisos','preguntas','listos','fallos'].every((k) => document.querySelector('[data-section="' + k + '"]'));`);
      await until('los botones de los tickets', `return document.querySelectorAll('[data-section="fallos"] article .actions').length >= 3;`);
      const mains = await run(`return [...document.querySelectorAll('[data-section="fallos"] article')].map((a) => a.querySelector('.tk-id').textContent + ':' + (a.querySelector('.actions .btn') || {}).textContent);`);
      if (!mains.some((m) => /T-011:.*Reasignar a Anthropic/.test(m))) throw new Error('T-011 no ofrece «Reasignar a Anthropic» primero: ' + mains);
      if (!mains.some((m) => /T-016:.*Pasar al Maestro/.test(m))) throw new Error('T-016 no ofrece «Pasar al Maestro» primero: ' + mains);
      if (!mains.some((m) => /T-017:.*Subir presupuesto/.test(m))) throw new Error('T-017 no ofrece «Subir presupuesto» primero: ' + mains);
      await tidy('Te esperan');
    });
    await step('un ticket listo dice por qué espera y se abre por pestañas', async () => {
      await go('#view=ticket/T-012');
      await until('el titular', `return /Listo para integrar\\./.test((document.querySelector('.vb') || {}).textContent || '');`);
      for (const tab of ['entregas', 'revision', 'actividad', 'resumen']) {
        await run(`document.querySelector('#tk-tab-${tab}').click(); return true;`);
        await until(`la pestaña ${tab}`, `return !document.querySelector('#tk-panel-${tab}').hidden && document.querySelector('#tk-panel-${tab}').children.length > 0;`);
      }
      await run(`document.querySelector('#tk-tab-actividad').click(); return true;`);
      await until('la línea de tiempo y las compuertas', `return document.querySelectorAll('.tlx .tl').length >= 8 && /128 pasan/.test(document.querySelector('.gates-proved').textContent);`);
      await tidy('ticket');
    });
    await step('un hallazgo menor se da por resuelto con su motivo', async () => {
      await go('#view=ticket/T-016');
      await until('la ficha', `return !!document.querySelector('#tk-tab-revision');`);
      await run(`document.querySelector('#tk-tab-revision').click(); return true;`);
      await until('los hallazgos numerados', `return document.querySelectorAll('.rv-fd .rv-n').length === 5 && document.querySelectorAll('.rv-fd.settled').length === 1;`);
      await run(`const f = [...document.querySelectorAll('.rv-fd')].find((x) => /prueba del caso/.test(x.textContent)); f.open = true; f.querySelector('.rv-settle').click(); return true;`);
      await until('la hoja del motivo', `return /Dar por resuelto el hallazgo 4/.test(document.body.innerText);`);
      await fill('Lo cubre T-018, que prueba todos los plazos.');
      await click('dialog[open] button', 'Dar por resuelto');
      await until('el hallazgo resuelto', `return document.querySelectorAll('.rv-fd.settled').length === 2 && [...document.querySelectorAll('.rv-fd.settled')].some((x) => /Resuelto por ti/.test(x.textContent));`);
    });
    await step('un presupuesto agotado se sube y el ticket vuelve a la cola', async () => {
      await go('#view=ticket/T-017');
      await until('el titular', `return /presupuesto agotado/.test((document.querySelector('.vb') || {}).textContent || '');`);
      // where its budget comes from («4 $ × 3 por L») and that the Maestro raised it (src/orq/core/presupuesto.py)
      await until('de dónde sale el presupuesto', `const s = (document.querySelector('.tk-budget') || {}).textContent || ''; return s.includes('Presupuesto: 15 $, puesto a mano') && s.includes('4 $ × 3 por L');`);
      await run(`document.querySelector('#tk-tab-actividad').click(); return true;`);
      await until('la subida del Maestro en la línea de tiempo', `return document.querySelector('#tk-panel-actividad').textContent.includes('el Maestro subió el presupuesto a 15 $');`);
      await click('.tkx-bar button', 'Subir presupuesto');
      await until('la hoja', `return /Subir el presupuesto de T-017/.test(document.body.innerText);`);
      await fill('25');
      await click('dialog[open] button', 'Subir y seguir');
      await until('en cola', `return /En cola/i.test((document.querySelector('.vb') || {}).textContent || '');`);
    });
    await step('un ticket en pausa por cuota se reasigna a otro motor desde su ficha', async () => {
      await go('#view=ticket/T-011');
      await until('el titular de cuota', `return /Espera cuota de Gemini; Anthropic tiene margen/.test((document.querySelector('.vb') || {}).textContent || '');`);
      await tidy('ticket cuota');
      await click('.tkx-bar button', 'Reasignar');
      await until('el selector de motores', `return /Reasignar T-011/.test(document.body.innerText) && document.querySelectorAll('dialog[open] .picker-i').length >= 3;`);
      await fill('Gemini sin cuota');
      await run(`
        const card = [...document.querySelectorAll('dialog[open] .picker-i')].find((el) => /Claude Sonnet/i.test(el.textContent));
        if (!card) throw new Error('no está Claude Sonnet en el selector');
        const btn = [...card.querySelectorAll('.chip-btn')].find((b) => b.textContent.trim() === 'medium');
        if (!btn) throw new Error('no está el esfuerzo medium');
        btn.click();
        return true;`);
      await until('reasignado y en cola', `return /En cola/i.test((document.querySelector('.vb') || {}).textContent || '') && /claude:sonnet@medium/.test(document.body.innerText);`);
      await run(`document.querySelector('#tk-tab-actividad').click(); return true;`);
      await until('el historial de reasignación', `return /reasignado de agy:gemini-3\\.8-flash a claude:sonnet@medium: Gemini sin cuota/.test(document.querySelector('#tk-panel-actividad').textContent);`);
      await tidy('ticket reasignado');
    });
    await step('integrar un ticket enseña sus pasos hasta terminar', async () => {
      await go('#view=ticket/T-012');
      await until('el botón', `return [...document.querySelectorAll('.tkx-bar button')].some((b) => /Integrar/.test(b.textContent));`);
      await click('.tkx-bar button', 'Integrar');
      await until('la confirmación', `return !!document.querySelector('dialog[open]');`);
      await click('dialog[open] button', 'Integrar');
      await until('los pasos de la integración', `return document.querySelectorAll('.mg .mg-s, .mg-bar i').length > 0;`, 10000);
      await until('integrado', `return /Integrado/.test((document.querySelector('.vb') || {}).textContent || '');`, 40000);
    });
    await step('cuotas y sesiones se pintan', async () => {
      await go('#view=cuotas');
      await until('cuotas', `return document.body.innerText.length > 100 && !/no está a la vista/.test(document.body.innerText);`);
      await tidy('cuotas');
      await go('#view=sesiones');
      await until('sesiones', `return /Sesiones/.test(document.body.innerText);`);
      await tidy('sesiones');
      const squeezed = await roomy(`[...document.querySelectorAll('.set-row.set-col')].filter((r) => r.querySelector('[aria-label="Duración de los avisos con la app abierta"]'))`);
      if (squeezed) throw new Error('el ajuste de los avisos: ' + squeezed);
      await shot('0-ajuste-avisos');
    });
    await step('Esta sesión: los agentes por laboratorio y la cuota de cada motor se cambian', async () => {
      await go('#view=sesiones');
      const box = `document.querySelector('[data-section="esta-sesion"]')`;
      await until('el bloque', `return !!${box} && !!${box}.querySelector('[aria-label="Agentes a la vez por laboratorio"]');`);
      // only the engines the computer has: the demo has Claude Code and Antigravity, not Codex
      const names = await run(`return [...${box}.querySelectorAll('.set-row .set-t b')].map((b) => b.textContent);`);
      if (names.join('|') !== 'Agentes a la vez por laboratorio|Claude Code|Antigravity (Gemini, y Claude/GPT por agy)') throw new Error('ajustes: ' + names.join(', '));
      if (!(await run(`return /Más agentes terminan antes, pero gastan la cuota más rápido/.test(${box}.innerText);`))) throw new Error('falta la ayuda de los agentes');
      const slide = (aria, value) => run(`
        const r = ${box}.querySelector('[aria-label="${aria}"]');
        if (!r || r.disabled) throw new Error('la barra «${aria}» no está o no se puede mover');
        r.value = '${value}';
        r.dispatchEvent(new Event('input', { bubbles: true }));
        r.dispatchEvent(new Event('change', { bubbles: true }));
        return true;`);
      await slide('Agentes a la vez por laboratorio', 5);
      await until('5 agentes', `const r = ${box}.querySelector('[aria-label="Agentes a la vez por laboratorio"]');
        return r.value === '5' && r.closest('.set-row').querySelector('.set-v').textContent === '5 agentes'
          && [...document.querySelectorAll('.toast')].some((t) => /Hasta 5 agentes a la vez por laboratorio/.test(t.textContent));`);
      await slide('Hasta qué parte de su cuota: Claude Code', 100);
      await until('Claude Code sin límite', `const r = ${box}.querySelector('[aria-label="Hasta qué parte de su cuota: Claude Code"]');
        const row = r.closest('.set-row');
        return r.value === '100' && row.querySelector('.set-v').textContent === '100 %' && /Sin límite: puede gastarla entera/.test(row.innerText)
          && [...document.querySelectorAll('.toast')].some((t) => /Claude Code: sin límite, puede gastar su cuota entera/.test(t.textContent));`);
      await slide('Hasta qué parte de su cuota: Antigravity (Gemini, y Claude/GPT por agy)', 70);
      await until('Antigravity al 70 %', `const row = ${box}.querySelector('[aria-label^="Hasta qué parte de su cuota: Antigravity"]').closest('.set-row');
        return row.querySelector('.set-v').textContent === '70 %' && /Al llegar al 70 %/.test(row.innerText)
          && [...document.querySelectorAll('.toast')].some((t) => /Antigravity .*: hasta el 70 % de su cuota/.test(t.textContent));`);
      // what the computer obeys now, as the phone holds it (the slider alone moves before the answer)
      await until('los valores en el estado', `const { S } = await import('./state.js'); const l = S.auto.limits;
        return l.agents === 5 && l.agents_chosen && l.engines.map((e) => e.stop + ':' + e.chosen).join(',') === '1:true,0.7:true';`);
      const squeezed = await roomy(`[...${box}.querySelectorAll('.set-row.set-col')]`);
      if (squeezed) throw new Error('Esta sesión: ' + squeezed);
      await tidy('Esta sesión');
      await run(`${box}.scrollIntoView({ block: 'start' }); return true;`);
      await shot('7-esta-sesion');
      // a computer whose orq does not send these values: the block is not there
      await run(`const { S, emit } = await import('./state.js'); const { limits, ...rest } = S.auto; S.auto = rest; emit(['auto']); return true;`);
      await until('sin el bloque', `return !${box}.children.length && /Este teléfono/.test(document.body.textContent);`);
      await run(`const { S, emit } = await import('./state.js'); S.auto = null; emit(['auto']); return true;`);
      await until('sin el bloque ni auto', `return !${box}.children.length;`);
    });
    await step('/clear en la conversación abre una nueva', async () => {
      await go('#view=conversacion');
      await until('el campo', `return !!document.querySelector('textarea');`);
      await run(`const t = document.querySelector('textarea'); t.value = '/clear'; t.dispatchEvent(new Event('input', { bubbles: true }));
        document.querySelector('form.composer').requestSubmit(); return true;`);
      await until('la conversación nueva', `return /Conversación nueva/.test(document.body.innerText) && document.querySelectorAll('.conv-log .me').length === 0;`);
      await shot('1-clear-conversacion-nueva');
    });
    await step('una sesión sin conexión se quita de la lista', async () => {
      await go('#view=sesiones');
      await until('la sesión vieja', `return /pruebas-viejas/.test(document.body.innerText) && !!document.querySelector('[aria-label^="Quitar «pruebas-viejas»"]');`);
      await shot('2-sesiones-con-botones');
      if (await run(`return !!document.querySelector('.sess-row [aria-label^="Quitar «reservas»"]');`)) throw new Error('ofrece quitar una sesión abierta');
      await run(`document.querySelector('[aria-label^="Quitar «pruebas-viejas»"]').click(); return true;`);
      await until('la confirmación', `return /no se borra nada/.test(document.body.innerText);`);
      await shot('3-quitar-de-la-lista');
      await click('dialog[open] button', 'Quitar de la lista');
      await until('fuera de la lista', `return !/pruebas-viejas/.test(document.querySelector('.sessions').innerText);`);
      await shot('4-sesion-quitada');
      if (shots) {
        await run(`document.querySelector('[aria-label="Cerrar esta sesión en el ordenador"]').click(); return true;`);
        await until('la hoja de cerrar', `return /como con orq rc stop/.test(document.body.innerText);`);
        await shot('5-cerrar-sesion');
        await run(`document.querySelector('dialog[open]').close(); return true;`);
      }
      if (!(await run(`return !!document.querySelector('[aria-label="Cerrar esta sesión en el ordenador"]');`))) throw new Error('la sesión abierta no ofrece cerrarse');
      await tidy('sesiones');
    });
    await step('un ticket dice qué hizo con él la evaluación de modelos', async () => {
      await go('#view=ticket/T-016');
      await until('la ficha', `return !!document.querySelector('#tk-tab-resumen');`);
      await run(`document.querySelector('#tk-tab-resumen').click(); return true;`);
      await until('la evaluación', `return /Evaluación de modelos/.test(document.body.innerText) && /revisa también, a ciegas/.test(document.body.innerText);`);
      await run(`[...document.querySelectorAll('.blk-t')].find((x) => /Evaluación/.test(x.textContent)).scrollIntoView({ block: 'start' }); return true;`);
      await tidy('evaluación');
      await shot('6-evaluacion-del-ticket');
    });
    await step('el tema claro no rompe ninguna pantalla', async () => {
      await run(`document.documentElement.dataset.theme = 'light'; return true;`);
      for (const view of ['esquema', 'esperan', 'ticket/T-016']) {
        await go('#view=' + view);
        await sleep(300);
        await tidy('tema claro, ' + view);
      }
    });
  } finally {
    b.close();
    server.close();
  }
  console.log(`Recorrido de la app: ${done} pasos bien.`);
}

main().catch((err) => {
  console.error(`Recorrido de la app: FALLA ${err.message}`);
  process.exit(1);
});
