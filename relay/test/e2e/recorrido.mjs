// El recorrido de la app de punta a punta (2026-12-01): la app web en modo demostración, en un Chrome sin
// pantalla y a tamaño de teléfono, pantalla por pantalla y con las acciones de verdad, antes de cada APK.
//
//   node relay/test/e2e/recorrido.mjs            (ORQ_CHROME=<ruta de chrome.exe> si no lo encuentra)
//   ORQ_CAPTURAS=<carpeta> guarda además una captura en los pasos que la piden: para una propuesta visual
//   ORQ_RECORRIDO_SEGUIR=1 sigue tras un paso que falla y los dice todos al final (para ver, antes de un arreglo,
//   cada paso que lo prueba fallar por su cuenta)
//   ORQ_RECORRIDO_SOLO=<expresión> corre solo los pasos cuyo nombre encaja (los del visor se valen por sí mismos)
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
import { staticCsp } from '../../src/http.ts';

const WEB = resolve(fileURLToPath(new URL('../../web/', import.meta.url)));
const PHONE = { width: 412, height: 892, deviceScaleFactor: 2, mobile: true };
const PHONE_390 = { width: 390, height: 844, deviceScaleFactor: 2, mobile: true };
const DESK = { width: 1366, height: 900, deviceScaleFactor: 1, mobile: false };
const TYPES = {
  '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.mjs': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8', '.json': 'application/json', '.webmanifest': 'application/manifest+json',
  '.svg': 'image/svg+xml', '.png': 'image/png', '.woff2': 'font/woff2', '.woff': 'font/woff', '.ttf': 'font/ttf', '.ico': 'image/x-icon',
};

// -- the web client, served as the relay serves it: with the same policy (relay/src/http.ts) -------------------

/** Every request the server received, as it came (`/notices?…`): what really left the page. */
const hits = [];

function serve() {
  const server = createServer((req, res) => {
    hits.push(req.url);
    const path = decodeURIComponent(new URL(req.url, 'http://x').pathname);
    const file = normalize(join(WEB, path === '/' ? 'index.html' : path));
    if (!file.startsWith(WEB + sep) && file !== WEB || !existsSync(file) || statSync(file).isDirectory()) {
      res.writeHead(404).end();
      return;
    }
    res.writeHead(200, { 'Content-Type': TYPES[extname(file)] || 'application/octet-stream', 'Cache-Control': 'no-store',
      'Content-Security-Policy': staticCsp(null) });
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
const failed = [];
let done = 0;

async function main() {
  const server = await serve();
  const origin = `http://127.0.0.1:${server.address().port}`;
  const base = `${origin}/index.html?demo`;
  const b = await launch();
  b.on((msg) => {
    if (msg.method === 'Runtime.exceptionThrown') {
      const d = msg.params.exceptionDetails;
      errors.push('excepción: ' + ((d.exception && d.exception.description) || d.text));
    } else if (msg.method === 'Runtime.consoleAPICalled' && msg.params.type === 'error') {
      errors.push('consola: ' + msg.params.args.map((a) => a.value ?? a.description ?? '').join(' ').slice(0, 600));
    }
  });
  const requests = [];
  // a request the browser stopped before it left (a policy: `csp`) is announced too: what stopped it, by address
  const asked = new Map();
  const blocked = new Map();
  b.on((msg) => {
    if (msg.method === 'Network.requestWillBeSent') {
      requests.push(msg.params.request.url);
      asked.set(msg.params.requestId, msg.params.request.url);
    } else if (msg.method === 'Network.loadingFailed' && msg.params.blockedReason) {
      blocked.set(asked.get(msg.params.requestId), msg.params.blockedReason);
    }
  });
  await b.send('Runtime.enable');
  await b.send('Network.enable');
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
  const only = process.env.ORQ_RECORRIDO_SOLO ? new RegExp(process.env.ORQ_RECORRIDO_SOLO, 'i') : null;
  const step = async (name, fn) => {
    if (only && !only.test(name)) return;
    const before = errors.length;
    try {
      await fn();
      if (errors.length > before) throw new Error(errors.slice(before).join(' | '));
    } catch (err) {
      if (!process.env.ORQ_RECORRIDO_SEGUIR) throw new Error(`«${name}»: ${err.message}`);
      failed.push(name);
      console.log(`  FALLA  ${name}: ${err.message.slice(0, 400)}`);
      return;
    }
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
    await step('el Maestro publica un artefacto: en la conversación, el aviso se toca y lo abre', async () => {
      await until('el aviso de la conversación', `const a = document.querySelector('.conv-art'); return !!a && /Plan de implementación v01/.test(a.textContent);`);
      await run(`document.querySelector('.conv-art').click(); return true;`);
      await until('el plan en el visor', `return location.hash.startsWith('#view=archivo/A-001/') && !!document.querySelector('.doc-body .md-h1');`, 10000);
    });
    // -- T-068: the chat is only the conversation; the rest is in «Actividad»; nothing moves the reader ------------
    const sweep = () => run(`for (const t of document.querySelectorAll('.toast')) t.remove(); return true;`);
    // something arrives now, as the computer would send it
    const arrives = (kind, data, summary = '') => run(`const { demoLog } = await import('/demo.js');
      demoLog.ev('maestro', ${JSON.stringify(kind)}, ${JSON.stringify(summary)}, ${JSON.stringify(data)}); return true;`);
    const where = () => run(`const v = document.querySelector('.view'); return { top: Math.round(v.scrollTop), end: Math.round(v.scrollHeight - v.scrollTop - v.clientHeight) };`);
    const arrowCount = `Number((document.querySelector('.conv-jump-n:not([hidden])') || {}).textContent || 0)`;
    // what the page left for its next frame is done: after drawing the chat again it goes back to the end once more
    // there, and on a busy computer that frame comes late
    const frames = () => run(`await new Promise((ok) => requestAnimationFrame(() => requestAnimationFrame(ok))); return true;`);
    await step('el chat es solo la conversación: ni órdenes, ni avisos, ni otras sesiones, ni registro', async () => {
      await go('#view=conversacion');
      await until('la respuesta del Maestro', `const l = document.querySelector('.conv-log'); return !!l && /Te tocan/.test(l.textContent) && !l.querySelector('.say.writing');`, 20000);
      const inline = await run(`const l = document.querySelector('.conv-log'); const out = [...['.acts', '.orq-msg', '.ctk']].filter((s) => l.querySelector(s));
        for (const word of ['[registro]', 'orq ticket', 'aviso de orq', 'Otra sesión', 'mensaje de Inicio', 'pasó las compuertas', 'Miré T-014']) if (l.textContent.includes(word)) out.push(word);
        return out;`);
      if (inline.length) throw new Error('en el chat se ve: ' + inline.join(', '));
      if (!(await run(`return /el ordenador se reinicia mañana a las 8/.test(document.querySelector('.conv-log').textContent);`))) throw new Error('falta lo que un mensaje mixto dice a la persona');
      await until('al final del chat', `const v = document.querySelector('.view'); return v.scrollHeight - v.scrollTop - v.clientHeight < 80;`);
      await tidy('chat limpio');
      await sweep();
      await shot('k1-chat-limpio');
    });
    await step('Actividad, desde la tarjeta del Maestro: todo lo oculto, en orden y con los resultados plegados', async () => {
      await until('el contador en la tarjeta', `const n = document.querySelector('.conv-who .conv-new'); return !!n && !n.hidden && Number(n.textContent) > 5;`);
      await run(`document.querySelector('.conv-who').click(); return true;`);
      await until('la entrada del menú con su contador', `return [...document.querySelectorAll('dialog[open] .menu-i')].some((b) => /^Actividad/.test(b.textContent) && b.querySelector('.conv-new'));`);
      await sweep();
      await shot('k2-menu-del-maestro');
      await click('dialog[open] .menu-i', 'Actividad');
      await until('la vista', `return location.hash === '#view=actividad' && !!document.querySelector('.act-log .acts') && !!document.querySelector('.act-log .ctk');`);
      const seen = await run(`const t = document.querySelector('.act-log').textContent;
        return ['orq ticket new', 'orq → Maestro', 'Otra sesión → Maestro', 'registro', 'Miré T-014'].filter((w) => !t.includes(w));`);
      if (seen.length) throw new Error('falta en Actividad: ' + seen.join(', '));
      if (await run(`return [...document.querySelectorAll('.act-log .act-d')].some((d) => d.offsetParent !== null);`)) throw new Error('un resultado no está plegado');
      await run(`const a = [...document.querySelectorAll('.act-log .act')].find((x) => /orq status/.test(x.textContent)); a.scrollIntoView({ block: 'center' }); a.querySelector('.act-h').click(); return true;`);
      await until('el resultado desplegado', `return [...document.querySelectorAll('.act-log .act-d')].some((d) => d.offsetParent !== null && /agentes en marcha/.test(d.textContent));`);
      await tidy('actividad');
      await sweep();
      await shot('k3-actividad');
      await run(`document.querySelector('[aria-label="Volver"]').click(); return true;`);
      await until('de vuelta, sin nada nuevo', `const n = document.querySelector('.conv-who .conv-new'); return location.hash === '#view=conversacion' && !!n && n.hidden;`);
      await sweep();
      await arrives('tool_start', { id: 'k9', name: 'Bash', input: { command: 'orq lock' } }, 'Bash orq lock');
      await until('una entrada nueva, contada en la tarjeta', `const n = document.querySelector('.conv-who .conv-new'); return !n.hidden && Number(n.textContent) >= 1;`);
      if (await run(`return !!document.querySelector('.toast');`)) throw new Error('la actividad no avisa');
    });
    await step('leyendo arriba, lo nuevo no mueve la vista y la flecha lo cuenta; se conserva al volver', async () => {
      const height = await run(`const v = document.querySelector('.view'); return v.scrollHeight - v.clientHeight;`);
      if (height < 200) throw new Error('el chat de la demo no da para subir (' + height + ' px)');
      await frames();                   // one still pending would take the view back to the end
      await run(`document.querySelector('.view').scrollTop = 60; return true;`);
      await frames();
      const before = (await where()).top;
      await arrives('text', { text: 'Primer mensaje mientras lees arriba.' });
      await arrives('result', { ok: true });
      await arrives('text', { text: 'Y un segundo, con `T-014` listo.' });
      await arrives('text', { text: '[registro] esto no cuenta en la flecha' });
      await until('la flecha con dos o más', `return !document.querySelector('.conv-jump').hidden && ${arrowCount} >= 2;`);
      const moved = (await where()).top;
      if (Math.abs(moved - before) > 2) throw new Error(`la vista saltó de ${before} a ${moved}`);
      // a new picture of the computer draws the chat again: still no jump
      await run(`const { emit } = await import('/state.js'); emit(['snapshot', 'conversation']); return true;`);
      await frames();
      if (Math.abs((await where()).top - before) > 2) throw new Error('al redibujar, la vista saltó a ' + (await where()).top);
      await tidy('flecha con contador');
      await sweep();
      await shot('k4-flecha-con-contador');
      const count = await run(`return ${arrowCount};`);
      await go('#view=esquema');
      await go('#view=conversacion');
      await until('el chat otra vez', `return !!document.querySelector('.conv-log .say');`);
      await frames();
      if (Math.abs((await where()).top - before) > 2) throw new Error(`al volver a la pestaña: ${(await where()).top} en vez de ${before}`);
      await until('la flecha conserva su cuenta al volver', `return ${arrowCount} >= ${count};`);
      await run(`document.querySelector('.conv-jump').click(); return true;`);
      // all the way down: the smooth scroll has ended, however long it takes
      await until('al final, sin flecha', `const v = document.querySelector('.view'); return v.scrollHeight - v.scrollTop - v.clientHeight < 2 && document.querySelector('.conv-jump').hidden;`);
      await arrives('text', { text: 'Ya al final: esto se sigue solo.' });
      await until('sigue al final', `const v = document.querySelector('.view'); return /se sigue solo/.test(document.querySelector('.conv-log').textContent)
        && v.scrollHeight - v.scrollTop - v.clientHeight < 8 && document.querySelector('.conv-jump').hidden;`);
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
      // T-107: the permissions first and with their deadline, the count in the tab's name, links a finger can hit
      const seen = await run(`const tab = [...document.querySelectorAll('.nav .tab')].find((t) => /Te esperan/.test(t.textContent));
        return { first: (document.querySelector('.waiting').firstElementChild || { dataset: {} }).dataset.section,
          left: [...document.querySelectorAll('.perm-age')].map((e) => e.textContent), tab: tab.getAttribute('aria-label'),
          short: [...document.querySelectorAll('.decision-top .chip, .todo-links .chip')].filter((a) => a.getBoundingClientRect().height < 44).map((a) => a.textContent) };`);
      if (seen.first !== 'permisos') throw new Error('arriba no van los permisos sino ' + seen.first);
      if (!seen.left.length || seen.left.some((t) => !/^caduca en \d+ min$/.test(t))) throw new Error('plazo de los permisos: ' + seen.left);
      if (!/^Te esperan, \d+ cosas$/.test(seen.tab)) throw new Error('la pestaña se anuncia como «' + seen.tab + '»');
      if (seen.short.length) throw new Error('enlaces de menos de 44 px: ' + seen.short);
      // held tickets say why and since when, on their page and in the list
      await go('#view=ticket/T-021');
      await until('por qué espera', `const b = document.querySelector('.vb'); return !!b && /Espera plaza para lanzar revisor/.test(b.textContent) && /Desde .*\\d{2}:\\d{2}/.test(b.textContent) && !/En marcha/.test(b.textContent);`);
      await go('#view=esquema');
      await until('el motivo en la lista', `return [...document.querySelectorAll('.tk-held')].some((p) => /Espera a T-013 · desde /.test(p.textContent));`);
      await go('#view=esperan');
      await until('Te esperan otra vez', `return !!document.querySelector('[data-section="listos"]');`);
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
    // -- T-048: the phone up to date with orq (screens at 390 px in the dark theme) ------------------------------
    const card = (sel) => `return !!document.querySelector(${JSON.stringify(sel)});`;
    const demoLog = (expr) => run(`const { demoLog } = await import('/demo.js'); return ${expr};`);
    const store = (expr) => run(`const { S } = await import('/state.js'); return ${expr};`);
    const shut = () => run(`for (const d of document.querySelectorAll('dialog[open]')) d.close(); return true;`);
    // the toasts of a step before are not what a picture shows
    const calm = () => run(`for (const t of document.querySelectorAll('.toast')) t.remove(); return true;`);
    await step('D · una auditoría del mismo laboratorio no se ve como aprobación en ninguna vista', async () => {
      await b.send('Emulation.setDeviceMetricsOverride', PHONE_390);
      const said = 'Auditoría NO independiente (mismo laboratorio): no cuenta como aprobación';
      await go('#view=ticket/T-018');
      await until('el titular de aviso', `const v = document.querySelector('.vb'); return !!v && v.textContent.includes(${JSON.stringify(said)}) && /tone-warn/.test(v.className + ' ' + (v.parentNode || {}).className);`);
      const top = await run(`return document.querySelector('.vb').textContent;`);
      if (/Listo para integrar|Aprobado/.test(top)) throw new Error('el titular aún lo da por aprobado: ' + top);
      await tidy('ticket del mismo laboratorio');
      await shot('d1-auditoria-mismo-laboratorio-390-oscuro');
      await run(`document.querySelector('#tk-tab-revision').click(); return true;`);
      await until('la ronda marcada', `const p = document.querySelector('#tk-panel-revision'); return !!p && !!p.querySelector('.v-samelab') && /no independiente/i.test(p.textContent);`);
      const chips = await run(`return document.querySelector('#tk-panel-revision').textContent;`);
      if (/aprueba/i.test(chips)) throw new Error('la revisión enseña APRUEBA');
      await shot('d2-revision-mismo-laboratorio-390-oscuro');
      await go('#view=archivo/T-018/' + encodeURIComponent('T-018-revisor-r0.md'));
      await until('el informe del revisor', `const t = document.querySelector('.rp-title'); return !!t && t.classList.contains('tone-warn') && !!document.querySelector('.v-samelab');`, 10000);
      await go('#view=esperan');
      await until('el aviso en Te esperan', `return [...document.querySelectorAll('.wt-strip.tone-warn, .v-samelab')].some((s) => s.textContent.includes(${JSON.stringify(said)}));`);
      const green = await run(`return [...document.querySelectorAll('article')].filter((a) => /T-018/.test(a.textContent) && a.querySelector('.wt-strip.tone-ok')).length;`);
      if (green) throw new Error('T-018 lleva la franja verde de aprobado');
    });
    await step('C · Te toca va arriba, solo tras los permisos; marcar y desmarcar llegan a orq con su revisión', async () => {
      await go('#view=esperan');
      await until('la lista arriba', `const s = document.querySelector('[data-section="tetoca"]'); if (!s) return false;
        const others = [...document.querySelectorAll('.card, [data-section]')].filter((e) => e !== s && !s.contains(e) && e.offsetParent !== null
          && !e.closest('[data-section="permisos"]'));    // T-107: they run out, so they go first
        return others.every((e) => s.compareDocumentPosition(e) & Node.DOCUMENT_POSITION_FOLLOWING);`);
      const sizes = await run(`return [...document.querySelectorAll('.todo-row')].map((r) => Math.round(r.getBoundingClientRect().height));`);
      if (sizes.length !== 3 || sizes.some((h) => h < 44)) throw new Error('filas de Te toca: ' + sizes.join(', ') + ' px');
      await tidy('Te toca');
      await calm();
      await shot('t1-te-toca-390-oscuro');
      const rev = await store('S.todo.rev');
      await run(`document.querySelectorAll('.todo-row')[1].click(); return true;`);
      await until('el paso 2 hecho en orq', `const { S } = await import('/state.js'); return S.todo.steps[1].done === true && S.todo.steps[1].done_by === 'humano';`);
      await run(`document.querySelectorAll('.todo-row')[1].click(); return true;`);
      await until('el paso 2 otra vez por hacer', `const { S } = await import('/state.js'); return S.todo.steps[1].done === false && document.querySelectorAll('.todo-c')[1].checked === false;`);
      if ((await store('S.todo.rev')) !== rev) throw new Error('marcar no debe cambiar la revisión de la lista en la demo');
      // a list this phone saw before the Maestro put another: nothing is marked, and the new one is drawn
      await sleep(500);   // the computer's own `state` after the last mark comes first (it would put the real list back)
      await run(`const { S, emit } = await import('/state.js'); S.todo = { ...S.todo, rev: 'aaaa1111' }; emit('todo'); return true;`);
      await sleep(200);
      await run(`document.querySelectorAll('.todo-row')[2].click(); return true;`);
      await until('el aviso de lista cambiada', `return [...document.querySelectorAll('.toast')].some((t) => /La lista cambió mientras la mirabas/.test(t.textContent));`);
      await until('la lista de orq otra vez', `const { S } = await import('/state.js'); return S.todo.rev === ${JSON.stringify(rev)} && S.todo.steps[2].done === false && document.querySelectorAll('.todo-c')[2].checked === false;`);
    });
    await step('A · el poder pleno: apagado, encender pide la huella, encendido con su tiempo, resumen y apagar sin huella', async () => {
      await go('#view=esperan');
      await until('la tarjeta apagada', card('[data-pleno="off"]'));
      await run(`document.querySelector('[data-pleno="off"]').scrollIntoView({ block: 'center' }); return true;`);
      await tidy('poder pleno apagado');
      await calm();
      await shot('p1-pleno-apagado-390-oscuro');
      // with [pleno] phone_on off (as it comes): «Encender…» says how to allow it on the computer, and asks for nothing
      await run(`const { S, emit } = await import('/state.js'); S.pleno = { ...S.pleno, may_on: false }; emit('pleno'); return true;`);
      await run(`const { demoLog } = await import('/demo.js'); demoLog.presence = 0; return true;`);
      await click('[data-pleno="off"] button', 'Encender');
      await until('la explicación', `const d = document.querySelector('dialog[open]'); return !!d && /orq perfil cambiar pleno\\.phone_on true/.test(d.textContent) && !d.querySelector('textarea');`);
      await tidy('poder pleno sin permiso del teléfono');
      await shot('p0-pleno-sin-permiso-390-oscuro');
      if ((await demoLog('demoLog.presence')) !== 0) throw new Error('sin permiso se pidió la huella');
      await shut();
      await run(`const { S, emit } = await import('/state.js'); S.pleno = { ...S.pleno, may_on: true }; emit('pleno'); return true;`);
      await click('[data-pleno="off"] button', 'Encender');
      await until('el formulario', `return !!document.querySelector('dialog[open] textarea') && !!document.querySelector('dialog[open] input[type=range]');`);
      await run(`[...document.querySelectorAll('dialog[open] .chip-btn')].find((b) => b.textContent.trim() === '4 h').click(); return true;`);
      await fill('Cerrar el cobro de reservas y dejar listas las pruebas');
      await shot('p2-pleno-formulario-390-oscuro');
      // the fingerprint fails: nothing is sent
      await run(`const { demoLog } = await import('/demo.js'); demoLog.presenceFails = true; demoLog.presence = 0; return true;`);
      await click('dialog[open] button', 'Poner la huella');
      await until('el aviso de la huella', `return /No se confirmó la huella/.test((document.querySelector('dialog[open]') || {}).textContent || '');`);
      if ((await demoLog('demoLog.presence')) !== 1) throw new Error('no se pidió la huella');
      if (await store('S.pleno.active')) throw new Error('sin huella se encendió');
      await run(`const { demoLog } = await import('/demo.js'); demoLog.presenceFails = false; return true;`);
      await click('dialog[open] button', 'Poner la huella');
      await until('encendido', `return !!document.querySelector('[data-pleno="on"]') && !document.querySelector('dialog[open]');`);
      if ((await demoLog('demoLog.presence')) !== 2) throw new Error('la huella no se pidió antes de encender');
      const left = await run(`return document.querySelector('[data-pleno="on"] .pl-left').textContent;`);
      if (!/^quedan (4 h 00 min|3 h 59 min)$/.test(left)) throw new Error('la cuenta atrás dice «' + left + '»');
      const goal = await run(`return document.querySelector('[data-pleno="on"] .pl-g').textContent;`);
      if (!/Cerrar el cobro de reservas/.test(goal)) throw new Error('el objetivo no se ve: ' + goal);
      await run(`document.querySelector('[data-pleno="on"]').scrollIntoView({ block: 'center' }); return true;`);
      await tidy('poder pleno encendido');
      await calm();
      await shot('p3-pleno-encendido-390-oscuro');
      // extending never offers fewer hours than are left: with 4 h left, nothing under 4
      await click('[data-pleno="on"] button', 'Alargar');
      await until('el formulario de alargar', `return !!document.querySelector('dialog[open] input[type=range]');`);
      const least = await run(`const r = document.querySelector('dialog[open] input[type=range]'); return [Number(r.min), Number(r.value), [...document.querySelectorAll('dialog[open] .chip-btn')].map((c) => c.textContent).join(',')];`);
      if (least[0] < 4 || least[1] < 4 || /\b2 h\b/.test(least[2])) throw new Error('alargar ofrece acortarlo: ' + JSON.stringify(least));
      await shut();
      await click('[data-pleno="on"] button', 'Resumen');
      await until('el resumen', `return /Lo que hizo el Maestro con él/.test((document.querySelector('dialog[open] .pl-sum') || {}).textContent || '');`);
      await shot('p4-pleno-resumen-390-oscuro');
      await shut();
      await click('[data-pleno="on"] button', 'Apagar');
      await until('la confirmación', `return /Apagar el poder pleno/.test((document.querySelector('dialog[open]') || {}).textContent || '');`);
      await click('dialog[open] button', 'Apagar');
      await until('apagado', card('[data-pleno="off"]'));
      if ((await demoLog('demoLog.presence')) !== 2) throw new Error('apagar pidió la huella');
    });
    await step('B · Integrar todos enseña el orden y lo que queda fuera; si el plan cambió no pide nada; un lote parado dice dónde y por qué', async () => {
      await go('#view=esperan');
      await until('el botón', `return [...document.querySelectorAll('.lt-all button')].some((b) => /Integrar todos \\([2-9]\\)/.test(b.textContent));`)
      await click('.lt-all button', 'Integrar todos');
      await until('el plan', `const d = document.querySelector('dialog[open]'); return !!d && !!d.querySelector('.lt-order') && /Quedan fuera \\(1\\)/.test(d.textContent);`, 10000);
      const order = await run(`return [...document.querySelectorAll('dialog[open] .lt-order .tk-id')].map((e) => e.textContent).join(',');`);
      // by arrival (the demo's T-014 may have come back from its review meanwhile, last); T-020 clashes with T-019
      // T-018 is an audit (audit_only): it never goes in a batch
      if (!/^T-019(,T-014)?$/.test(order)) throw new Error('el orden es ' + order);
      const n = order.split(',').length;
      const outside = await run(`return [...document.querySelectorAll('dialog[open] .lt-left .tk-id')].map((e) => e.textContent).join(',');`);
      if (outside !== 'T-020') throw new Error('quedan fuera: ' + outside);
      const rule = await run(`return (document.querySelector('dialog[open] .lt-rule') || {}).textContent || '';`);
      if (!/orq nunca hace push/.test(rule)) throw new Error('la hoja no dice si se publica: ' + rule);
      await shot('i1-integrar-todos-plan-390-oscuro');
      // the plan changes before the yes: nothing is asked, and the new one is shown
      await run(`const { demoLog } = await import('/demo.js'); demoLog.planChange = true; return true;`);
      await click('dialog[open] button', n === 1 ? 'Sí, integrar el 1' : `Sí, integrar los ${n}`);
      await until('el plan nuevo', `const d = document.querySelector('dialog[open]'); return !!d && /El plan cambió mientras lo mirabas/.test(d.textContent) && d.querySelectorAll('.lt-order .tk-id').length === ${n + 1};`);
      if (await store('S.tickets.some((t) => t.merge_requested || t.batch)')) throw new Error('con el plan cambiado se pidió algo');
      await run(`const { demoLog } = await import('/demo.js'); demoLog.batchMs = 9000; return true;`);
      await click('dialog[open] button', `Sí, integrar los ${n + 1}`);
      await until('cada uno en su turno', `const p = [...document.querySelectorAll('.lt-pos')].map((e) => e.textContent);
        return p.some((x) => /se integra ahora/.test(x)) && p.filter((x) => /espera su turno: antes va T-0\\d\\d/.test(x)).length === ${n};`, 8000);
      await run(`document.querySelector('.lt-pos').scrollIntoView({ block: 'center' }); return true;`);
      await tidy('lote en marcha');
      await calm();
      await shot('i2-lote-en-marcha-390-oscuro');
      await until('el lote parado', `const c = document.querySelector('[data-section="lote"]'); return !!c && /Lote parado: 0 de ${n + 1} integrados/.test(c.textContent) && /no entró T-019/.test(c.textContent);`, 15000);
      await run(`document.querySelector('[data-section="lote"]').scrollIntoView({ block: 'start' }); return true;`);
      await tidy('lote parado');
      await calm();
      await shot('i3-lote-parado-390-oscuro');
      await click('[data-section="lote"] button', 'Entendido');
      await until('el aviso visto', `return !document.querySelector('[data-section="lote"]');`);
      await run(`const { demoLog } = await import('/demo.js'); demoLog.batchMs = 0; return true;`);
      await b.send('Emulation.setDeviceMetricsOverride', PHONE);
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
    // -- Artefactos (T-038): the tab, the search, the viewer and the isolated preview, on a 390 px phone and a desk
    const fileHash = (id, name) => '#view=archivo/' + id + '/' + encodeURIComponent(name);   // as views/ticket.js fileRoute
    const art = () => `[...document.querySelectorAll('.af-card')].filter((c) => c.offsetParent !== null)`;
    const search = (text) => run(`const q = document.querySelector('.af-q'); q.value = ${JSON.stringify(text)};
      q.dispatchEvent(new Event('input', { bubbles: true })); return true;`);
    const titles = () => run(`return ${art()}.map((c) => c.querySelector('.af-title').textContent);`);
    const viewerOf = async (what, origin) => {
      await until(what, `return location.hash.startsWith('#view=archivo/${origin}/') && !!document.querySelector('.viewer .viewer-b') && !document.querySelector('.viewer .loading:not(.md-fig)');`, 10000);
    };
    // every request the page made, to say that nothing left the app's own server
    // an error the page caught shows as a toast (app.js): none may appear on these screens
    const noErrors = async (where) => {
      const said = await run(`return [...document.querySelectorAll('.toast')].map((t) => t.textContent).filter((t) => /error/i.test(t));`);
      if (said.length) throw new Error(where + ': ' + said.join(' / '));
    };
    const outside = () => requests.filter((u) => !u.startsWith(origin + '/') && !/^(blob|data|chrome-extension|about):/.test(u));
    // a request to the app's own server for something that is not one of its files: a route of the relay (/notices…)
    const ownRoutes = (list) => list.filter((u) => u.startsWith(origin + '/')).filter((u) => {
      const path = decodeURIComponent(new URL(u).pathname);
      const file = normalize(join(WEB, path === '/' ? 'index.html' : path));
      return !file.startsWith(WEB + sep) || !existsSync(file);
    });
    await step('Artefactos: seis pestañas caben en un teléfono de 390 px', async () => {
      await b.send('Emulation.setDeviceMetricsOverride', PHONE_390);
      await go('#view=artefactos');
      await run(`document.querySelectorAll('.toast').forEach((t) => t.remove()); return true;`);
      const tabs = await run(`return [...document.querySelectorAll('.nav .tab')].map((t) => {
        const l = t.querySelector('.tab-l'); const r = t.getBoundingClientRect();
        return { label: l.innerText.trim(), cut: l.scrollWidth > l.clientWidth + 1, w: Math.round(r.width) }; });`);
      if (tabs.length !== 6) throw new Error('pestañas: ' + tabs.length);
      if (tabs.map((t) => t.label).join('|') !== 'Esquema|Chat|Te esperan|Artefactos|Cuotas|Sesiones') throw new Error('nombres: ' + tabs.map((t) => t.label));
      const cut = tabs.filter((t) => t.cut);
      if (cut.length) throw new Error('nombre cortado: ' + cut.map((t) => t.label + ' en ' + t.w + ' px'));
    });
    await step('Artefactos: todo lo entregado, lo más reciente primero y por días', async () => {
      await until('las tarjetas', `return ${art()}.length >= 8;`);
      const days = await run(`return [...document.querySelectorAll('.af-day-t > span:first-child')].map((d) => d.textContent);`);
      if (days[0] !== 'Hoy' || days.length < 3) throw new Error('días: ' + days);
      const first = await titles();
      if (!first.includes('Vista previa de la página de reservas') || !first.includes('Plan de implementación')) throw new Error('tarjetas: ' + first);
      if (await run(`return !document.querySelector('.af-card .af-v') || !document.querySelector('.af-card .af-from.by-maestro');`)) throw new Error('falta versión u origen');
      if (!/artefactos/.test(await run(`return document.querySelector('.af-sum').textContent;`))) throw new Error('sin resumen');
      await tidy('artefactos');
      await shot('a1-artefactos-390-oscuro');
    });
    await step('Artefactos: el buscador sin acentos ni mayúsculas, y los filtros', async () => {
      await search('PLAN implementacion');
      await until('solo el plan', `const t = ${art()}.map((c) => c.querySelector('.af-title').textContent); return t.length === 1 && t[0] === 'Plan de implementación';`);
      if (!/1 de \d+ con «PLAN implementacion»/.test(await run(`return document.querySelector('.af-sum').textContent;`))) throw new Error('el resumen no dice la búsqueda');
      await tidy('artefactos con búsqueda');
      await shot('a2-artefactos-busqueda-390-oscuro');
      await search('guia_estilo');
      await until('las dos guías', `const t = ${art()}.map((c) => c.querySelector('.af-title').textContent); return t.length >= 2 && t.every((x) => /Guía de estilo/.test(x));`);
      await search('t-012');
      await until('las entregas de T-012', `return ${art()}.length >= 1 && ${art()}.every((c) => /T-012/.test(c.textContent));`);
      await run(`document.querySelector('.af-wipe').click(); return true;`);
      await click('.af-chips .chip-btn', 'Imágenes');
      await until('solo imágenes', `return ${art()}.length >= 1 && ${art()}.every((c) => c.querySelector('.af-tile.k-image'));`);
      await click('.af-chips .chip-btn', 'Del Maestro');
      await until('imágenes del Maestro', `return ${art()}.length >= 1 && ${art()}.every((c) => c.querySelector('.af-from.by-maestro'));`);
      await search('nada-que-exista');
      await until('nada coincide', `return /Nada coincide/.test(document.body.innerText);`);
      await click('.empty .btn', 'Quitar los filtros');
      await until('todo otra vez', `return ${art()}.length >= 8 && !document.querySelector('.af-q').value;`);
    });
    await step('de punta a punta: la decisión enlaza el Plan de implementación v01 y se abre', async () => {
      await go('#view=esperan');
      await until('el enlace en la decisión', `return [...document.querySelectorAll('.decision-art')].some((a) => a.textContent.trim() === 'Ver Plan de implementación v01');`);
      await tidy('Te esperan con artefacto');
      await click('.decision-art', 'Ver Plan de implementación v01');
      await viewerOf('el plan', 'A-001');
      await until('el documento con su índice', `return !!document.querySelector('.doc.has-toc .doc-body .md-h1') && document.querySelectorAll('.doc-j').length >= 6;`);
      const head = await run(`return document.querySelector('.viewer-t').textContent;`);
      if (!/Plan de implementación\s*v01/.test(head)) throw new Error('cabecera: ' + head);
      // the image the plan names is its own file, opened as a blob: never an address of the network
      await run(`document.querySelector('.md-fig').scrollIntoView({ block: 'center' }); return true;`);
      await until('la imagen del propio artefacto', `const i = document.querySelector('.md-fig img'); return !!i && i.src.startsWith('blob:') && i.complete && i.naturalWidth > 0;`);
      await run(`document.querySelector('.view').scrollTop = 0; return true;`);
      await tidy('visor del plan');
      await shot('a3-plan-arriba-390-oscuro');
    });
    await step('el visor del plan: índice plegable, tabla ancha con su scroll y código con copiar', async () => {
      await run(`document.querySelector('.doc-toc > summary').click(); return true;`);
      await until('el índice abierto', `return document.querySelector('.doc-toc').open;`);
      await run(`[...document.querySelectorAll('.doc-j')].find((j) => /Riesgos/.test(j.textContent)).click(); return true;`);
      await until('en los riesgos, con el índice plegado', `const h = [...document.querySelectorAll('.md-h')].find((x) => /Riesgos/.test(x.textContent));
        const r = h.getBoundingClientRect(); return !document.querySelector('.doc-toc').open && r.top >= 0 && r.top < innerHeight / 2;`);
      await sleep(400);
      const wide = await run(`const t = [...document.querySelectorAll('.md-table')].sort((a, b) => b.scrollWidth - a.scrollWidth)[0];
        return { inner: t.scrollWidth, box: t.clientWidth, right: t.getBoundingClientRect().right };`);
      if (!(wide.inner > wide.box) || wide.right > 391) throw new Error('la tabla ancha no tiene su propio scroll: ' + JSON.stringify(wide));
      await tidy('plan a media página');
      await run(`document.querySelector('.doc-toc > summary').click(); return true;`);
      await shot('a4-plan-media-pagina-indice-390-oscuro');
      await run(`document.querySelector('.doc-toc > summary').click(); return true;`);
      await run(`document.querySelector('.md-table:has(th:nth-child(6))').scrollIntoView({ block: 'center' }); return true;`);
      await shot('a5-tabla-ancha-390-oscuro');
      await run(`document.querySelector('.md-code').scrollIntoView({ block: 'center' }); return true;`);
      const spans = await run(`return document.querySelectorAll('.md-code [class^="hl-"]').length;`);
      if (spans < 5) throw new Error('el código no tiene colores');
      await run(`document.querySelector('.md-copy').click(); return true;`);
      await until('el botón dice qué pasó', `return /Copiado|No se pudo/.test(document.querySelector('.md-copy').textContent);`);
      await shot('a6-bloque-de-codigo-390-oscuro');
    });
    const view = `document.querySelector('.view')`;
    const atRisks = `const h = [...document.querySelectorAll('.md-h')].find((x) => /^Riesgos/.test(x.textContent));
        const r = h.getBoundingClientRect(); return r.top >= 0 && r.top < innerHeight / 2;`;
    await step('tras saltar a una sección, mover la página la suelta: una imagen tardía no la devuelve al salto', async () => {
      await run(`${view}.scrollTop = 0; [...document.querySelectorAll('.doc-j')].find((j) => /Riesgos/.test(j.textContent)).click(); return true;`);
      await until('en los riesgos', atRisks);
      // the person scrolls back up (the wheel), and then an image of the document arrives late: it stays where they are
      await sleep(500);
      await run(`document.querySelector('.doc-body').dispatchEvent(new WheelEvent('wheel', { bubbles: true, deltaY: -800 }));
        ${view}.scrollTop = 0; return true;`);
      await sleep(100);
      await run(`document.querySelector('.doc-body .md-fig img').dispatchEvent(new Event('load')); return true;`);
      await sleep(300);
      const top = await run(`return ${view}.scrollTop;`);
      if (top > 40) throw new Error('una imagen tardía devolvió la página al salto (scrollTop ' + top + ')');
    });
    await step('una imagen que llega a mitad del salto no lo lleva a otra sección', async () => {
      await go(fileHash('A-001', 'maestro/A-001/plan-implementacion.md'));
      await viewerOf('el plan', 'A-001');
      await until('el índice', `return document.querySelectorAll('.doc-j').length > 3;`);
      // its own image painted first: arriving by itself in the middle, its `load` would hide what is looked at
      await run(`document.querySelector('.doc-body .md-fig').scrollIntoView({ block: 'center' }); return true;`);
      await until('su imagen', `const i = document.querySelector('.doc-body .md-fig:not(.loading) img'); return !!i && i.complete && i.naturalWidth > 0;`);
      await sleep(300);
      const off = await run(`const v = ${view}; v.scrollTop = 0; const fig = document.querySelector('.doc-body .md-fig'); const h = [...document.querySelectorAll('.md-h')].find((x) => /^Riesgos/.test(x.textContent));
        await new Promise((r) => setTimeout(r, 200));
        [...document.querySelectorAll('.doc-j')].find((j) => /Riesgos/.test(j.textContent)).click();
        const end = Date.now() + 2000;
        while (v.scrollTop < 1000 && Date.now() < end) await new Promise((r) => requestAnimationFrame(r));
        fig.style.paddingBottom = '600px';      // what the image does when it is painted: the text under it goes down
        await new Promise((r) => setTimeout(r, 1800));
        const top = h.getBoundingClientRect().top - v.getBoundingClientRect().top; fig.style.paddingBottom = '';
        return Math.round(top);`);
      if (off < 0 || off > 120) throw new Error('la sección quedó a ' + off + ' px del borde de arriba');
    });
    await step('un enlace a una sección del mismo documento salta a ella', async () => {
      await run(`${view}.scrollTop = 0; return true;`);
      await until('el enlace a Riesgos', `return [...document.querySelectorAll('.md-jump')].some((j) => j.textContent === 'Riesgos');`);
      await run(`[...document.querySelectorAll('.md-jump')].find((j) => j.textContent === 'Riesgos').click(); return true;`);
      await until('en los riesgos por su enlace', atRisks);
    });
    await step('dibujado otra vez (sin formato y con él), el documento no pide otra vez su imagen', async () => {
      const asked = () => run(`const { demoLog } = await import('/demo.js'); return demoLog.files.filter((f) => f.endsWith('esquema-arquitectura.png')).length;`);
      const first = await asked();
      await click('.tv-tools .btn', 'Ver sin formato');
      await click('.tv-tools .btn', 'Ver con formato');
      await run(`document.querySelector('.md-fig').scrollIntoView({ block: 'center' }); return true;`);
      await until('la imagen otra vez', `const i = document.querySelector('.md-fig img'); return !!i && i.src.startsWith('blob:') && i.complete && i.naturalWidth > 0;`);
      const again = await asked();
      if (first < 1 || again !== first) throw new Error(`la imagen se pidió ${again} veces (antes ${first})`);
    });
    await step('desde el buscador se abre el mismo plan', async () => {
      await go('#view=artefactos');
      await until('las tarjetas', `return ${art()}.length >= 8;`);
      await search('implementación');
      await until('el plan', `return ${art()}.length === 1;`);
      await run(`${art()}[0].click(); return true;`);
      await viewerOf('el plan desde el buscador', 'A-001');
    });
    await step('la vista previa HTML, aislada: sin scripts, sin red, con su imagen y su código', async () => {
      const before = requests.length;
      await go(fileHash('A-002', 'maestro/A-002/preview/index.html'));
      await viewerOf('la vista previa', 'A-002');
      await until('la página dentro del marco', `const f = document.querySelector('.pv-frame'); const d = f && f.contentDocument;
        return !!d && /Reserva tu hora/.test(d.body.textContent) && f.getBoundingClientRect().height > 300;`);
      await until('su imagen, del propio artefacto', `const d = document.querySelector('.pv-frame').contentDocument; const i = d.querySelector('img[src^="blob:"]'); return !!i && i.complete && i.naturalWidth > 0;`);
      const frame = await run(`const f = document.querySelector('.pv-frame'); const d = f.contentDocument;
        return { sandbox: f.getAttribute('sandbox'), scripts: d.querySelectorAll('script').length, handlers: [...d.querySelectorAll('*')].filter((e) => [...e.attributes].some((a) => /^on/i.test(a.name))).length,
          links: [...d.querySelectorAll('[href]')].map((e) => e.getAttribute('href')).filter((h) => !h.startsWith('#')),
          srcs: [...d.querySelectorAll('[src]')].map((e) => e.getAttribute('src')),
          // its styles reach it through the CSSOM, with style-src 'none' in its own policy: a sheet and an inline style
          sheet: getComputedStyle(d.body).backgroundColor, inline: [...d.querySelectorAll('p')].some((p) => getComputedStyle(p).marginTop === '16px'),
          policy: (d.querySelector('meta[http-equiv="Content-Security-Policy"]') || {}).content || '' };`);
      if (frame.sandbox !== 'allow-same-origin') throw new Error('sandbox: ' + frame.sandbox);
      if (frame.scripts || frame.handlers || frame.links.length || !/style-src 'none'/.test(frame.policy)) throw new Error('el marco no quedó limpio: ' + JSON.stringify(frame));
      if (frame.sheet !== 'rgb(251, 250, 247)' || !frame.inline) throw new Error('la página perdió su aspecto: ' + JSON.stringify(frame));
      if (!frame.srcs.length || !frame.srcs.every((s) => s.startsWith('blob:') || s.startsWith('data:'))) throw new Error('imágenes: ' + frame.srcs);
      await sleep(600);
      const away = outside().slice(0);
      if (away.length) throw new Error('peticiones fuera del servidor: ' + away.join(', '));
      if (requests.length < before) throw new Error('registro de peticiones roto');
      // nor to the app's own server: nothing but the app's own files (a route of the relay would be a request)
      const own = ownRoutes(requests.slice(before));
      if (own.length) throw new Error('peticiones a rutas del servidor: ' + own.join(', '));
      await tidy('vista previa');
      await shot('a7-preview-html-390-oscuro');
      await click('.sw-o', 'Código');
      await until('el código de la página', `return !!document.querySelector('.sw-b .md-code') && /<script/.test(document.querySelector('.sw-b .md-code').textContent);`);
      await shot('a8-preview-codigo-390-oscuro');
      await noErrors('vista previa');
    });
    await step('la vista previa pintada otra vez no pide otra vez su imagen', async () => {
      const logo = () => run(`const { demoLog } = await import('/demo.js'); return demoLog.files.filter((f) => f.endsWith('img/logo.png')).length;`);
      const asked = await logo();
      await click('.sw-o', 'Vista');
      await until('la página otra vez, con su imagen', `const f = document.querySelector('.pv-frame'); const d = f && f.contentDocument; const i = d && d.querySelector('img[src^="blob:"]');
        return !!i && i.complete && i.naturalWidth > 0;`);
      if (await logo() !== asked) throw new Error('el logo se pidió otra vez al pintar de nuevo');
    });
    await step('la vista previa, segunda capa: lo que se colara no sale ni navega (políticas del marco y de la página)', async () => {
      // what clean would never let through, put straight into the painted frame: the policies alone must hold it
      const before = requests.length;
      await run(`const f = document.querySelector('.pv-frame'); const d = f.contentDocument;
        window.__violations = [];
        for (const where of [document, d]) where.addEventListener('securitypolicyviolation', (e) => __violations.push(e.violatedDirective + ' ' + e.blockedURI), true);
        const img = d.createElement('img'); img.src = '/health?capa2-img'; d.body.append(img);
        const box = d.createElement('div'); box.style.cssText = 'width:20px;height:20px;background-image:url(/health?capa2-css)'; d.body.append(box);
        const NS = 'http://www.w3.org/2000/svg';
        const svg = d.createElementNS(NS, 'svg'); svg.setAttribute('width', '120'); svg.setAttribute('height', '120');
        const a = d.createElementNS(NS, 'a'); a.setAttribute('id', 'capa2'); a.setAttribute('href', '#capa2');
        const set = d.createElementNS(NS, 'set'); set.setAttribute('attributeName', 'href'); set.setAttribute('to', '/notices?capa2-smil'); set.setAttribute('begin', '0s');
        const rect = d.createElementNS(NS, 'rect'); rect.setAttribute('width', '120'); rect.setAttribute('height', '120');
        a.append(set, rect); svg.append(a); d.body.prepend(svg);
        return true;`);
      await sleep(400);
      const smil = await run(`const a = document.querySelector('.pv-frame').contentDocument.getElementById('capa2'); return a.href ? a.href.animVal : '';`);
      await run(`const f = document.querySelector('.pv-frame'); window.__doc = f.contentDocument;
        f.contentDocument.getElementById('capa2').dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, view: f.contentWindow })); return true;`);
      await sleep(1200);
      const after = await run(`const f = document.querySelector('.pv-frame');
        let where = ''; try { where = f.contentWindow.location.href; } catch (e) { where = 'inaccesible: ' + e.message; }
        return { where, same: f.contentDocument === window.__doc, violations: window.__violations };`);
      await sleep(300);
      const tried = requests.slice(before).filter((u) => /capa2/.test(u));
      const left = tried.filter((u) => !blocked.has(u));
      const stopped = tried.filter((u) => blocked.get(u) === 'csp');
      if (stopped.length !== 2) throw new Error('la imagen y el fondo debían pararse por la política: ' + JSON.stringify([...blocked]));
      if (smil !== '/notices?capa2-smil') throw new Error('el SMIL de la prueba no llegó a cambiar el enlace (' + smil + '): la prueba no prueba nada');
      if (left.length) throw new Error('salieron peticiones: ' + left.join(', ') + ' · ' + JSON.stringify(after));
      // stopped by the page's frame-src, the frame is left with the browser's own error page (not readable from here):
      // what matters is that it did not load the server's route (above, and below as the server saw it)
      if (after.where.startsWith(origin)) throw new Error('el marco navegó a una ruta del servidor: ' + JSON.stringify(after));
      const reached = hits.filter((u) => /capa2/.test(u));
      if (reached.length) throw new Error('el servidor recibió: ' + reached.join(', '));
      const seen = after.violations.join(' | ');
      for (const want of ['img-src', 'frame-src']) if (!seen.includes(want)) throw new Error('falta la violación de ' + want + ': ' + seen);
      const routes = ownRoutes(requests.slice(before)).filter((u) => !blocked.has(u));
      if (routes.length) throw new Error('rutas del servidor: ' + routes);
    });
    await step('una página que nombra los métodos del documento se pinta igual', async () => {
      const got = await run(`const { paint } = await import('/preview.js');
        const f = document.createElement('iframe'); f.setAttribute('sandbox', 'allow-same-origin'); f.style.cssText = 'position:fixed;left:-9999px;width:300px;height:200px';
        document.body.append(f);
        await new Promise((r) => setTimeout(r, 50));
        try {
          await paint(f, '<style>body { background: rgb(1, 2, 3) }</style><img name="querySelectorAll" alt="a"><form name="adoptedStyleSheets"></form><img name="body" alt="b"><p style="margin-top:7px">hola</p>');
          const d = f.contentDocument;
          return { bg: getComputedStyle(d.body).backgroundColor, p: getComputedStyle(d.querySelector('p')).marginTop, names: d.querySelectorAll('[name]').length };
        } catch (e) { return { error: e.message }; } finally { f.remove(); }`);
      if (got.error || got.bg !== 'rgb(1, 2, 3)' || got.p !== '7px' || got.names) throw new Error(JSON.stringify(got));
    });
    await step('CSV como tabla, JSON plegable y las versiones de una guía', async () => {
      await go(fileHash('A-003', 'maestro/A-003/ocupacion-noviembre.csv'));
      await viewerOf('el CSV', 'A-003');
      await until('la tabla', `return document.querySelectorAll('.csv tbody tr').length >= 40 && document.querySelectorAll('.csv thead th').length >= 9;`);
      await tidy('CSV');
      await shot('a9-csv-390-oscuro');
      await go(fileHash('A-003', 'maestro/A-003/resumen.json'));
      await viewerOf('el JSON', 'A-003');
      await until('el árbol', `return document.querySelectorAll('.js-node').length >= 3;`);
      await go(fileHash('A-005', 'maestro/A-005/guia-estilo.md'));
      await viewerOf('la guía v02', 'A-005');
      await until('sus versiones', `return [...document.querySelectorAll('.viewer-vs .vchip')].map((v) => v.textContent).join(',') === 'v01,v02';`);
      await click('.viewer-vs a.vchip', 'v01');
      await viewerOf('la guía v01', 'A-004');
    });
    await step('una imagen se abre sin esperar a la lista de artefactos, y la cabecera llega con la lista', async () => {
      await go('#view=artefactos');
      await run(`const st = await import('/state.js'); const k = await import('/keys.js'); const { demoLog } = await import('/demo.js');
        await k.idbDel('artefactos:' + st.S.sid); st.keepIndex(null); demoLog.indexWaitMs = 4000; return true;`);
      const t0 = Date.now();
      await go(fileHash('A-001', 'maestro/A-001/esquema-arquitectura.png'));
      await until('la imagen, antes que la lista', `const i = document.querySelector('.viewer .zoom-img'); return !!i && i.complete && i.naturalWidth > 0;`, 3000);
      const ms = Date.now() - t0;
      const early = await run(`const st = await import('/state.js'); return !st.S.index;`);
      if (!early) throw new Error('la lista llegó antes de lo previsto: la prueba no prueba nada');
      await until('la cabecera con la lista', `return /Plan de implementación v01/.test((document.querySelector('.stage-m') || {}).textContent || '');`, 8000);
      await run(`document.querySelector('.stage-i').click(); return true;`);
      await until('la nota, en los detalles', `return /confirmes/.test((document.querySelector('dialog[open] .viewer-note') || {}).textContent || '');`);
      await run(`document.querySelector('dialog[open] [aria-label="Cerrar"]').click(); return true;`);
      await run(`const { demoLog } = await import('/demo.js'); demoLog.indexWaitMs = 0; return true;`);
      console.log(`      (la imagen, en ${ms} ms con la lista retrasada 4 s)`);
    });
    await step('un CSV más ancho que el teléfono: se dibuja una parte y lo dice', async () => {
      await go(fileHash('A-003', 'maestro/A-003/ocupacion-por-cuarto-de-hora.csv'));
      await viewerOf('el CSV ancho', 'A-003');
      await until('la tabla cortada', `return document.querySelectorAll('.csv thead th').length === 61 && document.querySelectorAll('.csv tbody tr').length === 60;`);
      const said = await run(`return [document.querySelector('.sw-b .inline-warn').textContent, document.querySelector('.csv-sum').textContent];`);
      if (!/demasiado grande/.test(said[0]) || !/60 filas · 98 columnas · se muestran las primeras 60 columnas/.test(said[1])) throw new Error('aviso: ' + said);
      await tidy('CSV ancho');
      await shot('a10-csv-con-tope-390-oscuro');
    });
    await step('Artefactos con cientos: las tarjetas van por páginas, con «Ver más»', async () => {
      await go('#view=artefactos');
      await search('');
      await until('las tarjetas', `return ${art()}.length >= 8;`);
      await run(`const st = await import('/state.js'); window.__kept = st.S.index;
        const at = Date.now() / 1000 - 3600;
        const more = Array.from({ length: 300 }, (_, k) => ({ name: 'T-9' + String(k).padStart(3, '0') + '-agente-r0.md', file: 'T-9' + String(k).padStart(3, '0') + '-agente-r0.md',
          title: 'Informe ' + k, type: 'text', bytes: 2000, at: at - k * 60, version: 0, attachment: false, origin: { kind: 'ticket', id: 'T-9' + String(k).padStart(3, '0'), title: 'Prueba de volumen ' + k } }));
        st.keepIndex({ ...st.S.index, rows: [...st.S.index.rows, ...more] }); return true;`);
      await until('una página de tarjetas', `return ${art()}.length === 60;`);
      const more = await run(`const b = document.querySelector('.af-more .btn'); return b ? b.textContent.trim() : '';`);
      if (!/^Ver más \(60 de 3\d\d\)$/.test(more)) throw new Error('botón: ' + more);
      await run(`document.querySelector('.af-more').scrollIntoView({ block: 'end' }); return true;`);
      await tidy('Artefactos con Ver más');
      await shot('a11-artefactos-ver-mas-390-oscuro');
      await run(`document.querySelector('.af-more .btn').click(); return true;`);
      await until('otra página', `return ${art()}.length === 120;`);
    });
    await step('la búsqueda espera a que pares de escribir: no dibuja con cada tecla', async () => {
      // five keys in a row: nothing is drawn while typing, once after the pause
      const drawn = await run(`const list = document.querySelector('.af-list'); const q = document.querySelector('.af-q');
        let seen = 0;
        const watch = new MutationObserver((records) => { seen += records.length; }); watch.observe(list, { childList: true, subtree: true });
        let during = 0;
        for (const text of ['v', 'vo', 'vol', 'volu', 'volumen 250']) {
          q.value = text; q.dispatchEvent(new Event('input', { bubbles: true }));
          during += watch.takeRecords().length;
          await new Promise((r) => setTimeout(r, 30));
          during += seen + watch.takeRecords().length;
          seen = 0;
        }
        await new Promise((r) => setTimeout(r, 400));
        const after = seen + watch.takeRecords().length; watch.disconnect();
        return { during, after };`);
      if (drawn.during || !drawn.after) throw new Error('dibujó mientras se escribía: ' + JSON.stringify(drawn));
      await until('lo buscado', `return ${art()}.length === 1 && /Prueba de volumen 250/.test(${art()}[0].textContent);`).catch(async (err) => {
        throw new Error(err.message + ' · ' + await run(`return document.querySelector('.af-sum').textContent + ' · ' + ${art()}.slice(0, 3).map((c) => c.textContent).join(' | ');`));
      });
      await run(`const st = await import('/state.js'); st.keepIndex(window.__kept); document.querySelector('.af-wipe').click(); return true;`);
      await until('todo otra vez', `return ${art()}.length >= 8 && ${art()}.length < 60;`);
    });
    await step('sin regresiones en las entregas de un ticket: su lista y su informe', async () => {
      await go('#view=entregas/T-012');
      await until('la lista', `return document.querySelectorAll('.deliveries .file-t, .deliveries a').length > 0;`);
      await tidy('entregas');
    });
    await step('Artefactos y visor en el escritorio, con el índice fijo al lado', async () => {
      await b.send('Emulation.setTouchEmulationEnabled', { enabled: false });
      await b.send('Emulation.setDeviceMetricsOverride', DESK);
      await go('#view=artefactos');
      await search('');
      await until('las tarjetas en rejilla', `const g = document.querySelector('.af-grid'); return !!g && getComputedStyle(g).display === 'grid' && ${art()}.length >= 8;`);
      await tidy('artefactos escritorio');
      await shot('b1-artefactos-escritorio-oscuro');
      await search('plan implementacion');
      await until('el plan', `return ${art()}.length === 1;`);
      await shot('b2-artefactos-busqueda-escritorio-oscuro');
      await go(fileHash('A-001', 'maestro/A-001/plan-implementacion.md'));
      await viewerOf('el plan', 'A-001');
      await until('el índice al lado', `const s = document.querySelector('.doc-side'), b = document.querySelector('.doc-body');
        return !!s && document.querySelector('.doc-toc').open && s.getBoundingClientRect().left > b.getBoundingClientRect().right && b.getBoundingClientRect().width > 520;`);
      await shot('b3-plan-escritorio-oscuro');
      await run(`[...document.querySelectorAll('.doc-j')].find((j) => /Riesgos/.test(j.textContent)).click(); return true;`);
      await until('el índice marca la sección leída', `return /Riesgos/.test((document.querySelector('.doc-j.on') || {}).textContent || '');`, 5000);
      await shot('b4-plan-media-pagina-escritorio-oscuro');
      await go(fileHash('A-002', 'maestro/A-002/preview/index.html'));
      await viewerOf('la vista previa', 'A-002');
      await until('la página', `const d = (document.querySelector('.pv-frame') || {}).contentDocument; return !!d && /Reserva tu hora/.test(d.body.textContent);`);
      await shot('b5-preview-html-escritorio-oscuro');
      await noErrors('escritorio');
    });
    await step('Artefactos y visor en tema claro', async () => {
      await run(`document.documentElement.dataset.theme = 'light'; return true;`);
      await go('#view=artefactos');
      await until('las tarjetas', `return ${art()}.length >= 1;`);
      await shot('c1-artefactos-busqueda-escritorio-claro');
      await go(fileHash('A-001', 'maestro/A-001/plan-implementacion.md'));
      await viewerOf('el plan', 'A-001');
      await until('el documento', `return !!document.querySelector('.doc-body .md-h1');`);
      await shot('c2-plan-escritorio-claro');
      await b.send('Emulation.setDeviceMetricsOverride', PHONE_390);
      await b.send('Emulation.setTouchEmulationEnabled', { enabled: true });
      await go('#view=artefactos');
      await run(`document.querySelector('.af-wipe') && !document.querySelector('.af-wipe').hidden && document.querySelector('.af-wipe').click(); return true;`);
      await until('las tarjetas', `return ${art()}.length >= 8;`);
      await tidy('artefactos claro');
      await shot('c3-artefactos-390-claro');
      await go(fileHash('A-001', 'maestro/A-001/plan-implementacion.md'));
      await viewerOf('el plan', 'A-001');
      await until('el documento', `return !!document.querySelector('.doc-body .md-h1');`);
      await shot('c4-plan-arriba-390-claro');
      await run(`document.querySelector('.md-code').scrollIntoView({ block: 'center' }); return true;`);
      await shot('c5-bloque-de-codigo-390-claro');
      await go(fileHash('A-002', 'maestro/A-002/preview/index.html'));
      await viewerOf('la vista previa', 'A-002');
      await until('la página', `const d = (document.querySelector('.pv-frame') || {}).contentDocument; return !!d && /Reserva tu hora/.test(d.body.textContent);`);
      await shot('c6-preview-html-390-claro');
      await noErrors('tema claro');
      await run(`document.documentElement.dataset.theme = 'dark'; return true;`);
      await b.send('Emulation.setDeviceMetricsOverride', PHONE);
      const away = outside();
      if (away.length) throw new Error('peticiones fuera del servidor: ' + away.join(', '));
    });
    await step('el tema claro no rompe ninguna pantalla', async () => {
      await run(`document.documentElement.dataset.theme = 'light'; return true;`);
      for (const view of ['esquema', 'esperan', 'ticket/T-016']) {
        await go('#view=' + view);
        await sleep(300);
        await tidy('tema claro, ' + view);
      }
    });
    // -- T-099: an artefact is one step of the history; the viewer on the whole screen; the width of a desk --------
    const LYING = { width: 915, height: 412, deviceScaleFactor: 2, mobile: true };
    const WIDE = { width: 1920, height: 1080, deviceScaleFactor: 1, mobile: false };
    const size = async (metrics) => {
      await b.send('Emulation.setDeviceMetricsOverride', metrics);
      await b.send('Emulation.setTouchEmulationEnabled', { enabled: metrics.mobile });
      await sleep(150);
    };
    const touch = (type, points) => b.send('Input.dispatchTouchEvent', { type, touchPoints: points.map(([x, y], id) => ({ x, y, id })) });
    const swipe = async (x0, x1, y) => {
      await touch('touchStart', [[x0, y]]);
      for (let k = 1; k <= 5; k++) await touch('touchMove', [[x0 + ((x1 - x0) * k) / 5, y]]);
      await touch('touchEnd', []);
    };
    const press = async (key) => {
      const code = { ArrowLeft: 37, ArrowRight: 39, Escape: 27 }[key];
      await b.send('Input.dispatchKeyEvent', { type: 'keyDown', key, code: key, windowsVirtualKeyCode: code });
      await b.send('Input.dispatchKeyEvent', { type: 'keyUp', key, code: key, windowsVirtualKeyCode: code });
    };
    const CARD = 'captura-calendario.png';
    const isUp = (file) => `return decodeURIComponent(location.hash).endsWith(${JSON.stringify(file)}) && !!document.querySelector('.viewer .viewer-b') && !document.querySelector('.viewer .loading');`;
    const imageUp = `const i = document.querySelector('.is-stage .zoom-img'); return !!i && i.complete && i.naturalWidth > 0 && i.offsetWidth > 0;`;
    /** The list moved down and the image's card touched: where the list was, and how long the history. */
    const openCard = async () => {
      await go('#view=artefactos');
      await until('las tarjetas', `return ${art()}.length >= 8;`);
      return run(`const v = document.querySelector('.view'); const c = ${art()}.find((x) => x.textContent.includes(${JSON.stringify(CARD)}));
        v.scrollTop = 160; const at = v.scrollTop; if (at < 40) throw new Error('la lista no da para bajar'); c.click(); await new Promise((r) => setTimeout(r, 60)); return { at, len: history.length };`);
    };
    const backAt = async (was, how) => {
      await until('la lista, tras ' + how, `return location.hash === '#view=artefactos' && !document.querySelector('.viewer') && ${art()}.length >= 8;`);
      const at = await run(`return document.querySelector('.view').scrollTop;`);
      if (Math.abs(at - was) > 2) throw new Error(`tras ${how} la lista quedó en ${at} y estaba en ${was}`);
    };
    const covers = () => run(`const v = document.querySelector('.viewer.is-stage').getBoundingClientRect(); const s = document.querySelector('.is-stage > .viewer-b').getBoundingClientRect();
      const m = document.querySelector('.is-stage :is(.zoom-img, .media)').getBoundingClientRect(); const over = document.elementFromPoint(innerWidth / 2, innerHeight - 4);
      return { whole: v.left === 0 && v.top === 0 && v.width === innerWidth && v.height === innerHeight, top: !!over && !!over.closest('.viewer'),
        stage: [Math.round(s.width), Math.round(s.height)], media: [Math.round(m.width), Math.round(m.height)] };`);
    await step('visor: una imagen ocupa el teléfono entero, y Volver o el atrás del sistema dejan la lista donde estaba', async () => {
      await size({ ...PHONE, height: 915 });
      for (const [how, leave] of [['Volver', `document.querySelector('.stage-x').click();`], ['atrás', 'history.back();']]) {
        const was = await openCard();
        await until('la imagen', imageUp);
        const seen = await covers();
        if (!seen.whole || !seen.top || seen.stage[0] !== 412 || seen.media[0] !== 412 || seen.stage[1] < 850) throw new Error('no ocupa la pantalla: ' + JSON.stringify(seen));
        await run(leave + ' return true;');
        await backAt(was.at, how);
      }
      await tidy('de vuelta en la lista');
    });
    await step('visor: deslizar pasa al siguiente y al anterior, y un solo atrás cierra', async () => {
      await size({ ...PHONE, height: 915 });
      const was = await openCard();
      await until('la imagen', imageUp);
      await swipe(340, 90, 450);
      await until('el vídeo, el siguiente', isUp('recorrido-reserva.webm'));
      await swipe(90, 340, 450);
      await until('la imagen otra vez', isUp(CARD));
      await until('pintada', imageUp);
      await swipe(90, 340, 450);
      await until('el anterior a la imagen', `return location.hash.startsWith('#view=archivo/') && !decodeURIComponent(location.hash).endsWith(${JSON.stringify(CARD)}) && !document.querySelector('.viewer .loading');`);
      await run(`document.querySelector('.view').scrollTop = 0; return true;`);
      const len = await run('return history.length;');
      if (len !== was.len) throw new Error(`pasar de uno a otro dejó ${len - was.len} entradas en el historial`);
      await run('history.back(); return true;');
      await backAt(was.at, 'tres pasos y un atrás');
    });
    await step('visor: pellizco y doble toque acercan, arrastrar mueve sin cambiar de imagen, y un toque deja solo la imagen', async () => {
      await size({ ...PHONE, height: 915 });
      await openCard();
      await until('la imagen', imageUp);
      const wide = () => run(`return Math.round(document.querySelector('.zoom-img').getBoundingClientRect().width);`);
      await touch('touchStart', [[180, 480], [230, 480]]);
      for (let k = 1; k <= 5; k++) await touch('touchMove', [[180 - k * 12, 480], [230 + k * 12, 480]]);
      await touch('touchEnd', []);
      const pinched = await wide();
      if (pinched < 412 * 2) throw new Error('tras el pellizco mide ' + pinched);
      await swipe(300, 120, 480);
      if (!(await run(isUp(CARD)))) throw new Error('arrastrar la imagen ampliada cambió de artefacto');
      const tap = async () => { await touch('touchStart', [[206, 480]]); await touch('touchEnd', []); };
      await sleep(350);
      await tap();
      await tap();
      await sleep(300);
      if ((await wide()) !== 412) throw new Error('el doble toque no la dejó a su tamaño: ' + (await wide()));
      await tap();
      await until('sin barra', `return document.querySelector('.viewer').classList.contains('bare') && document.querySelector('.is-stage > .viewer-b').clientHeight === innerHeight;`);
      await sleep(350);
      await tap();
      await until('con barra', `return !document.querySelector('.viewer').classList.contains('bare');`);
    });
    await step('visor: en horizontal, la imagen y el vídeo usan todo el alto, y el vídeo lleva sus controles', async () => {
      await size(LYING);
      for (const file of [CARD, 'recorrido-reserva.webm']) {
        await go(fileHash('T-012', 'T-012-adjuntos/' + file));
        await until(file, isUp(file));
        await until('medido', file === CARD ? imageUp : `return !!document.querySelector('.media');`);
        const seen = await covers();
        if (!seen.whole || seen.stage[1] !== 412 || seen.stage[0] < 850 || seen.media[1] < 405) throw new Error(file + ': ' + JSON.stringify(seen));
        await tidy(file);
      }
      if (!(await run(`return document.querySelector('.media').controls;`))) throw new Error('el vídeo no lleva controles');
    });
    await step('visor en el escritorio: flechas del teclado y de la pantalla, Escape cierra, y la ventana entera', async () => {
      await size({ ...WIDE, height: 700 });
      const was = await openCard();
      await until('la imagen', imageUp);
      const seen = await covers();
      if (!seen.whole || seen.stage[0] !== 1920 - 128) throw new Error(JSON.stringify(seen));
      await press('ArrowRight');
      await until('el siguiente', isUp('recorrido-reserva.webm'));
      await run(`document.querySelector('.stage-p').click(); return true;`);
      await until('el anterior', isUp(CARD));
      await press('ArrowLeft');
      await until('un documento', `return !!document.querySelector('.viewer:not(.is-stage) .viewer-b') && !document.querySelector('.viewer .loading');`);
      await press('ArrowRight');
      await until('la imagen de nuevo', isUp(CARD));
      await press('Escape');
      await backAt(was.at, 'Escape');
    });
    await step('a 1920x1080 la conversación usa el ancho, con una línea que se lee, y ninguna pestaña se rompe', async () => {
      await size(WIDE);
      await go('#view=conversacion');
      await until('la conversación', `return !!document.querySelector('.conv-log') && !!(await import('/demo.js')).demoLog.ev;`, 15000);
      // its own messages, enough to scroll: an earlier step leaves the conversation empty (/clear)
      await arrives('user', { text: '¿Y si dos personas piden la misma hora?' });
      for (let k = 0; k < 8; k++) await arrives('text', { text: 'La restricción única es la que manda: aunque dos peticiones lleguen a la vez, la base de datos solo deja pasar una. '.repeat(4) });
      await until('el chat', `return !!document.querySelector('.conv-log .me-b') && document.querySelectorAll('.conv-log .say p').length >= 8;`);
      const got = await run(`const c = document.querySelector('.conv').getBoundingClientRect(); const p = [...document.querySelectorAll('.say .md > p')].map((x) => x.getBoundingClientRect().width);
        const mine = [...document.querySelectorAll('.me-b')].map((x) => x.getBoundingClientRect().right);
        return { conv: Math.round(c.width), text: Math.round(Math.max(...p)), apart: Math.round(c.right - Math.max(...mine)) };`);
      // one block: the text fills it and what the person says ends at its edge
      if (got.conv > 1300 || got.text < 1100 || got.apart !== 0) throw new Error(JSON.stringify(got));
      for (const metrics of [WIDE, LYING, { ...PHONE, height: 915 }]) {
        await size(metrics);
        const gap = await run(`const v = document.querySelector('.view'); v.scrollTop = 200; await new Promise((r) => setTimeout(r, 80));
          if (v.scrollTop < 40) throw new Error('la conversación no da para bajar');
          return document.querySelector('.conv-head').getBoundingClientRect().top - v.getBoundingClientRect().top;`);
        if (gap > 0.5) throw new Error(`a ${metrics.width}, por encima de la cabecera asoma el texto (${gap} px)`);
      }
      for (const view of ['esquema', 'conversacion', 'esperan', 'artefactos', 'cuotas', 'sesiones', 'actividad', 'ticket/T-012']) {
        for (const metrics of [WIDE, LYING]) {
          await size(metrics);
          await go('#view=' + view);
          await tidy(view + ' a ' + metrics.width);
        }
      }
      await size(PHONE);
    });
    await step('abierta directamente en un artefacto (un aviso), el atrás deja la lista', async () => {
      const cold = async () => {
        await run(`location.href = ${JSON.stringify(`${origin}/index.html?demo&frio=`)} + Date.now() + ${JSON.stringify(fileHash('T-012', 'T-012-adjuntos/' + CARD))}; return true;`);
        await sleep(400);
        await until('la imagen', imageUp, 15000);
      };
      for (const [how, leave] of [['Volver', `document.querySelector('.stage-x').click();`], ['atrás', 'history.back();']]) {
        await cold();
        await run(leave + ' return true;');
        await until('la lista, tras ' + how, `return location.hash === '#view=artefactos' && ${art()}.length >= 8;`);
      }
      // loaded again on an artefact opened from the list, the step back is still there
      await openCard().catch(() => run(`${art()}.find((x) => x.textContent.includes(${JSON.stringify(CARD)})).click(); return true;`));
      await until('la imagen', imageUp);
      await run(`location.reload(); return true;`);
      await sleep(600);
      await until('la imagen, recargada', imageUp, 15000);
      await run(`document.querySelector('.stage-x').click(); return true;`);
      await until('la lista', `return location.hash === '#view=artefactos' && ${art()}.length >= 8;`);
    });
    await step('Actividad y Espacio dicen qué retiene a un ticket y desde cuándo', async () => {
      // T-021 is held in the demo: its reviewer has no seat
      const why = /Espera plaza para lanzar revisor.* · desde .*\d{2}:\d{2}/;
      // loaded again, with a demo that starts over: what the earlier steps moved is as it was
      await run(`location.href = ${JSON.stringify(base + '&flecos#view=actividad')}; return true;`);
      await sleep(900);
      await until('la vista de actividad', `return !!document.querySelector('.act-log');`, 15000);
      await run(`const { demoLog } = await import('/demo.js');
        demoLog.ev('maestro', 'user', '', { text: '[aviso de orq] T-021 sigue sin revisor.', internal: 'aviso' }); return true;`);
      await until('la tarjeta con su motivo', `return !!document.querySelector('.act-log .ctk-wait');`);
      const card = await run(`const l = document.querySelector('.act-log .ctk-wait'); l.scrollIntoView({ block: 'center' }); return l.textContent;`);
      if (!why.test(card)) throw new Error('Actividad dice «' + card + '»');
      await tidy('actividad, con un ticket retenido');
      await shot('w1-actividad-motivo');
      await go('#view=esquema');
      await click('button', 'Espacio');
      await until('la lista de cuerpos', `return [...document.querySelectorAll('.sr-only a')].some((a) => a.textContent.startsWith('T-021') && /desde/.test(a.textContent));`);
      await sleep(900);
      // a finger over the scene until it lands on T-021: its card says the same
      await until('la tarjeta de T-021', `const c = [...document.querySelectorAll('canvas')].sort((a, b) => b.clientWidth * b.clientHeight - a.clientWidth * a.clientHeight)[0];
        const box = c.getBoundingClientRect();
        const touch = (type, x, y) => c.dispatchEvent(new PointerEvent(type, { pointerId: 7, pointerType: 'touch', bubbles: true, clientX: x, clientY: y }));
        for (let y = box.top + 40; y < box.bottom - 20; y += 16) {
          for (let x = box.left + 16; x < box.right - 16; x += 16) {
            touch('pointerdown', x, y);
            touch('pointerup', x, y);
            const peek = document.querySelector('a.peek');
            if (peek && /T-021/.test(peek.textContent)) return !!peek.querySelector('.peek-w');
            const close = document.querySelector('.peek-x');
            if (close) close.click();
          }
        }
        return false;`);
      const peek = await run(`return document.querySelector('a.peek .peek-w').textContent;`);
      if (!why.test(peek)) throw new Error('Espacio dice «' + peek + '»');
      await shot('w2-espacio-motivo');
      await run(`document.querySelector('.peek-x').click(); return true;`);
      await click('button', 'Esquema');
    });
    await step('un agente que da vueltas lleva su color, y una cita recolocada dice la línea del revisor', async () => {
      await go('#view=esquema');
      await run(`const { S, emit } = await import('/state.js');
        const a = S.fleet.find((x) => x.id.startsWith('T-013-autor'));
        window.__was = a.state;
        a.state = 'DA VUELTAS';
        a.loop = { times: 6, call: 'Bash: npm test' };
        emit(['fleet']);
        return true;`);
      await until('la píldora en el esquema', `return !!document.querySelector('.pill.as-loop');`);
      const ink = await run(`const p = document.querySelector('.pill.as-loop'); p.scrollIntoView({ block: 'center' });
        const probe = (cls) => { const e = document.createElement('span'); e.className = 'pill ' + cls; document.body.append(e); const c = getComputedStyle(e).color; e.remove(); return c; };
        return [getComputedStyle(p).color, ...['as-proc', 'as-quota', 'as-silent', 'as-other', 'as-think'].map(probe)];`);
      if (ink.slice(1).includes(ink[0])) throw new Error('el color de «da vueltas» no es suyo: ' + ink.join(' '));
      await tidy('esquema, un agente da vueltas');
      await shot('w3-da-vueltas');
      await run(`const { S, emit } = await import('/state.js');
        const a = S.fleet.find((x) => x.id.startsWith('T-013-autor'));
        a.state = window.__was; a.loop = null; emit(['fleet']); return true;`);
      await go('#view=ticket/T-012');
      await until('las pestañas', `return !!document.querySelector('#tk-tab-revision');`);
      await run(`document.querySelector('#tk-tab-revision').click(); return true;`);
      await until('el hallazgo', `return !!document.querySelector('#tk-panel-revision .rv-fd');`);
      await run(`const f = document.querySelector('#tk-panel-revision .rv-fd'); f.open = true; f.scrollIntoView({ block: 'center' }); return true;`);
      await until('la línea recolocada', `return /Línea recolocada: el revisor dio la 9\\./.test(document.querySelector('#tk-panel-revision .rv-fd').innerText);`);
      await tidy('hallazgo recolocado');
      await shot('w4-linea-recolocada');
      await run(`document.querySelector('.actions .btn.more').click(); return true;`);
      await until('lo que hace aprobar', `return [...document.querySelectorAll('dialog[open] .menu-i')].some((b) => /^Aprobar.*queda esperando para integrarlo/.test(b.textContent));`);
      await shot('w5-aprobar');
      await run(`document.querySelector('dialog[open]').close(); return true;`);
    });
    // the last one: it loads the page again, with a demo that starts over
    await step('con un orq anterior, Te esperan no enseña poder pleno, Integrar todos ni Te toca, y no falla', async () => {
      await run(`location.href = ${JSON.stringify(base.replace('?demo', '?demo=antiguo') + '#view=esperan')}; return true;`);
      await sleep(600);
      await until('Te esperan', `return !!document.querySelector('[data-section="listos"]') && document.querySelectorAll('[data-section="listos"] article').length >= 3;`, 15000);
      await sleep(1500);
      const there = await run(`return ['[data-section="tetoca"]', '.pl', '.lt-all', '[data-section="lote"]', '.v-samelab'].filter((s) => document.querySelector(s));`);
      if (there.length) throw new Error('se ven: ' + there.join(', '));
      await go('#view=ticket/T-018');
      await until('el titular de siempre', `return /Listo para que lo revises/.test((document.querySelector('.vb') || {}).textContent || '');`);
      await tidy('orq anterior');
    });
  } finally {
    b.close();
    server.close();
  }
  if (failed.length) throw new Error(`${failed.length} pasos: ${failed.map((n) => '«' + n + '»').join(', ')}`);
  console.log(`Recorrido de la app: ${done} pasos bien.`);
}

main().catch((err) => {
  console.error(`Recorrido de la app: FALLA ${err.message}`);
  process.exit(1);
});
