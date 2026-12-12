// Entregas: the list of what tickets delivered, and the viewer that opens one file of a ticket or of an artefact
// the Maestro published (the same viewer for both): Markdown as a document (its contents beside it, its own
// images inside), reports with their verdict, a page isolated (preview.js), JSON as a tree, CSV as a table, code
// coloured, patches, images with zoom, GIF, video, audio; a PDF opens in another tab.

import { h, icon, clear, fmtBytes, fmtWhen, shorten } from '../dom.js';
import { S, canOrder, keepFull, ticketById } from '../state.js';
import { ticketClass } from '../labs.js';
import { markdown, codeBlock, sameAnchor } from '../md.js';
import { canIsolate, paint as paintPage } from '../preview.js';
import { resolveSibling, versionsOf, vLabel } from '../artefactos.js';
import { shapeCsv, csvSummary } from '../tabla.js';
import { ensureIndex, markSeen } from './artefactos.js';
import { ticketPill, button, sectionTitle, emptyState, toast } from '../ui.js';
import { fileRow, fileRoute, baseName } from './ticket.js';
import * as native from '../native.js';
import { route } from './esquema.js';
import { SAME_LAB_TEXT, sameLab } from '../audit.js';

const TEXT_LIMIT = 600000;
const DIFF_LINES = 4000;

// -- list ----------------------------------------------------------------

export function mount(root, ctx) {
  const box = h('div', { class: 'deliveries' });
  root.append(box);
  const asking = new Set();
  let alive = true;
  let drawn = '';

  async function load(id) {
    if (asking.has(id) || !canOrder()) return;
    asking.add(id);
    render(true);
    try {
      const res = await ctx.net.order({ op: 'ticket.get', id });
      if (res.ticket) keepFull(res.ticket);
    } catch (err) {
      toast(err.message, { kind: 'error' });
    }
    asking.delete(id);
    if (alive) render(true);
  }

  function render(force) {
    const tickets = S.tickets.filter((t) => t.files > 0).sort((a, b) => (b.updated || 0) - (a.updated || 0));
    const sig = JSON.stringify([tickets.map((t) => [t.id, t.files, t.state, S.full.has(t.id), asking.has(t.id)]), canOrder()]);
    if (!force && sig === drawn) return;
    drawn = sig;
    clear(box);
    if (!tickets.length) {
      box.append(emptyState('box', 'Todavía no hay entregas', 'Los informes, veredictos, capturas y vídeos de cada ticket aparecen aquí cuando sus agentes los entregan.'));
      return;
    }
    for (const t of tickets) {
      const full = S.full.get(t.id);
      const files = full && Array.isArray(full.files) ? full.files : null;
      box.append(h('section', { class: 'dv tk-' + ticketClass(t) },
        h('a', { class: 'dv-head', href: route('ticket', t.id) },
          h('div', { class: 'tk-top' }, h('span', { class: 'tk-id', text: t.id }), ticketPill(t), icon('chevron', 'tk-go')),
          h('h2', { class: 'dv-title', text: t.title || '' })),
        files
          ? h('div', { class: 'card rows' }, files.length ? files.map((f) => fileRow(t.id, f)) : h('p', { class: 'quiet', text: 'Sin archivos.' }))
          : asking.has(t.id)
            ? h('div', { class: 'loading' }, h('i', { class: 'spin' }), h('span', { text: 'Pidiendo la lista…' }))
            : button(t.files === 1 ? 'Ver 1 entrega' : `Ver ${t.files} entregas`, { iconName: 'box', disabled: !canOrder(), onClick: () => load(t.id), title: canOrder() ? '' : 'El ordenador no está conectado' })));
    }
    if (!canOrder()) box.prepend(h('p', { class: 'inline-warn' }, icon('warn'), 'El ordenador no está conectado: solo se abren las entregas que ya viste.'));
  }

  render(true);
  // The most recent ones open by themselves; the rest, when asked.
  for (const t of S.tickets.filter((x) => x.files > 0).sort((a, b) => (b.updated || 0) - (a.updated || 0)).slice(0, 4)) {
    if (!S.full.has(t.id)) load(t.id);
  }

  return {
    update(keys) {
      if (keys.has('tickets') || keys.has('snapshot') || keys.has('full') || keys.has('link') || keys.has('sessions')) render(false);
    },
    unmount() {
      alive = false;
    },
  };
}

// -- viewer --------------------------------------------------------------

function diffView(text) {
  const lines = text.split('\n');
  const box = h('div', { class: 'diff', role: 'region', 'aria-label': 'Parche' });
  const paint = (upTo) => {
    clear(box);
    let add = 0;
    let del = 0;
    const frag = document.createDocumentFragment();
    lines.slice(0, upTo).forEach((line) => {
      let cls = 'ctx';
      if (line.startsWith('diff ') || line.startsWith('index ') || line.startsWith('+++') || line.startsWith('---') || /^(new|deleted|rename|similarity|old mode|new mode)/.test(line)) cls = 'meta';
      else if (line.startsWith('@@')) cls = 'hunk';
      else if (line.startsWith('+')) {
        cls = 'add';
        add += 1;
      } else if (line.startsWith('-')) {
        cls = 'del';
        del += 1;
      }
      if (line.startsWith('diff ')) frag.append(h('span', { class: 'dl file', text: line.replace(/^diff --git a\/(.*?) b\/.*$/, '$1') }));
      else frag.append(h('span', { class: 'dl ' + cls, text: line || ' ' }));
    });
    box.append(h('div', { class: 'diff-sum' }, h('span', { class: 'good', text: `+${add}` }), h('span', { class: 'bad', text: `−${del}` }),
      h('span', { class: 'dimmer', text: `${Math.min(upTo, lines.length)} de ${lines.length} líneas` })), h('pre', { class: 'diff-b' }, frag));
    if (upTo < lines.length) box.append(button('Mostrar todo', { onClick: () => paint(lines.length) }));
  };
  paint(DIFF_LINES);
  return box;
}

const VERDICT_TONE = { APPROVE: 'ok', REQUEST_CHANGES: 'warn', ESCALATE: 'bad' };
const STATUS = { PASS: ['ok', 'cumple'], FAIL: ['bad', 'no cumple'], NOT_CHECKED: ['dim', 'sin comprobar'] };
const SEVERITY = { blocker: ['bad', 'bloqueante'], major: ['warn', 'importante'], minor: ['dim', 'menor'] };

/** A list whose every item is «Key: value»: the facts of a report, better as a compact table than as bullets. */
function factList(el) {
  if (el.tagName !== 'UL') return null;
  const items = [...el.children].filter((li) => li.tagName === 'LI');
  if (!items.length || items.length > 8) return null;
  const rows = items.map((li) => /^([^:\n]{2,40}):\s*([\s\S]+)$/.exec(li.textContent.trim()));
  if (rows.some((m) => !m)) return null;
  return h('dl', { class: 'rp-facts' }, rows.map((m) => [h('dt', { text: m[1] }), h('dd', { text: m[2] })]));
}

/** What a reviewer's report says in its own words, dressed as what it is: a criterion met or not, a finding. */
function dress(body) {
  for (const li of body.querySelectorAll('li')) {
    const lead = li.firstElementChild;
    const word = lead && lead.tagName === 'STRONG' && li.firstChild === lead ? lead.textContent.trim() : '';
    if (STATUS[word]) {
      const [tone, said] = STATUS[word];
      lead.replaceWith(h('span', { class: 'tag rp-st ' + tone, text: said }));
      li.classList.add('rp-crit', 'tone-' + tone);
    }
  }
  // «Arreglo propuesto: …» is what to do about a finding: set apart, as the proposal it is
  for (const para of body.querySelectorAll('p')) {
    const m = /^\s*(Arreglo propuesto|Arreglo|Propuesta)\s*:\s*/i.exec(para.textContent);
    if (!m || para.firstChild.nodeType !== 3) continue;
    para.firstChild.textContent = para.firstChild.textContent.replace(m[0], '');
    para.classList.add('rp-fix');
    para.prepend(h('b', { text: 'Propuesta' }));
  }
  for (const head of body.querySelectorAll('h3, h4')) {
    const m = /^\s*(\d+)\.\s*\[(blocker|major|minor)\]\s*(.+?)\s*(?:\((cita[^)]*)\))?\s*$/i.exec(head.textContent);
    if (!m) continue;
    const [tone, said] = SEVERITY[m[2].toLowerCase()];
    const finding = h('div', { class: 'rp-find tone-' + tone });
    head.replaceWith(finding);
    finding.append(h('div', { class: 'rp-find-h' },
      h('span', { class: 'rp-n', text: m[1] }), h('span', { class: 'tag ' + tone, text: said }),
      h('code', { class: 'rp-at', text: m[3] }),
      m[4] ? h('span', { class: 'tag ' + (/verificad/i.test(m[4]) && !/sin|no /i.test(m[4]) ? 'ok' : 'warn'), text: m[4] }) : null));
    // what belongs to it: everything up to the next finding or the end of the section
    let next = finding.nextSibling;
    while (next && !(next.nodeType === 1 && (next.matches('h3, h4, .rp-find')))) {
      const move = next;
      next = next.nextSibling;
      finding.append(move);
    }
  }
}

/**
 * A Markdown report as the phone and the web show it (boxes inside boxes wasted the width).
 * Nothing framed: the text runs the whole width. The title takes the colour of the verdict, the facts under
 * it become a compact table, each `##` section is a heading with a thin rule that folds what it holds, and a
 * strip (a column of contents on a wide screen) jumps between them and marks the one being read. A long
 * report opens with only its first section unfolded.
 */
function reportView(md, long, notIndependent = false) {
  const out = h('div', { class: 'md rp' });
  const jumps = [];
  const sections = [];
  let current = null;
  let titled = false;
  for (const el of [...md.children]) {
    if (!titled && el.classList.contains('md-h1')) {
      titled = true;
      const verdict = /\b(APPROVE|REQUEST_CHANGES|ESCALATE)\b/.exec(el.textContent);
      el.classList.add('rp-title');
      // an APPROVE of the author's own lab is not one (audit.js): the title in the tone of a warning, and said under it
      const notOne = notIndependent && verdict && verdict[1] === 'APPROVE';
      if (verdict) el.classList.add('tone-' + (notOne ? 'warn' : VERDICT_TONE[verdict[1]]));
      out.append(el);
      if (notOne) out.append(h('p', { class: 'v-samelab', role: 'note' }, icon('warn'), h('span', { text: SAME_LAB_TEXT + '.' })));
      continue;
    }
    if (!current && titled) {
      const facts = factList(el);
      if (facts) {
        out.append(facts);
        continue;
      }
    }
    if (el.classList.contains('md-h2')) {
      const n = sections.length;
      const title = el.textContent;
      const body = h('div', { class: 'rp-b' });
      const count = h('span', { class: 'rp-c' });
      current = h('details', { class: 'rp-sec', open: !long || n === 0, id: 'rp-' + n },
        h('summary', { class: 'rp-h' }, h('span', { class: 'rp-ht', text: title }), count, icon('down')), body);
      current.count = count;
      sections.push(current);
      out.append(current);
      jumps.push(h('button', { type: 'button', class: 'rp-j', text: shorten(title, 34), data: { n }, on: { click: () => {
        current = sections[n];
        sections[n].open = true;
        sections[n].scrollIntoView({ behavior: 'smooth', block: 'start' });
      } } }));
    } else if (current) {
      current.lastChild.append(el);
    } else {
      out.append(el);
    }
  }
  for (const sec of sections) {
    const body = sec.lastChild;
    dress(body);
    const items = body.querySelectorAll(':scope > ul > li, :scope > ol > li, :scope > .rp-find').length;
    if (items) sec.count.textContent = String(items);
  }
  if (sections.length < 2) return { el: out, tools: null };
  const all = h('button', { type: 'button', class: 'rp-j all', on: { click: () => {
    const open = !sections.every((d) => d.open);
    for (const d of sections) d.open = open;
    all.textContent = open ? 'Plegar todo' : 'Abrir todo';
  } }, text: long ? 'Abrir todo' : 'Plegar todo' });
  const nav = h('nav', { class: 'rp-nav', 'aria-label': 'Secciones del informe' }, all, jumps);
  // the section being read is marked in the strip
  if ('IntersectionObserver' in window) {
    const seen = new Map();
    const spy = new IntersectionObserver((entries) => {
      for (const e of entries) seen.set(e.target, e.isIntersecting);
      const at = sections.findIndex((s) => seen.get(s));
      for (const j of jumps) j.classList.toggle('on', Number(j.dataset.n) === at);
      const on = jumps[at];
      if (on && on.scrollIntoView && nav.scrollWidth > nav.clientWidth) on.scrollIntoView({ block: 'nearest', inline: 'center' });
    }, { rootMargin: '-25% 0px -60% 0px' });
    for (const sec of sections) spy.observe(sec);
  }
  return { el: out, tools: nav };
}

/** A long document's contents: the headings (up to level 3) of the rendered Markdown, to jump to each. */
function contents(md) {
  return [...md.querySelectorAll('.md-h1, .md-h2, .md-h3')].map((el) => ({ el, level: Number(/md-h(\d)/.exec(el.className)[1]), text: el.textContent.trim() }))
    .filter((x) => x.text);
}

/** How long after a jump to a section a late image above it brings the section back to the top. */
const JUMP_HOLD_MS = 4000;

/**
 * A document (a plan, a proposal): the text at a comfortable reading width and, when it is long, its contents —
 * folded at the top on a phone, fixed at the side on a wide screen — marking the section being read.
 */
function docView(md) {
  const heads = contents(md);
  const article = h('article', { class: 'doc-body' }, md);
  let jump = null;
  let mark = () => {};      // the section being read, marked in the contents (when there are)
  const jumpTo = (el, smooth) => {
    jump = { el, until: Date.now() + JUMP_HOLD_MS };
    el.scrollIntoView({ behavior: smooth ? 'smooth' : 'auto', block: 'start' });
  };
  // a link to a section of the same document (md.js `anchors`): to its heading, as the contents do
  const follow = (e) => {
    const link = e.target.closest && e.target.closest('.md-jump');
    if (!link || (e.type === 'keydown' && e.key !== 'Enter')) return;
    const found = [...md.querySelectorAll('.md-h')].find((el) => sameAnchor(link.dataset.to, el.textContent));
    if (!found) return;
    e.preventDefault();
    jumpTo(found, true);
  };
  article.addEventListener('click', follow);
  article.addEventListener('keydown', follow);
  // the person moving the page takes over: a late image no longer brings the section back (see below)
  const letGo = () => {
    jump = null;
  };
  for (const name of ['wheel', 'touchstart', 'pointerdown', 'keydown']) article.addEventListener(name, letGo, { passive: true, capture: true });
  article.addEventListener('load', () => {
    if (jump && Date.now() < jump.until && jump.el.isConnected) jump.el.scrollIntoView({ block: 'start' });
    mark();
  }, true);
  if (heads.length < 3) return h('div', { class: 'doc' }, article);
  const top = Math.min(...heads.map((x) => x.level));
  const links = heads.map((x, n) => h('button', { type: 'button', class: 'doc-j l' + (x.level - top), data: { n }, text: x.text,
    on: { click: () => {
      jumpTo(x.el, true);
      if (fold.open && matchMedia('(max-width: 1023px)').matches) fold.open = false;
    } } }));
  const fold = h('details', { class: 'doc-toc' }, h('summary', null, icon('toc'), h('span', { text: 'Índice' }),
    h('span', { class: 'doc-toc-n', text: String(heads.length) }), icon('down')), h('nav', { 'aria-label': 'Índice del documento' }, links));
  if (matchMedia('(min-width: 1024px)').matches) fold.open = true;
  const out = h('div', { class: 'doc has-toc' }, h('aside', { class: 'doc-side' }, fold), article);
  // the section being read: the last heading above the upper third, looked at once per frame while it scrolls
  // (on the view that scrolls; it lets go when the document leaves the page)
  mark = () => {
    let at = 0;
    heads.forEach((x, n) => {
      if (x.el.getBoundingClientRect().top < innerHeight * 0.3) at = n;
    });
    links.forEach((l, n) => l.classList.toggle('on', n === at));
  };
  let scroller = null;
  let queued = 0;
  const onScroll = () => {
    if (!out.isConnected) {
      scroller.removeEventListener('scroll', onScroll);
      for (const name of ['wheel', 'touchstart', 'pointerdown', 'keydown']) scroller.removeEventListener(name, letGo, true);
      return;
    }
    if (!queued) queued = requestAnimationFrame(() => {
      queued = 0;
      mark();
    });
  };
  // an image of the document above the section jumped to may arrive after the jump and push the text down: for
  // a few seconds after a jump, the jump is done again (at once), unless the person moved the page meanwhile (the
  // wheel, a touch, a click or a key anywhere on the view: letGo), and the section being read is looked at again
  requestAnimationFrame(() => {
    if (!out.isConnected) return;
    scroller = out.closest('.view') || window;
    scroller.addEventListener('scroll', onScroll, { passive: true });
    for (const name of ['wheel', 'touchstart', 'pointerdown', 'keydown']) scroller.addEventListener(name, letGo, { passive: true, capture: true });
    mark();
  });
  return out;
}

/** JSON as a tree that folds: the first two levels open, the rest closed; past NODES_MAX, the text. */
const NODES_MAX = 6000;
function jsonView(text) {
  let value;
  try {
    value = JSON.parse(text);
  } catch (err) {
    return h('div', { class: 'tv' }, h('p', { class: 'inline-warn' }, icon('warn'), 'No es JSON válido: se muestra como texto.'), codeBlock(text, 'json'));
  }
  let count = 0;
  const leaf = (v) => {
    if (v === null) return h('span', { class: 'hl-lit', text: 'null' });
    if (typeof v === 'string') return h('span', { class: 'hl-str', text: JSON.stringify(v) });
    if (typeof v === 'number') return h('span', { class: 'hl-num', text: String(v) });
    if (typeof v === 'boolean') return h('span', { class: 'hl-lit', text: String(v) });
    return h('span', { text: String(v) });
  };
  const node = (key, v, depth) => {
    count += 1;
    const label = key == null ? null : h('span', { class: 'hl-key', text: typeof key === 'number' ? String(key) : JSON.stringify(key) });
    if (v === null || typeof v !== 'object') return h('div', { class: 'js-row' }, label, label ? ': ' : '', leaf(v));
    const array = Array.isArray(v);
    const entries = array ? v.map((x, k) => [k, x]) : Object.entries(v);
    const brief = array ? `[ ${entries.length} ]` : `{ ${entries.length} }`;
    if (!entries.length) return h('div', { class: 'js-row' }, label, label ? ': ' : '', h('span', { class: 'js-brief', text: array ? '[]' : '{}' }));
    const box = h('details', { class: 'js-node', open: depth < 2 }, h('summary', null, label, label ? ': ' : '', h('span', { class: 'js-brief', text: brief })));
    const kids = h('div', { class: 'js-kids' });
    for (const [k, x] of entries) {
      if (count > NODES_MAX) {
        kids.append(h('div', { class: 'js-row dimmer', text: '… (demasiado largo: míralo como texto)' }));
        break;
      }
      kids.append(node(k, x, depth + 1));
    }
    box.append(kids);
    return box;
  };
  const tree = h('div', { class: 'js-tree', role: 'tree' }, node(null, value, 0));
  return switcher([['Árbol', 'braces', () => tree], ['Texto', 'code', () => codeBlock(JSON.stringify(value, null, 2), 'json')]]);
}

/** CSV (or TSV) as a table (tabla.js): its header fixed while scrolling, numbers to the right, a big one cut. */
function csvView(name, text) {
  const shape = shapeCsv(name, text);
  if (!shape) return codeBlock(text, '');
  const { head, rows, width, numeric } = shape;
  const table = h('div', { class: 'csv', role: 'region', 'aria-label': 'Tabla', tabIndex: 0 },
    h('table', null,
      h('thead', null, h('tr', null, h('th', { class: 'csv-n', text: '#' }), Array.from({ length: width }, (_, k) => h('th', { class: numeric[k] ? 'num' : null, text: head[k] || '' })))),
      h('tbody', null, rows.map((r, n) => h('tr', null, h('td', { class: 'csv-n', text: String(n + 1) }),
        Array.from({ length: width }, (_, k) => h('td', { class: numeric[k] ? 'num' : null, text: r[k] || '' })))))));
  const facts = h('p', { class: 'csv-sum', text: csvSummary(shape) });
  const cut = shape.more || rows.length < shape.totalRows || width < shape.totalCols;
  const warn = cut ? h('p', { class: 'inline-warn' }, icon('info'), 'Es demasiado grande para dibujarla entera: la tabla enseña el principio. El archivo completo está en «Texto».') : null;
  return switcher([['Tabla', 'table', () => h('div', null, warn, facts, table)], ['Texto', 'code', () => codeBlock(text, '')]]);
}

/** A page (a preview) painted in an isolated frame (preview.js), or its code. */
function htmlView(text, env) {
  const view = () => {
    const box = h('div', { class: 'pv' });
    if (!canIsolate()) {
      box.append(h('p', { class: 'inline-warn' }, icon('warn'), 'Esta pantalla no puede aislar la página con garantías: se muestra su código.'), codeBlock(text, 'html'));
      return box;
    }
    const frame = h('iframe', { class: 'pv-frame', title: 'Vista previa aislada', sandbox: 'allow-same-origin', referrerpolicy: 'no-referrer', loading: 'eager' });
    const note = h('p', { class: 'pv-note' }, icon('lock'), h('span', { text: 'Vista aislada: sin scripts y sin red. Los enlaces no se abren.' }));
    box.append(note, h('div', { class: 'pv-stage' }, frame));
    let done = false;
    // the frame as tall as its page: measured from the page's own box (not the frame's viewport, which would feed
    // itself), and set on the next frame, only when it changed
    let asked = 0;
    const fit = () => {
      if (asked) return;
      asked = requestAnimationFrame(() => {
        asked = 0;
        const doc = frame.contentDocument;
        if (!doc || !doc.documentElement) return;
        const tall = Math.ceil(doc.documentElement.getBoundingClientRect().height);
        const px = Math.min(20000, Math.max(220, tall)) + 'px';
        if (frame.style.height !== px) frame.style.height = px;
      });
    };
    const fill = () => {
      if (done || !frame.isConnected) return;
      done = true;
      try {
        paintPage(frame, text, { resolve: env.resolve, open: env.openUrl }).then(fit, fit);
        fit();
        // watched from the frame's own window (an observer of the app's watching another document's box reports
        // loops), and let go when the frame leaves the page
        const Watch = frame.contentWindow && frame.contentWindow.ResizeObserver;
        if (Watch) {
          const watch = new Watch(() => (frame.isConnected ? fit() : watch.disconnect()));
          watch.observe(frame.contentDocument.body);
        }
      } catch (err) {
        box.replaceChildren(h('p', { class: 'inline-warn' }, icon('warn'), 'La vista previa no se pudo aislar: se muestra su código. (' + err.message + ')'), codeBlock(text, 'html'));
      }
    };
    // the frame exists once it is in the page; it fills when its (empty) page is ready
    frame.addEventListener('load', fill);
    requestAnimationFrame(() => {
      const doc = frame.contentDocument;
      if (doc && doc.readyState === 'complete') fill();
    });
    return box;
  };
  return switcher([['Vista', 'page', view], ['Código', 'code', () => codeBlock(text, 'html')]]);
}

/** Two or more ways to see the same thing, with a segmented switch over them. */
function switcher(ways) {
  const body = h('div', { class: 'sw-b' });
  const buttons = ways.map(([label, iconName], k) => h('button', { type: 'button', class: 'sw-o' + (k === 0 ? ' on' : ''), role: 'tab',
    'aria-selected': k === 0 ? 'true' : 'false', on: { click: () => show(k) } }, icon(iconName), h('span', { text: label })));
  const show = (k) => {
    buttons.forEach((b, n) => {
      b.classList.toggle('on', n === k);
      b.setAttribute('aria-selected', n === k ? 'true' : 'false');
    });
    body.replaceChildren(ways[k][2]());
  };
  const out = h('div', { class: 'sw' }, h('div', { class: 'sw-bar', role: 'tablist' }, buttons), body);
  show(0);
  return out;
}

const CODE_EXT = /\.(py|js|mjs|cjs|ts|tsx|jsx|cs|java|kt|go|rs|c|h|cpp|css|scss|sh|ps1|sql|ya?ml|toml|ini|cfg|xml|svg|shader|glsl|hlsl|gd|rb|php|swift|dart)$/i;
const REPORT = /(^|\/)T-\d+-.+-r\d+\.md$/i;

/**
 * A text file as it reads best. `env` (optional): `{resolve(target) → name|null, openUrl(name) → Promise<blob: url>,
 * route(name) → in-app address, sameLab: the ticket's audit is not independent}` for the files of the same artefact or ticket that a document names.
 */
export function textView(name, text, env = {}) {
  const cut = text.length > TEXT_LIMIT;
  const shown = cut ? text.slice(0, TEXT_LIMIT) : text;
  const out = h('div', { class: 'tv' });
  if (cut) out.append(h('p', { class: 'inline-warn' }, icon('warn'), `El archivo es largo: se muestran los primeros ${fmtBytes(TEXT_LIMIT)}.`));
  const plain = () => h('pre', { class: 'plain', text: shown });
  const opts = {
    image: env.resolve ? (target, alt) => ownImage(target, alt, env) : null,
    link: env.resolve ? (target) => {
      const found = env.resolve(target);
      return found && env.route ? env.route(found) : null;
    } : null,
  };
  if (/\.(md|markdown)$/i.test(name)) {
    const report = REPORT.test(name);
    const formatted = () => (report ? reportView(markdown(shown, opts), shown.length > 5000, env.sameLab === true) : { el: docView(markdown(shown, { ...opts, soft: true, anchors: true })), tools: null });
    const first = formatted();
    const nav = h('div', { class: 'rp-top' }, first.tools);
    const body = h('div', { class: 'rp-body' }, first.el);
    let raw = false;
    const toggle = button('Ver sin formato', {
      kind: 'small', iconName: 'code', onClick: () => {
        raw = !raw;
        const next = raw ? null : formatted();
        body.replaceChildren(raw ? codeBlock(shown, 'markdown') : next.el);
        nav.replaceChildren(...(next && next.tools ? [next.tools] : []));
        toggle.lastChild.textContent = raw ? 'Ver con formato' : 'Ver sin formato';
      },
    });
    // a report keeps its sections in a column at the side (style.css .rp-wrap); a document brings its own index
    out.classList.add(report ? 'rp-wrap' : 'is-doc');
    out.append(nav, body, h('div', { class: 'tv-tools' }, toggle));
  } else if (/\.(html?|xhtml)$/i.test(name)) {
    out.append(htmlView(shown, env));
  } else if (/\.(diff|patch)$/i.test(name) || /^(diff --git |--- a\/|Index: )/m.test(shown.slice(0, 2000))) {
    out.append(diffView(shown));
  } else if (/\.json$/i.test(name) && !cut) {
    out.append(jsonView(shown));
  } else if (/\.(csv|tsv)$/i.test(name)) {
    out.append(csvView(name, shown));
  } else if (CODE_EXT.test(name)) {
    out.append(codeBlock(shown, /\.([a-z0-9]+)$/i.exec(name)[1]));
  } else {
    out.append(plain());
  }
  return out;
}

/** An image a document names that is a file of its own artefact or ticket: opened like any delivery, never from the
 *  network; touching it opens it whole, with zoom. */
function ownImage(target, alt, env) {
  const found = env.resolve(target);
  if (!found || !/\.(png|jpe?g|gif|webp)$/i.test(found)) return null;
  const img = h('img', { class: 'md-img', alt: alt || baseName(found), draggable: false });
  const fig = h('figure', { class: 'md-fig loading' },
    h('a', { href: env.route ? env.route(found) : '#', 'aria-label': 'Abrir la imagen ' + baseName(found) }, img),
    alt ? h('figcaption', { text: alt }) : null);
  const load = () => env.openUrl(found).then((url) => {
    if (typeof url === 'string' && url.startsWith('blob:')) img.src = url;
    fig.classList.remove('loading');
  }).catch(() => fig.replaceWith(h('span', { class: 'md-noimg', text: '[imagen: ' + (alt || baseName(found)) + ']' })));
  if ('IntersectionObserver' in window) {
    const io = new IntersectionObserver((entries) => {
      if (entries.some((e) => e.isIntersecting)) {
        io.disconnect();
        load();
      }
    }, { rootMargin: '400px 0px' });
    requestAnimationFrame(() => io.observe(fig));
  } else load();
  return fig;
}

/** An image that zooms: double tap or the buttons to zoom in, then pinch and drag. */
function zoomable(img) {
  const stage = h('div', { class: 'zoom' }, img);
  let scale = 1;
  let x = 0;
  let y = 0;
  let last = 0;
  let pinch = null;
  let drag = null;
  const points = new Map();

  function apply() {
    const maxX = Math.max(0, (img.offsetWidth * scale - stage.clientWidth) / 2 + 40);
    const maxY = Math.max(0, (img.offsetHeight * scale - stage.clientHeight) / 2 + 40);
    x = Math.max(-maxX, Math.min(maxX, x));
    y = Math.max(-maxY, Math.min(maxY, y));
    if (scale <= 1.01) {
      scale = 1;
      x = 0;
      y = 0;
    }
    img.style.transform = `translate(${x}px, ${y}px) scale(${scale})`;
    stage.classList.toggle('zoomed', scale > 1);
  }

  function zoomTo(next, cx, cy) {
    const rect = stage.getBoundingClientRect();
    const px = (cx == null ? rect.width / 2 : cx - rect.left) - rect.width / 2;
    const py = (cy == null ? rect.height / 2 : cy - rect.top) - rect.height / 2;
    const target = Math.max(1, Math.min(8, next));
    const ratio = target / scale;
    x = px - (px - x) * ratio;
    y = py - (py - y) * ratio;
    scale = target;
    apply();
  }

  stage.addEventListener('pointerdown', (e) => {
    points.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (points.size === 2) {
      const [a, b] = [...points.values()];
      pinch = { dist: Math.hypot(a.x - b.x, a.y - b.y) || 1, scale };
      drag = null;
    } else if (points.size === 1) {
      drag = { x: e.clientX, y: e.clientY, ox: x, oy: y, moved: false };
    }
    if (scale > 1) stage.setPointerCapture(e.pointerId);
  });
  stage.addEventListener('pointermove', (e) => {
    if (!points.has(e.pointerId)) return;
    points.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (pinch && points.size === 2) {
      const [a, b] = [...points.values()];
      zoomTo(pinch.scale * (Math.hypot(a.x - b.x, a.y - b.y) / pinch.dist), (a.x + b.x) / 2, (a.y + b.y) / 2);
    } else if (drag && scale > 1) {
      const dx = e.clientX - drag.x;
      const dy = e.clientY - drag.y;
      if (Math.abs(dx) + Math.abs(dy) > 6) drag.moved = true;
      x = drag.ox + dx;
      y = drag.oy + dy;
      apply();
    }
  });
  const up = (e) => {
    const was = drag;
    points.delete(e.pointerId);
    if (points.size < 2) pinch = null;
    if (points.size === 0) drag = null;
    if (e.type === 'pointerup' && was && !was.moved) {
      const now = performance.now();
      if (now - last < 320) {
        zoomTo(scale > 1 ? 1 : 2.5, e.clientX, e.clientY);
        last = 0;
      } else {
        last = now;
      }
    }
  };
  stage.addEventListener('pointerup', up);
  stage.addEventListener('pointercancel', up);
  stage.addEventListener('wheel', (e) => {
    e.preventDefault();
    zoomTo(scale * (e.deltaY < 0 ? 1.2 : 1 / 1.2), e.clientX, e.clientY);
  }, { passive: false });

  const tools = h('div', { class: 'zoom-tools' },
    h('button', { type: 'button', class: 'icon-btn', 'aria-label': 'Alejar', on: { click: () => zoomTo(scale / 1.6) } }, h('span', { class: 'glyph', text: '−' })),
    h('button', { type: 'button', class: 'icon-btn', 'aria-label': 'Tamaño ajustado', on: { click: () => zoomTo(1) } }, h('span', { class: 'glyph small', text: '1:1' })),
    h('button', { type: 'button', class: 'icon-btn', 'aria-label': 'Acercar', on: { click: () => zoomTo(scale * 1.6) } }, h('span', { class: 'glyph', text: '+' })));
  return h('div', { class: 'zoom-wrap' }, stage, tools, h('p', { class: 'zoom-hint', text: 'Doble toque para acercar; después, pellizca y arrastra.' }));
}

const ARTIFACT_RE = /^A-\d{3,}$/;
/** The files that name others of their own origin (images, links): only they wait for the list of them. */
const NAMES_OTHERS = /\.(md|markdown|html?|xhtml)$/i;
/** At most this many different images of its own a document asks the computer for; the rest stay as their name. */
const IMAGES_MAX = 40;

export function mountViewer(root, ctx, params) {
  const origin = params[0] || '';
  const name = params[1] || '';
  const artefact = ARTIFACT_RE.test(origin);
  const title = baseName(name);
  const box = h('div', { class: 'viewer' + (artefact ? ' is-artefact' : '') });
  root.append(box);
  ctx.setTitle(title, '');
  let alive = true;

  /** The files of the same origin, as the index or the ticket names them: what a document may show of its own. */
  function names() {
    if (artefact) return S.index && S.index.sid === S.sid ? S.index.rows.filter((r) => r.origin && r.origin.id === origin).map((r) => r.name) : [];
    const full = S.full.get(origin);
    return full && Array.isArray(full.files) ? full.files.map((f) => f.name) : [];
  }

  function row() {
    return S.index && S.index.sid === S.sid ? S.index.rows.find((r) => r.origin && r.origin.id === origin && r.name === name) || null : null;
  }

  /** The publication's main row: the one that carries its note (protocol §5). */
  function mainRow() {
    return S.index && S.index.sid === S.sid ? S.index.rows.find((r) => r.origin && r.origin.id === origin && r.origin.main) || null : null;
  }

  function siblings() {
    let files;
    if (artefact) files = S.index && S.index.sid === S.sid ? S.index.rows.filter((r) => r.origin && r.origin.id === origin) : [];
    else {
      const full = S.full.get(origin);
      files = full && Array.isArray(full.files) ? full.files : [];
    }
    const at = files.findIndex((f) => f.name === name);
    const link = (file, label, iconName, before) => (file
      ? h('a', { class: 'btn small', href: fileRoute(origin, file.name), 'aria-label': `${label}: ${baseName(file.name)}` },
        before ? icon(iconName) : null, h('span', { text: shorten(baseName(file.name), 22) }), before ? null : icon(iconName))
      : h('span'));
    if (at === -1 || files.length < 2) return null;
    return h('nav', { class: 'viewer-nav', 'aria-label': artefact ? 'Otros archivos del artefacto' : 'Otras entregas del ticket' },
      link(files[at - 1], 'Anterior', 'back', true),
      h('span', { class: 'dimmer', text: `${at + 1} de ${files.length}` }), link(files[at + 1], 'Siguiente', 'chevron', false));
  }

  function versions(r) {
    if (!r || !S.index) return null;
    const list = versionsOf(S.index.rows, r.origin.title);
    if (list.length < 2) return null;
    return h('nav', { class: 'viewer-vs', 'aria-label': 'Versiones' }, h('span', { class: 'dimmer', text: 'Versiones' }),
      list.map((v) => (v.id === origin
        ? h('span', { class: 'vchip on', 'aria-current': 'page', text: vLabel(v.version) })
        : h('a', { class: 'vchip', href: fileRoute(v.id, v.name), text: vLabel(v.version) }))));
  }

  function headBar(info) {
    if (artefact) {
      const r = row();
      const byPerson = r && r.origin.by === 'humano';
      const facts = [r ? (byPerson ? 'publicado por ti' : 'del Maestro') : '', r ? fmtWhen(r.at) : '', info ? fmtBytes(info.bytes) : ''].filter(Boolean).join(' · ');
      const out = h('div', { class: 'viewer-head' },
        h('div', { class: 'viewer-h' },
          h('a', { class: 'chip link', href: '#view=artefactos' }, icon('sheets'), origin, icon('chevron')),
          h('span', { class: 'viewer-m', text: facts })),
        r ? h('h1', { class: 'viewer-t' }, h('span', { text: r.origin.title }), h('span', { class: 'af-v', text: vLabel(r.version) }),
          r.origin.main ? null : h('span', { class: 'viewer-f', text: baseName(name) })) : null,
        r && (mainRow() || r).origin.note ? h('p', { class: 'viewer-note' }, icon('spark'), h('span', { text: (mainRow() || r).origin.note })) : null,
        versions(r));
      if (r) ctx.setTitle(r.origin.title + ' ' + vLabel(r.version), '');
      return out;
    }
    const t = ticketById(origin);
    return h('div', { class: 'viewer-h' },
      h('a', { class: 'chip link', href: route('ticket', origin) }, origin, icon('chevron')),
      h('span', { class: 'viewer-m', text: [t ? shorten(t.title, 40) : '', info ? fmtBytes(info.bytes) : ''].filter(Boolean).join(' · ') }));
  }

  /** What a document needs to show the files of its own origin: the list of them, if it can be had soon. */
  async function ready() {
    if (artefact) {
      if (!names().length) await Promise.race([ensureIndex(ctx), new Promise((r) => setTimeout(r, 6000))]).catch(() => {});
    } else if (!S.full.has(origin) && canOrder()) {
      await Promise.race([ctx.net.order({ op: 'ticket.get', id: origin }).then((res) => res.ticket && keepFull(res.ticket)),
        new Promise((r) => setTimeout(r, 6000))]).catch(() => {});
    }
  }

  // an image a document names is asked for once while it is open (redrawn, named twice, painted again: the same
  // answer), and only so many different ones (a document of thousands of images does not ask for thousands)
  const images = new Map();
  const env = {
    resolve: (target) => resolveSibling(name, target, names()),
    openUrl: (file) => {
      if (!images.has(file)) {
        if (images.size >= IMAGES_MAX) return Promise.reject(new Error('demasiadas imágenes en un documento'));
        const asked = ctx.net.file(origin, file).then((got) => (got.kind === 'image' ? got.url : null));
        asked.catch(() => images.delete(file));
        images.set(file, asked);
      }
      return images.get(file);
    },
    route: (file) => fileRoute(origin, file),
    get sameLab() {
      return !artefact && (sameLab(ticketById(origin)) || sameLab(S.full.get(origin)));
    },
  };

  let head = null;
  let shownInfo = null;

  async function load() {
    head = headBar(null);
    clear(box).append(head, h('div', { class: 'loading tall' }, h('i', { class: 'spin' }),
      h('span', { text: 'Pidiendo el archivo al ordenador…' })));
    let info;
    let keep = null;
    try {
      // a document waits (a little) for the list of its own files; an image, a video or a PDF does not need it,
      // and the header fills in when the list arrives (update)
      if (NAMES_OTHERS.test(name)) await ready();
      else ready().catch(() => {});
      if (!alive) return;
      info = await ctx.net.file(origin, name);
      // inside the app there is no browser download: the opened file goes to the phone's downloads folder
      keep = (label) => button(label, { kind: 'primary', iconName: 'download', onClick: async () => {
        try {
          await info.save();
        } catch (err) {
          toast(err.message, { kind: 'error' });
        }
      } });
    } catch (err) {
      if (!alive) return;
      clear(box).append(headBar(null), emptyState('warn', 'No se pudo abrir', err.message, button('Reintentar', { iconName: 'refresh', onClick: load })));
      return;
    }
    if (!alive) return;
    markSeen(origin, name);
    const body = h('div', { class: 'viewer-b kind-' + info.kind });
    shownInfo = info;
    head = headBar(info);
    clear(box).append(head, body);
    const nav = siblings();
    if (nav) box.append(nav);

    if (info.kind === 'image') {
      const img = h('img', { class: 'zoom-img', src: info.url, alt: title, draggable: false });
      img.addEventListener('error', () => body.replaceChildren(emptyState('warn', 'La imagen no cargó', 'El relé ya no la tiene, o la sesión caducó.', button('Reintentar', { iconName: 'refresh', onClick: load }))));
      body.append(zoomable(img));
    } else if (info.kind === 'video') {
      body.append(h('video', { class: 'media', src: info.url, controls: true, playsInline: true, preload: 'metadata' }));
    } else if (info.kind === 'audio') {
      body.append(h('div', { class: 'card pad audio' }, icon('audio'), h('b', { text: title }), h('audio', { class: 'media-a', src: info.url, controls: true, preload: 'metadata' })));
    } else if (info.kind === 'pdf') {
      body.append(native.present
        ? emptyState('file', title, 'Se guarda en Descargas y se abre con el visor del teléfono.', keep('Guardar y abrir'))
        : emptyState('file', title, 'Los PDF se abren en otra pestaña, con el visor del navegador.',
          h('a', { class: 'btn primary', href: info.url, target: '_blank', rel: 'noopener noreferrer' }, icon('external'), h('span', { text: 'Abrir el PDF' }))));
    } else if (info.kind === 'text') {
      body.append(h('div', { class: 'loading' }, h('i', { class: 'spin' }), h('span', { text: 'Leyendo…' })));
      try {
        const text = await info.text();
        if (alive) body.replaceChildren(textView(info.name || name, text, env));
      } catch (err) {
        if (alive) body.replaceChildren(emptyState('warn', 'No se pudo leer', err.message, button('Reintentar', { iconName: 'refresh', onClick: load })));
      }
    } else {
      body.append(emptyState('file', title, `Este tipo de archivo no se enseña aquí (${fmtBytes(info.bytes)}). Puedes descargarlo.`,
        native.present ? keep('Guardar en Descargas')
          : h('a', { class: 'btn primary', href: info.url, download: title }, icon('download'), h('span', { text: 'Descargar' }))));
    }
  }

  load();

  return {
    update(changed) {
      if (changed.has('index') && artefact && alive && head && head.isConnected) {
        const next = headBar(shownInfo);
        head.replaceWith(next);
        head = next;
      }
      if (changed.has('index') && artefact && alive && !box.querySelector('.viewer-nav')) {
        const nav = siblings();
        if (nav && box.querySelector('.viewer-b')) box.append(nav);
      }
    },
    unmount() {
      alive = false;
      for (const media of box.querySelectorAll('video, audio')) media.pause();
    },
  };
}
