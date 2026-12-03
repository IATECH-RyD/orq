// Entregas: the list of what tickets delivered, and the viewer that opens one file: Markdown and
// text rendered, patches coloured, images with zoom, GIF, video, audio; a PDF opens in another tab.

import { h, icon, clear, fmtBytes, shorten } from '../dom.js';
import { S, canOrder, keepFull, ticketById } from '../state.js';
import { ticketClass } from '../labs.js';
import { markdown } from '../md.js';
import { ticketPill, button, sectionTitle, emptyState, toast } from '../ui.js';
import { fileRow, fileRoute, baseName } from './ticket.js';
import * as native from '../native.js';
import { route } from './esquema.js';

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
function reportView(md, long) {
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
      if (verdict) el.classList.add('tone-' + VERDICT_TONE[verdict[1]]);
      out.append(el);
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

export function textView(name, text) {
  const cut = text.length > TEXT_LIMIT;
  const shown = cut ? text.slice(0, TEXT_LIMIT) : text;
  const out = h('div', { class: 'tv' });
  if (cut) out.append(h('p', { class: 'inline-warn' }, icon('warn'), `El archivo es largo: se muestran los primeros ${fmtBytes(TEXT_LIMIT)}.`));
  const plain = () => h('pre', { class: 'plain', text: shown });
  if (/\.(md|markdown)$/i.test(name)) {
    const formatted = () => reportView(markdown(shown), shown.length > 5000);
    const first = formatted();
    const nav = h('div', { class: 'rp-top' }, first.tools);
    const body = h('div', { class: 'rp-body' }, first.el);
    let raw = false;
    const toggle = button('Ver sin formato', {
      kind: 'small', onClick: () => {
        raw = !raw;
        const next = raw ? null : formatted();
        body.replaceChildren(raw ? plain() : next.el);
        nav.replaceChildren(...(next && next.tools ? [next.tools] : []));
        toggle.lastChild.textContent = raw ? 'Ver con formato' : 'Ver sin formato';
      },
    });
    out.classList.add('rp-wrap');
    out.append(nav, body, h('div', { class: 'tv-tools' }, toggle));
  } else if (/\.(diff|patch)$/i.test(name) || /^(diff --git |--- a\/|Index: )/m.test(shown.slice(0, 2000))) {
    out.append(diffView(shown));
  } else if (/\.json$/i.test(name) && shown.length < 300000 && !cut) {
    let pretty = shown;
    try {
      pretty = JSON.stringify(JSON.parse(shown), null, 2);
    } catch { /* shown as it came */ }
    out.append(h('pre', { class: 'plain', text: pretty }));
  } else {
    out.append(plain());
  }
  return out;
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

export function mountViewer(root, ctx, params) {
  const ticketId = params[0] || '';
  const name = params[1] || '';
  const title = baseName(name);
  const box = h('div', { class: 'viewer' });
  root.append(box);
  ctx.setTitle(title, '');
  let alive = true;

  function siblings() {
    const full = S.full.get(ticketId);
    const files = full && Array.isArray(full.files) ? full.files : [];
    const at = files.findIndex((f) => f.name === name);
    const link = (file, label, iconName, before) => (file
      ? h('a', { class: 'btn small', href: fileRoute(ticketId, file.name), 'aria-label': `${label}: ${baseName(file.name)}` },
        before ? icon(iconName) : null, h('span', { text: shorten(baseName(file.name), 22) }), before ? null : icon(iconName))
      : h('span'));
    if (at === -1 || files.length < 2) return null;
    return h('nav', { class: 'viewer-nav', 'aria-label': 'Otras entregas del ticket' }, link(files[at - 1], 'Anterior', 'back', true),
      h('span', { class: 'dimmer', text: `${at + 1} de ${files.length}` }), link(files[at + 1], 'Siguiente', 'chevron', false));
  }

  function headBar(info) {
    const t = ticketById(ticketId);
    return h('div', { class: 'viewer-h' },
      h('a', { class: 'chip link', href: route('ticket', ticketId) }, ticketId, icon('chevron')),
      h('span', { class: 'viewer-m', text: [t ? shorten(t.title, 40) : '', info ? fmtBytes(info.bytes) : ''].filter(Boolean).join(' · ') }));
  }

  async function load() {
    clear(box).append(headBar(null), h('div', { class: 'loading tall' }, h('i', { class: 'spin' }),
      h('span', { text: 'Pidiendo el archivo al ordenador…' })));
    let info;
    let keep = null;
    try {
      info = await ctx.net.file(ticketId, name);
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
    const body = h('div', { class: 'viewer-b kind-' + info.kind });
    clear(box).append(headBar(info), body);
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
        if (alive) body.replaceChildren(textView(info.name || name, text));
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
  // The neighbours come from the whole ticket: ask for it if this screen was opened directly.
  if (!S.full.has(ticketId) && canOrder()) {
    ctx.net.order({ op: 'ticket.get', id: ticketId }).then((res) => {
      if (res.ticket) keepFull(res.ticket);
      if (alive && !box.querySelector('.viewer-nav')) {
        const nav = siblings();
        if (nav && box.querySelector('.viewer-b')) box.append(nav);
      }
    }).catch(() => {});
  }

  return {
    update() {},
    unmount() {
      alive = false;
      for (const media of box.querySelectorAll('video, audio')) media.pause();
    },
  };
}
