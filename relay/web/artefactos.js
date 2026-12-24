// Artefacts: the one index of everything left for the person (what tickets delivered and what the Maestro
// published, protocol §5 `artifact.list`), and what the tab does with it: search, filters, cards and days.
// Nothing here touches the DOM, so it is tested as it is (relay/test/web-artefactos.test.ts).

/** `Plan de Implementación_v01` → `plan de implementacion v01`: no accents, no case, words only. */
export function fold(text) {
  return String(text == null ? '' : text).normalize('NFD').replace(/\p{M}+/gu, '').toLowerCase()
    .split(/[^\p{L}\p{N}]+/u).filter(Boolean).join(' ');
}

/** What a row is found by: its file's name and path, its title, and the id and title of where it comes from. */
function haystack(row) {
  const origin = row.origin || {};
  return fold([row.name, row.file, row.title, origin.id, origin.title].filter(Boolean).join(' '));
}

/** Whether every word of `query` is in the row: «guia estilo» finds `guia_de-estilo-preview.html`. */
export function matches(query, row) {
  const words = fold(query).split(' ').filter(Boolean);
  if (!words.length) return true;
  const hay = haystack(row);
  return words.every((w) => hay.includes(w));
}

export const KINDS = [
  ['all', 'Cualquier tipo'],
  ['doc', 'Documentos'],
  ['image', 'Imágenes'],
  ['media', 'Vídeo y audio'],
  ['other', 'Otros'],
];
export const ORIGINS = [
  ['all', 'Todos'],
  ['maestro', 'Del Maestro'],
  ['tickets', 'De tickets'],
];

/** `doc`, `image`, `media` or `other`, by the type the computer gave the file. */
export function kindOf(row) {
  const type = String((row && row.type) || '');
  if (type === 'text' || type === 'pdf') return 'doc';
  if (type === 'image') return 'image';
  if (type === 'video' || type === 'audio') return 'media';
  return 'other';
}

/** What the person sees as a file's kind: `markdown`, `html`, `json`, `csv`, `diff`, `pdf`, `image`... */
export function formatOf(row) {
  const name = String((row && (row.file || row.name)) || '').toLowerCase();
  const type = String((row && row.type) || '');
  if (type === 'image' || type === 'video' || type === 'audio' || type === 'pdf') return type;
  const ext = (/\.([a-z0-9]+)$/.exec(name) || [])[1] || '';
  if (ext === 'md' || ext === 'markdown') return 'markdown';
  if (ext === 'html' || ext === 'htm') return 'html';
  if (ext === 'json') return 'json';
  if (ext === 'csv' || ext === 'tsv') return 'csv';
  if (ext === 'diff' || ext === 'patch') return 'diff';
  if (type === 'text') return 'text';
  return 'other';
}

const isMaestro = (row) => !!(row && row.origin && row.origin.kind === 'maestro');

/** The rows that pass the search and the two filters, in the order they came (the most recent first). */
export function filterRows(rows, { query = '', origin = 'all', kind = 'all' } = {}) {
  return (Array.isArray(rows) ? rows : []).filter((row) => row && row.origin
    && (origin === 'all' || (origin === 'maestro') === isMaestro(row))
    && (kind === 'all' || kindOf(row) === kind)
    && matches(query, row));
}

/**
 * Rows as cards: a publication of the Maestro is one card (its main file, with the others under it); a file of a
 * ticket is a card of its own. A publication whose main file did not pass a filter is led by the first that did.
 * The card's `origin` is its main row's when it is there (it alone carries the note).
 */
export function cards(rows) {
  const out = [];
  const byPublication = new Map();
  for (const row of rows) {
    if (isMaestro(row)) {
      const id = row.origin.id;
      let card = byPublication.get(id);
      if (!card) {
        card = { key: id, origin: row.origin, lead: row, rest: [], at: row.at };
        byPublication.set(id, card);
        out.push(card);
      } else if (row.origin.main && !card.lead.origin.main) {
        card.rest.unshift(card.lead);
        card.lead = row;
        card.origin = row.origin;      // the note of a publication is on its main row only (protocol §5)
      } else {
        card.rest.push(row);
      }
    } else {
      out.push({ key: row.origin.id + '/' + row.name, origin: row.origin, lead: row, rest: [], at: row.at });
    }
  }
  return out;
}

/** Every file in the order the list shows them: each card's main one and then the others under it. */
export const walk = (rows) => cards(rows).flatMap((c) => [c.lead, ...c.rest]);

/** Where a file is in a list of them, with its neighbours: `{at, total, prev, next}`, or null if it is not there. */
export function around(list, origin, name) {
  const at = list.findIndex((r) => r.origin && r.origin.id === origin && r.name === name);
  return at === -1 ? null : { at, total: list.length, prev: list[at - 1] || null, next: list[at + 1] || null };
}

const DAY_MS = 86400000;
const WEEKDAYS = ['domingo', 'lunes', 'martes', 'miércoles', 'jueves', 'viernes', 'sábado'];
const MONTHS = ['enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio', 'julio', 'agosto', 'septiembre', 'octubre', 'noviembre', 'diciembre'];

function dayStart(ms) {
  const d = new Date(ms);
  d.setHours(0, 0, 0, 0);
  return d.getTime();
}

/** «Hoy», «Ayer», «martes» within the week, «3 de diciembre» this year, «3 de diciembre de 2025» before. */
export function dayLabel(at, now = Date.now() / 1000) {
  const start = dayStart(at * 1000);
  const today = dayStart(now * 1000);
  const days = Math.round((today - start) / DAY_MS);
  const d = new Date(at * 1000);
  if (days <= 0) return 'Hoy';
  if (days === 1) return 'Ayer';
  if (days < 7) return WEEKDAYS[d.getDay()][0].toUpperCase() + WEEKDAYS[d.getDay()].slice(1);
  const label = `${d.getDate()} de ${MONTHS[d.getMonth()]}`;
  return d.getFullYear() === new Date(now * 1000).getFullYear() ? label : `${label} de ${d.getFullYear()}`;
}

/** Cards by day, the most recent day first: `[{label, cards}]`. */
export function byDay(list, now = Date.now() / 1000) {
  const out = [];
  let last = null;
  for (const card of list) {
    const label = card.at ? dayLabel(card.at, now) : 'Sin fecha';
    if (!last || last.label !== label) out.push((last = { label, cards: [] }));
    last.cards.push(card);
  }
  return out;
}

/** The versions of the same publication's title, oldest first: `[{id, version, name}]`. */
export function versionsOf(rows, title) {
  const key = fold(title);
  const seen = new Map();
  for (const row of Array.isArray(rows) ? rows : []) {
    if (!isMaestro(row) || fold(row.origin.title) !== key || !row.origin.main) continue;
    if (!seen.has(row.origin.id)) seen.set(row.origin.id, { id: row.origin.id, version: Number(row.version) || 0, name: row.name });
  }
  return [...seen.values()].sort((a, b) => a.version - b.version);
}

/** `v01`. */
export const vLabel = (n) => 'v' + String(Number(n) || 0).padStart(2, '0');

/**
 * A file a document names by a relative path (`esquema.png`, `./img/a.png`, `../T-012-adjuntos/b.png`), resolved
 * against the document's own place among `names` (the files of the same artefact or ticket, as the index names
 * them). Returns the name or null: nothing outside that list, nothing with a scheme, nothing absolute.
 */
export function resolveSibling(docName, target, names) {
  const raw = String(target || '').trim().replace(/\\/g, '/').split(/[?#]/)[0];
  if (!raw || /^[a-z][a-z0-9+.-]*:/i.test(raw) || raw.startsWith('/') || raw.startsWith('//')) return null;
  let path;
  try {
    path = decodeURIComponent(raw);
  } catch {
    path = raw;
  }
  const parts = String(docName || '').split('/').slice(0, -1);
  for (const bit of path.split('/')) {
    if (!bit || bit === '.') continue;
    if (bit === '..') {
      if (!parts.length) return null;
      parts.pop();
    } else {
      parts.push(bit);
    }
  }
  const wanted = parts.join('/');
  const list = Array.isArray(names) ? names : [];
  return list.includes(wanted) ? wanted : null;
}

// -- what this device opened ---------------------------------------------------------------------------------

/** A card is «nuevo» while it was not opened on this device; what is older than the device's first look at the
 *  index (minus three days) counts as seen, so that a phone paired today does not see everything as new. */
export const FRESH_S = 3 * 86400;

export function isNew(row, seen, since) {
  if (!row) return false;
  const key = (row.origin && row.origin.id) + '/' + row.name;
  if (seen && seen.has(key)) return false;
  return !since || (Number(row.at) || 0) > since - FRESH_S;
}

export const seenKey = (origin, name) => origin + '/' + name;
