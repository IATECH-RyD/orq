// `?demo&selftest`: known-answer checks of the pairing derivation and the order signature (the
// expected values were computed with Python's hmac and hashlib from the protocol's formulas), and
// of the Markdown renderer never producing anything that runs or loads.

import { h, plainWords } from './dom.js';
import * as keys from './keys.js';
import { markdown } from './md.js';

// S = bytes 0..31
const SECRET = 'AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8';
const AUTH = 'sgmDnTzCTu7K5Yp4noMWifduMPjN6lABMXFfTbWyxZ0';
const AUTH_SHA256 = '49ed43aced11b74d2f0caabe435c729bce2a1d37ef707187cdab26d323db1403';
const SID = '9f2c41aa07b3-5e1d0c77';
const DEV = 'a1b2c3d4e5f6';
const N = 1764300123456;
const BODY = '{"op":"say","text":"hola, Maestro: ¿cómo va T-012?"}';
const SIG = '1a265bde2ee0f3eeb967e83622e279eac66ebf93c3ca7693671e3c7d3c37cb62';

const HOSTILE = [
  '<script>window.__pwned = 1</script>',
  '<img src=x onerror="window.__pwned = 1">',
  '[pulsa](javascript:window.__pwned=1)',
  '[datos](data:text/html,<script>window.__pwned=1</script>)',
  '![foto](https://example.invalid/a.png)',
  '<https://example.invalid/ok> y http://example.invalid/bien.',
  '**negrita con `código` y _cursiva_** ~~tachado~~',
  '| a | b |\n|---|---|\n| <b>x</b> | [y](vbscript:z) |',
  '- [x] hecha\n- [ ] pendiente\n  1. anidada\n\n> cita\n\n```html\n<iframe src="//example.invalid"></iframe>\n```',
].join('\n\n');

export async function run() {
  const results = [];
  const check = (name, ok, detail = '') => results.push({ name, ok: !!ok, detail });

  try {
    const parsed = keys.parsePairing(`#pair=${DEV}.${SECRET}`);
    check('lee #pair=<D>.<S>', parsed && parsed.dev === DEV && parsed.secret.length === 32);
    const { auth, key } = await keys.derive(parsed.secret);
    check('A = HMAC-SHA256(S, "orq-rc-1 relay") en base64url', auth === AUTH, auth);
    const digest = keys.hex(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(auth)));
    check('SHA-256(A) sobre sus 43 caracteres', digest === AUTH_SHA256, digest);
    check('K no es extraíble', key.extractable === false && key.usages.join() === 'sign');
    const sig = await keys.sign(key, SID, DEV, N, BODY);
    check('firma de una orden (hex de HMAC-SHA256 con K)', sig === SIG, sig);
    const other = await keys.sign(key, SID, DEV, N + 1, BODY);
    check('otro n da otra firma', other !== SIG);
    let threw = false;
    try {
      keys.parsePairing('#pair=zz.abc');
    } catch {
      threw = true;
    }
    check('rechaza un código mal formado', threw);
  } catch (err) {
    check('criptografía disponible', false, String(err && err.message));
  }

  try {
    delete window.__pwned;
    const dom = markdown(HOSTILE);
    document.body.append(dom);      // attached, so anything that could load or run would
    await new Promise((resolve) => setTimeout(resolve, 150));
    const links = [...dom.querySelectorAll('a')];
    check('Markdown: sin script, img, iframe ni atributos on*', !dom.querySelector('script, img, iframe, object, embed, style, link')
      && ![...dom.querySelectorAll('*')].some((el) => [...el.attributes].some((a) => /^on/i.test(a.name))));
    check('Markdown: los enlaces solo salen por http(s)', links.length > 0 && links.every((a) => /^https?:$/.test(new URL(a.href).protocol)), links.map((a) => a.getAttribute('href')).join(' '));
    check('Markdown: enlaces con noopener y pestaña nueva', links.every((a) => a.target === '_blank' && /noopener/.test(a.rel) && /noreferrer/.test(a.rel)));
    check('Markdown: nada se ejecutó', window.__pwned === undefined);
    check('Markdown: tabla, lista, cita y código', !!dom.querySelector('table') && !!dom.querySelector('li.md-task') && !!dom.querySelector('blockquote') && !!dom.querySelector('pre code') && !!dom.querySelector('strong code'));
    dom.remove();
  } catch (err) {
    check('Markdown', false, String(err && err.message));
  }

  const plain = plainWords('# Hay\n> 2: `calc.py` y `test_calc.py`, _no_ **más** __nada__.');
  check('Texto plano: quita las marcas y deja el _ de los nombres', plain === 'Hay 2: calc.py y test_calc.py, no más nada.', plain);

  const passed = results.filter((r) => r.ok).length;
  for (const r of results) console[r.ok ? 'log' : 'error'](`[selftest] ${r.ok ? 'pass' : 'FAIL'} ${r.name}${r.detail && !r.ok ? ' -> ' + r.detail : ''}`);
  console.log(`[selftest] ${passed}/${results.length}`);
  document.body.append(h('div', { class: 'selftest', id: 'selftest', data: { passed: String(passed), total: String(results.length) } },
    h('h2', { text: `Autocomprobación: ${passed} de ${results.length}` }),
    h('ul', null, results.map((r) => h('li', null, h('b', { class: r.ok ? 'pass' : 'fail', text: r.ok ? 'pasa' : 'FALLA' }), h('span', { text: r.name + (r.ok || !r.detail ? '' : ' → ' + r.detail) }))))));
  return results;
}
