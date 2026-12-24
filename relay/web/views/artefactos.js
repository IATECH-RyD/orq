// Artefactos: everything left for the person to read or look at, in one place. What tickets delivered
// (reports, verdicts, screenshots, videos, attachments) and what the Maestro published (`orq artefacto add`),
// from one index the PC sends (`artifact.list`, protocol §5), kept on this phone for when the PC is off.
//
// A search that filters as it is typed (file name, title, ticket id and title; no accents, no case), filters by
// origin and by kind, and cards grouped by day, the most recent first: the question here is «what was left for me
// lately», and where it comes from is on every card and in its filter (a ticket's own list is its Entregas tab).

import { h, icon, clear, fmtBytes, fmtClock, shorten, setText } from '../dom.js';
import { S, canOrder, keepIndex } from '../state.js';
import * as keys from '../keys.js';
import { filterRows, cards, byDay, KINDS, ORIGINS, kindOf, formatOf, isNew, seenKey, vLabel } from '../artefactos.js';
import { emptyState, button, toast } from '../ui.js';
import { fileRoute, baseName } from './ticket.js';

/** What the search and the filters were, kept while the app is open: going back finds them as they were. */
const memo = { query: '', origin: 'all', kind: 'all', limit: 0 };
/** The search waits this long after the last key before it draws again (typing fast draws once). */
const SEARCH_WAIT_MS = 150;
/** The cards drawn at a time: past them, «Ver más» draws as many again. */
export const CARDS_PAGE = 60;

/** The files the list shows with its search and filters as they are: what the viewer goes through, one by one. */
export const listed = () => (S.index && S.index.sid === S.sid ? filterRows(S.index.rows, memo) : []);

// -- the index, kept --------------------------------------------------------------------------------------------

const indexKey = (sid) => 'artefactos:' + sid;
let asking = null;

/** The index as this phone has it: in memory, or kept from the last time (then `cached`). */
export async function cachedIndex() {
  if (S.index && S.index.sid === S.sid) return S.index;
  if (!S.sid) return null;
  try {
    const kept = await keys.idbGet(indexKey(S.sid));
    if (kept && Array.isArray(kept.rows) && !(S.index && S.index.sid === S.sid)) keepIndex({ ...kept, sid: S.sid, cached: true });
  } catch { /* nothing kept */ }
  return S.index && S.index.sid === S.sid ? S.index : null;
}

/** Ask the PC for the whole index (once at a time) and keep it. Rejects as the order does. */
export function refreshIndex(ctx) {
  if (asking) return asking;
  const sid = S.sid;
  asking = (async () => {
    try {
      const got = await ctx.net.artifacts();
      if (S.sid !== sid) return S.index;
      const index = { ...got, sid, at: Date.now() / 1000, cached: false };
      keepIndex(index);
      keys.idbSet(indexKey(sid), { rows: index.rows, total: index.total, capped: index.capped, mark: index.mark, at: index.at }).catch(() => {});
      return S.index;
    } finally {
      asking = null;
    }
  })();
  return asking;
}

/** The index, asking the PC for it if this phone has none and the PC is there. */
export async function ensureIndex(ctx) {
  const had = await cachedIndex();
  if (had && !had.cached) return had;
  if (canOrder() && ctx.net && ctx.net.artifacts) {
    try {
      return await refreshIndex(ctx);
    } catch { /* what was kept, if anything */ }
  }
  return had;
}

/** Whether the PC's mark says the index changed since it was received. */
const stale = () => !S.index || S.index.cached || (S.artifactsMark && JSON.stringify(S.artifactsMark) !== JSON.stringify(S.index.mark || null));

// -- what this device opened ------------------------------------------------------------------------------------

const seenStoreKey = () => 'orq.vistos.' + S.sid;

function readSeen() {
  try {
    const raw = JSON.parse(localStorage.getItem(seenStoreKey()) || 'null');
    if (raw && Array.isArray(raw.keys)) return { since: Number(raw.since) || 0, keys: new Set(raw.keys) };
  } catch { /* nothing kept */ }
  return { since: 0, keys: new Set() };
}

function writeSeen(seen) {
  try {
    localStorage.setItem(seenStoreKey(), JSON.stringify({ since: seen.since, keys: [...seen.keys].slice(-3000) }));
  } catch { /* private mode: «nuevo» lasts until the app closes */ }
}

/** The viewer opened this file: it is no longer «nuevo» on this device. */
export function markSeen(origin, name) {
  if (!S.sid) return;
  const seen = readSeen();
  if (!seen.since) seen.since = Date.now() / 1000;
  seen.keys.delete(seenKey(origin, name));
  seen.keys.add(seenKey(origin, name));
  writeSeen(seen);
}

// -- cards --------------------------------------------------------------------------------------------------------

const FORMAT = {
  markdown: ['text', 'MD'], html: ['page', 'HTML'], json: ['braces', 'JSON'], csv: ['table', 'CSV'], diff: ['diff', 'DIFF'],
  text: ['text', 'TXT'], pdf: ['file', 'PDF'], image: ['image', ''], video: ['video', ''], audio: ['audio', ''], other: ['file', ''],
};

function extension(row) {
  const m = /\.([A-Za-z0-9]{1,5})$/.exec(row.file || row.name || '');
  return m ? m[1].toUpperCase() : '';
}

/** The icon of a file's kind, with its format written under it (MD, HTML, PNG…). */
export function kindTile(row, cls = 'af-tile') {
  const format = formatOf(row);
  const [iconName, label] = FORMAT[format] || FORMAT.other;
  return h('span', { class: cls + ' k-' + kindOf(row) + ' f-' + format, 'aria-hidden': 'true' },
    icon(iconName), h('span', { class: 'af-ext', text: label || extension(row) }));
}

function originChip(origin) {
  if (origin.kind === 'maestro') {
    return h('span', { class: 'af-from by-maestro' }, icon('spark'), h('span', { text: origin.by === 'humano' ? 'Tú' : 'Maestro' }));
  }
  return h('span', { class: 'af-from' }, h('b', { text: origin.id }), h('span', { text: shorten(origin.title || '', 40) }));
}

function card(c, seen) {
  const row = c.lead;
  const maestro = c.origin.kind === 'maestro';
  const title = maestro ? c.origin.title : row.title || row.file;
  const fresh = [c.lead, ...c.rest].some((r) => isNew(r, seen.keys, seen.since));
  const size = [c.lead, ...c.rest].reduce((n, r) => n + (Number(r.bytes) || 0), 0);
  const facts = [fmtClock(c.at), fmtBytes(size)].filter(Boolean).join(' · ');
  return h('a', { class: 'af-card' + (maestro ? ' is-maestro' : '') + (fresh ? ' is-new' : ''), href: fileRoute(c.origin.id, row.name),
    'aria-label': [title, maestro ? vLabel(row.version) : '', fresh ? 'nuevo' : ''].filter(Boolean).join(', ') },
  kindTile(row),
  h('span', { class: 'af-body' },
    h('span', { class: 'af-top' },
      h('b', { class: 'af-title', text: title }),
      maestro ? h('span', { class: 'af-v', text: vLabel(row.version) }) : null,
      fresh ? h('span', { class: 'af-new', text: 'nuevo' }) : null),
    title !== row.file ? h('span', { class: 'af-file', text: row.file }) : null,
    maestro && c.origin.note ? h('span', { class: 'af-note', text: c.origin.note }) : null,
    c.rest.length ? h('span', { class: 'af-rest' }, icon('link'),
      h('span', { text: c.rest.slice(0, 3).map((r) => r.file).join(', ') + (c.rest.length > 3 ? ` y ${c.rest.length - 3} más` : '') })) : null,
    h('span', { class: 'af-meta' }, originChip(c.origin), h('span', { class: 'af-facts', text: facts }))),
  icon('chevron', 'af-go'));
}

function chips(list, value, label, pick) {
  return h('div', { class: 'af-chips', role: 'radiogroup', 'aria-label': label },
    list.map(([key, text]) => h('button', { type: 'button', class: 'chip-btn' + (key === value ? ' on' : ''), role: 'radio',
      'aria-checked': key === value ? 'true' : 'false', text, on: { click: () => pick(key) } })));
}

// -- the screen ---------------------------------------------------------------------------------------------------

export function mount(root, ctx) {
  const page = h('div', { class: 'af' });
  root.append(page);
  let alive = true;
  let loading = false;
  let failed = '';
  // as many cards as there were: coming back from one of them, the list is as long as it was, and in its place
  memo.limit = Math.max(memo.limit, CARDS_PAGE);
  let typing = 0;
  /** Draw again from the first cards: the search or a filter changed. */
  const repaint = () => {
    clearTimeout(typing);
    memo.limit = CARDS_PAGE;
    paint();
  };

  const input = h('input', { type: 'search', class: 'af-q', placeholder: 'Buscar por nombre, título o ticket', 'aria-label': 'Buscar artefactos',
    value: memo.query, autocomplete: 'off', spellcheck: false, enterKeyHint: 'search' });
  const wipe = h('button', { type: 'button', class: 'icon-btn af-wipe', 'aria-label': 'Borrar la búsqueda', hidden: !memo.query, on: { click: () => {
    input.value = '';
    memo.query = '';
    wipe.hidden = true;
    repaint();
    input.focus();
  } } }, icon('close'));
  input.addEventListener('input', () => {
    memo.query = input.value;
    wipe.hidden = !input.value;
    clearTimeout(typing);
    typing = setTimeout(repaint, SEARCH_WAIT_MS);
  });
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') input.blur();
    if (e.key === 'Escape' && input.value) wipe.click();
  });
  const originBox = h('div');
  const kindBox = h('div');
  const bar = h('div', { class: 'af-bar' },
    h('label', { class: 'af-search' }, icon('search'), input, wipe),
    h('div', { class: 'af-filters' }, originBox, kindBox));
  const summary = h('p', { class: 'af-sum', 'aria-live': 'polite' });
  const list = h('div', { class: 'af-list' });
  page.append(bar, summary, list);

  function filters() {
    clear(originBox).append(chips(ORIGINS, memo.origin, 'Origen', (key) => {
      memo.origin = key;
      filters();
      repaint();
    }));
    clear(kindBox).append(chips(KINDS, memo.kind, 'Tipo', (key) => {
      memo.kind = key;
      filters();
      repaint();
    }));
  }

  function paint() {
    const index = S.index && S.index.sid === S.sid ? S.index : null;
    clear(list);
    if (!index) {
      setText(summary, '');
      if (loading) list.append(h('div', { class: 'loading tall' }, h('i', { class: 'spin' }), h('span', { text: 'Pidiendo la lista al ordenador…' })));
      else if (!canOrder()) list.append(emptyState('sheets', 'Todavía no hay lista en este teléfono', 'El ordenador no está conectado. Cuando lo esté, aquí aparece todo lo que se te dejó para leer o mirar.'));
      else list.append(emptyState('warn', 'No se pudo traer la lista', failed || 'Prueba otra vez.', button('Reintentar', { iconName: 'refresh', onClick: load })));
      return;
    }
    const rows = filterRows(index.rows, memo);
    const all = cards(index.rows).length;
    const shown = cards(rows);
    const seen = readSeen();
    if (!seen.since && index.rows.length) {
      // the first look on this device: what is older than a few days is not «nuevo» (artefactos.js isNew)
      seen.since = Date.now() / 1000;
      writeSeen(seen);
    }
    const fresh = shown.filter((c) => [c.lead, ...c.rest].some((r) => isNew(r, seen.keys, seen.since))).length;
    const filtered = memo.query.trim() || memo.origin !== 'all' || memo.kind !== 'all';
    setText(summary, (filtered ? `${shown.length} de ${all}` : `${all} ${all === 1 ? 'artefacto' : 'artefactos'}`)
      + (memo.query.trim() ? ` con «${shorten(memo.query.trim(), 40)}»` : '')
      + (fresh ? ` · ${fresh} ${fresh === 1 ? 'nuevo' : 'nuevos'}` : '')
      + (index.cached ? ' · lista guardada en este teléfono' : ''));
    if (index.capped) list.append(h('p', { class: 'inline-warn' }, icon('info'), `Hay ${index.total}: se muestran los ${index.rows.length} más recientes.`));
    if (!canOrder()) list.append(h('p', { class: 'inline-warn' }, icon('warn'), 'El ordenador no está conectado: solo se abren los que ya abriste en este teléfono.'));
    if (!index.rows.length) {
      list.append(emptyState('sheets', 'Todavía no hay artefactos', 'Los informes, capturas y vídeos de los tickets, y los documentos que te deje el Maestro (orq artefacto add), aparecen aquí.'));
      return;
    }
    if (!shown.length) {
      list.append(emptyState('search', 'Nada coincide', memo.query.trim() ? `Ningún artefacto con «${shorten(memo.query.trim(), 60)}» en su nombre, su título o su ticket.` : 'Ningún artefacto de ese tipo.',
        button('Quitar los filtros', { iconName: 'close', onClick: () => {
          memo.query = '';
          memo.origin = 'all';
          memo.kind = 'all';
          input.value = '';
          wipe.hidden = true;
          filters();
          repaint();
        } })));
      return;
    }
    // a day's count is of all its cards, also those past the page
    const perDay = new Map(byDay(shown).map((day) => [day.label, day.cards.length]));
    for (const day of byDay(shown.slice(0, memo.limit))) {
      list.append(h('section', { class: 'af-day' },
        h('h2', { class: 'af-day-t' }, h('span', { text: day.label }), h('span', { class: 'af-day-n', text: String(perDay.get(day.label) || day.cards.length) })),
        h('div', { class: 'af-grid' }, day.cards.map((c) => card(c, seen)))));
    }
    if (shown.length > memo.limit) {
      list.append(h('div', { class: 'af-more' }, button(`Ver más (${memo.limit} de ${shown.length})`, { iconName: 'down', onClick: () => {
        memo.limit += CARDS_PAGE;
        paint();
      } })));
    }
  }

  async function load() {
    if (!canOrder()) return;
    loading = true;
    failed = '';
    if (!S.index) paint();
    try {
      await refreshIndex(ctx);
    } catch (err) {
      failed = err.message;
      if (S.index) toast(err.message, { kind: 'error' });
    }
    loading = false;
    if (alive) paint();
  }

  filters();
  paint();
  cachedIndex().then(() => {
    if (!alive) return;
    paint();
    if (stale()) load();
  });

  return {
    update(changed) {
      if (changed.has('index')) paint();
      else if ((changed.has('artifacts') || changed.has('link') || changed.has('sessions') || changed.has('presence')) && stale() && canOrder() && !loading) load();
      else if (changed.has('link') || changed.has('sessions')) paint();
    },
    unmount() {
      alive = false;
      clearTimeout(typing);
    },
  };
}

export { baseName };
