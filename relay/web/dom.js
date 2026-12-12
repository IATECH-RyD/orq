// DOM helpers, icons and formatters. Everything that reaches the page goes through here as
// text nodes or whitelisted attributes: nothing in this app parses a string as HTML.

const PROPS = new Set([
  'id', 'title', 'type', 'value', 'placeholder', 'disabled', 'hidden', 'href', 'src', 'alt', 'rel',
  'target', 'tabIndex', 'htmlFor', 'name', 'checked', 'rows', 'download', 'controls', 'loop', 'muted',
  'playsInline', 'lang', 'open', 'maxLength', 'inputMode', 'enterKeyHint', 'autocomplete', 'spellcheck',
  'draggable', 'preload', 'colSpan', 'start',
]);
const FORBIDDEN = /^(on|style$|srcdoc$|innerhtml$|outerhtml$)/i;

function append(el, kids) {
  for (const kid of kids) {
    if (kid == null || kid === false || kid === '') continue;
    if (Array.isArray(kid)) append(el, kid);
    else el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
}

function setProps(el, props, isSvg) {
  for (const [key, value] of Object.entries(props)) {
    if (value == null || value === false) continue;
    if (key === 'class') {
      if (isSvg) el.setAttribute('class', value);
      else el.className = value;
    } else if (key === 'text') {
      el.textContent = String(value);
    } else if (key === 'on') {
      for (const [name, fn] of Object.entries(value)) if (fn) el.addEventListener(name, fn);
    } else if (key === 'data') {
      for (const [name, v] of Object.entries(value)) if (v != null) el.dataset[name] = String(v);
    } else if (key === 'vars') {
      for (const [name, v] of Object.entries(value)) if (v != null) el.style.setProperty(name, String(v));
    } else if (FORBIDDEN.test(key)) {
      throw new Error('atributo no permitido: ' + key);
    } else if (!isSvg && PROPS.has(key)) {
      el[key] = value;
    } else {
      el.setAttribute(key, value === true ? '' : String(value));
    }
  }
}

/** Create an element. `props`: class, text, on:{}, data:{}, vars:{} (CSS custom properties), attributes. */
export function h(tag, props, ...kids) {
  const el = document.createElement(tag);
  if (props) setProps(el, props, false);
  append(el, kids);
  return el;
}

const SVG_NS = 'http://www.w3.org/2000/svg';

export function s(tag, attrs, ...kids) {
  const el = document.createElementNS(SVG_NS, tag);
  if (attrs) setProps(el, attrs, true);
  append(el, kids);
  return el;
}

/** Append children the way `h` does: nulls and falses are skipped, arrays are flattened. */
export function add(el, ...kids) {
  append(el, kids);
  return el;
}

export function clear(el) {
  el.replaceChildren();
  return el;
}

/** Set text only when it changed, so that nothing repaints (or restarts an animation) needlessly. */
export function setText(el, text) {
  const value = text == null ? '' : String(text);
  if (el.textContent !== value) el.textContent = value;
}

export function setClass(el, name, on) {
  el.classList.toggle(name, !!on);
}

// -- icons ---------------------------------------------------------------

const ICONS = {
  schema: 'M12 2.8a2.2 2.2 0 1 0 0 4.4a2.2 2.2 0 1 0 0-4.4z M12 7.2V11 M5 15.5V13a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2v2.5 M12 11v4.5 M3 15.5h4v4H3z M10 15.5h4v4h-4z M17 15.5h4v4h-4z',
  chat: 'M4 5.5A1.5 1.5 0 0 1 5.5 4h13A1.5 1.5 0 0 1 20 5.5v9a1.5 1.5 0 0 1-1.5 1.5H10l-4.5 4v-4A1.5 1.5 0 0 1 4 14.5z M8 8.5h8 M8 11.5h5',
  inbox: 'M4 13l2.5-8h11L20 13v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1z M4 13h4.5a3.5 3.5 0 0 0 7 0H20',
  gauge: 'M4.5 17a8.5 8.5 0 1 1 15 0 M12 13l4-5 M12 14.2a1.2 1.2 0 1 0 0-2.4a1.2 1.2 0 0 0 0 2.4z',
  devices: 'M3 13.500V5.5A1.5 1.5 0 0 1 4.5 4h11A1.5 1.5 0 0 1 17 5.5V7 M3 13.5A1.500 1.500 0 0 0 4.5 15H12 M6.500 19H12 M9 15v4 M15 11a1.5 1.5 0 0 1 1.5-1.5h3A1.5 1.5 0 0 1 21 11v7.500a1.5 1.5 0 0 1-1.5 1.5h-3a1.5 1.5 0 0 1-1.5-1.5z',
  box: 'M4 8l8-4l8 4v8l-8 4l-8-4z M4 8l8 4l8-4 M12 12v8',
  // artefacts: a stack of sheets
  sheets: 'M8 3h8l4 4v10a1 1 0 0 1-1 1H8a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1z M16 3v4h4 M4 7v13a1 1 0 0 0 1 1h10 M10 11h6 M10 14h4',
  search: 'M10.5 4a6.5 6.5 0 1 0 0 13a6.5 6.5 0 0 0 0-13z M15.5 15.5L20 20',
  copy: 'M9 9h10v11H9z M15 9V5a1 1 0 0 0-1-1H5a1 1 0 0 0-1 1v9a1 1 0 0 0 1 1h4',
  code: 'M8.5 7l-5 5l5 5 M15.5 7l5 5l-5 5 M13.5 4.5l-3 15',
  braces: 'M8 4H7a2 2 0 0 0-2 2v3.5a2 2 0 0 1-2 2.5a2 2 0 0 1 2 2.5V18a2 2 0 0 0 2 2h1 M16 4h1a2 2 0 0 1 2 2v3.5a2 2 0 0 0 2 2.5a2 2 0 0 0-2 2.5V18a2 2 0 0 1-2 2h-1',
  table: 'M4 5h16v14H4z M4 10h16 M4 14.5h16 M10 10v9',
  toc: 'M4 6h.01 M8 6h12 M6 12h.01 M10 12h10 M6 18h.01 M10 18h10',
  page: 'M4 5a1 1 0 0 1 1-1h14a1 1 0 0 1 1 1v14a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1z M4 8.5h16 M7 6.2h.01 M9.5 6.2h.01 M7.5 12h9 M7.5 15h6',
  spark: 'M12 3l1.8 5.4L19 10l-5.2 1.6L12 17l-1.8-5.4L5 10l5.2-1.6z M18.5 16.5l.7 2.1l2.1.7l-2.1.7l-.7 2.1l-.7-2.1l-2.1-.7l2.1-.7z',
  mic: 'M12 3a3 3 0 0 0-3 3v5a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3z M6 11a6 6 0 0 0 12 0 M12 17v4 M9 21h6',
  send: 'M12 19V5 M6 11l6-6l6 6',
  stop: 'M7.500 7.500h9v9h-9z',
  back: 'M14.5 5l-7 7l7 7',
  chevron: 'M9.5 5l7 7l-7 7',
  down: 'M5 9.500l7 7l7-7',
  close: 'M6 6l12 12 M18 6L6 18',
  check: 'M5 12.5l4.5 4.5L19 7.5',
  file: 'M7 3h7l5 5v12a1 1 0 0 1-1 1H7a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1z M14 3v5h5',
  text: 'M7 3h7l5 5v12a1 1 0 0 1-1 1H7a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1z M14 3v5h5 M9 13h6 M9 16.500h4',
  diff: 'M7 3h7l5 5v12a1 1 0 0 1-1 1H7a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1z M14 3v5h5 M12 10.500v4 M10 12.500h4 M10 17.500h4',
  image: 'M4 6a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2z M4 16l4.5-4.5l4 4l2.5-2.5L20 17 M9 9.500a1 1 0 1 0 0-2a1 1 0 0 0 0 2z',
  video: 'M4 7a2 2 0 0 1 2-2h8a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2z M16 10.5l4-2.500v8l-4-2.500',
  audio: 'M9 18V6l10-2v12 M9 18a2.5 2.5 0 1 1-5 0a2.5 2.5 0 0 1 5 0z M19 16a2.5 2.5 0 1 1-5 0a2.5 2.5 0 0 1 5 0z',
  refresh: 'M19 12a7 7 0 1 1-2.050-4.950 M19 4.500v4h-4',
  warn: 'M12 4l9 16H3z M12 10v4.500 M12 17.200v.300',
  external: 'M14 5h5v5 M19 5l-8 8 M11 7H6a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h10a1 1 0 0 0 1-1v-5',
  download: 'M12 4v11 M7 11l5 5l5-5 M5 20h14',
  speaker: 'M5 10v4h3l5 4V6l-5 4z M16 9a4 4 0 0 1 0 6 M18.500 6.500a7.500 7.500 0 0 1 0 11',
  bell: 'M6 16v-5a6 6 0 1 1 12 0v5l1.500 2h-15z M10 20.500a2 2 0 0 0 4 0',
  tool: 'M5 7l4 4l-4 4 M12 16h7',
  more: 'M6 12h.010 M12 12h.010 M18 12h.010',
  trash: 'M5 7h14 M10 7V5h4v2 M7 7l1 12h8l1-12',
  plus: 'M12 5v14 M5 12h14',
  wait: 'M7 4h10 M7 20h10 M8 4c0 5 8 5 8 8s-8 3-8 8 M16 4c0 5-8 5-8 8s8 3 8 8',
  link: 'M10 14a4 4 0 0 0 5.660 0l3-3a4 4 0 0 0-5.660-5.660l-1 1 M14 10a4 4 0 0 0-5.660 0l-3 3a4 4 0 0 0 5.660 5.660l1-1',
  home: 'M4 11l8-7l8 7 M6 9.500V20h12V9.500',
  swap: 'M7 7h12 M15 3l4 4l-4 4 M17 17H5 M9 13l-4 4l4 4',
  user: 'M12 12a4 4 0 1 0 0-8a4 4 0 0 0 0 8z M4.500 20a7.500 7.500 0 0 1 15 0',
  merge: 'M7 4.500v15 M7 9a8 8 0 0 0 8 8h2 M14.500 14.500L17 17l-2.500 2.500 M7 6.500a2 2 0 1 0 0-4a2 2 0 0 0 0 4z',
  undo: 'M9 7L4.500 11.500L9 16 M4.500 11.500H14a5 5 0 0 1 0 10h-3',
  note: 'M5 4h14v11l-5 5H5z M14 20v-5h5 M8.500 9h7 M8.500 12.500h4',
  orbit: 'M12 9.500a2.500 2.500 0 1 0 0 5a2.500 2.500 0 0 0 0-5z M6.300 16.600C2.300 14.900 2.500 11.300 6.700 8.700s10.600-3.200 14.100-1.300c3.300 1.800 2.500 5-1.500 7.500 M16.200 17.300h.010',
  target: 'M12 8.500a3.500 3.500 0 1 0 0 7a3.500 3.500 0 0 0 0-7z M12 3v3 M12 18v3 M3 12h3 M18 12h3',
  info: 'M12 3.500a8.500 8.500 0 1 0 0 17a8.500 8.500 0 0 0 0-17z M12 11v5.500 M12 7.700v.300',
  power: 'M12 3.500v8 M7.200 6.300a7.500 7.500 0 1 0 9.600 0',
  lock: 'M7 11h10a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2z M8 11V8a4 4 0 0 1 8 0v3',
  ask: 'M12 3a9 9 0 1 0 0 18a9 9 0 0 0 0-18z M9.500 9a2.500 2.500 0 1 1 3.600 2.200c-.700.400-1.100 1-1.100 1.800 M12 16.800v.300',
  edit: 'M4 20h4L19 9l-4-4L4 16z',
  arrow: 'M5 12h14 M13 6l6 6l-6 6',
  label: 'M4 6h9l7 6l-7 6H4z M8 12h.010',
  finger: 'M6.500 18.500C5.800 16.800 5.500 14.900 5.500 13a6.500 6.500 0 0 1 13 0c0 1.700.200 3.300.600 4.800 M9.300 20.300C8.800 18 8.500 15.600 8.500 13a3.500 3.500 0 0 1 7 0c0 2.900.400 5.400 1.200 7.500 M12 13c0 3 .400 5.600 1.100 8 M8 6.200a8.500 8.500 0 0 1 8 0',
};

export function icon(name, cls) {
  const path = ICONS[name] || ICONS.file;
  return s('svg', {
    viewBox: '0 0 24 24', class: 'ic' + (cls ? ' ' + cls : ''), fill: 'none', stroke: 'currentColor',
    'stroke-width': name === 'more' ? '2.6' : '1.7', 'stroke-linecap': 'round', 'stroke-linejoin': 'round',
    'aria-hidden': 'true', focusable: 'false',
  }, s('path', { d: path }));
}

// -- the nova ------------------------------------------------------------

/** The two stars of the Nova IA mark, in its 100x100 box (marca/logo/novaia-mark-light.svg). */
export const NOVA_RAYS = 'M50 20Q53 47 80 50Q53 53 50 80Q47 53 20 50Q47 47 50 20Z';
export const NOVA_STAR = 'M50 2Q53.6 46.4 98 50Q53.6 53.6 50 98Q46.4 53.6 2 50Q46.4 46.4 50 2Z';

let novaSeq = 0;

/**
 * The nova: the brand's mark exactly as drawn (its light version, and the dark one for a light
 * theme), never reshaped or recoloured. What the app has to say goes around it, in its halo: the
 * glow that breathes, a ring that calls and the sparks that circle it (nova.js and style.css).
 * `cls`: a size (sm | md | lg | big | huge; 30 px without one), or `still` for a mark that says nothing.
 */
export function nova(cls) {
  const n = ++novaSeq;
  const still = /\bstill\b/.test(cls || '');
  return s('svg', { viewBox: '0 0 100 100', class: 'nova' + (still ? '' : ' live') + (cls ? ' ' + cls : ''), 'aria-hidden': 'true', focusable: 'false' },
    s('defs', null,
      s('linearGradient', { id: `nv${n}f`, x1: '0', y1: '0', x2: '1', y2: '1' },
        s('stop', { offset: '0', 'stop-color': '#FFFFFF' }), s('stop', { offset: '.55', 'stop-color': '#C9F6FD' }), s('stop', { offset: '1', 'stop-color': '#22D3EE' })),
      s('radialGradient', { id: `nv${n}c` },
        s('stop', { offset: '0', 'stop-color': '#FFFFFF' }), s('stop', { offset: '.45', 'stop-color': '#FFFFFF' }), s('stop', { offset: '1', 'stop-color': '#FFFFFF', 'stop-opacity': '0' }))),
    s('circle', { class: 'nova-ring', cx: '50', cy: '50', r: '30' }),
    s('circle', { class: 'nova-orbit', cx: '50', cy: '50', r: '47', pathLength: '96' }),
    s('g', { class: 'nova-light' },
      s('path', { d: NOVA_RAYS, transform: 'rotate(45 50 50)', fill: '#22D3EE', 'fill-opacity': '.7' }),
      s('path', { d: NOVA_STAR, fill: `url(#nv${n}f)` }),
      s('circle', { cx: '50', cy: '50', r: '8', fill: `url(#nv${n}c)` })),
    s('g', { class: 'nova-dark' },
      s('path', { d: NOVA_RAYS, transform: 'rotate(45 50 50)', fill: '#0E7490' }),
      s('path', { d: NOVA_STAR, fill: '#0B1220' }),
      s('circle', { cx: '50', cy: '50', r: '5.5', fill: '#FFFFFF' })));
}

// The letters of the orq lockup, in strokes (marca/logo/orq-logo-light.svg), in the lockup's own box.
const ORQ_WORD = 'M135.09 67.66Q130.01 67.66 126.06 65.56Q122.11 63.47 119.84 59.55Q117.57 55.63 117.57 50.27L117.57 49.24Q117.57 43.89 119.84 40Q122.11 36.12 126.06 33.99Q130.01 31.86 135.09 31.86Q140.18 31.86 144.16 33.99Q148.15 36.12 150.41 40Q152.68 43.89 152.68 49.24L152.68 50.27Q152.68 55.63 150.41 59.55Q148.15 63.47 144.16 65.56Q140.18 67.66 135.09 67.66M135.09 61.34Q139.76 61.34 142.68 58.35Q145.60 55.36 145.60 50.07L145.60 49.45Q145.60 44.16 142.72 41.17Q139.83 38.18 135.09 38.18Q130.49 38.18 127.57 41.17Q124.65 44.16 124.65 49.45L124.65 50.07Q124.65 55.36 127.57 58.35Q130.49 61.34 135.09 61.34M169.92 66.69L162.85 66.69L162.85 32.82L169.79 32.82L169.79 36.81L170.89 36.81Q171.71 34.68 173.53 33.68Q175.35 32.69 178.03 32.69L182.09 32.69L182.09 39.08L177.76 39.08Q174.32 39.08 172.12 40.97Q169.92 42.85 169.92 46.77M224.41 80.44L217.33 80.44L217.33 62.09L216.23 62.09Q215.48 63.47 214.03 64.74Q212.59 66.01 210.36 66.83Q208.12 67.66 204.83 67.66Q200.57 67.66 196.99 65.60Q193.42 63.53 191.29 59.65Q189.16 55.77 189.16 50.27L189.16 49.24Q189.16 43.75 191.33 39.87Q193.49 35.98 197.06 33.92Q200.64 31.86 204.83 31.86Q209.77 31.86 212.42 33.65Q215.06 35.43 216.37 37.70L217.47 37.70L217.47 32.82L224.41 32.82L224.41 80.44M206.82 61.47Q211.49 61.47 214.44 58.52Q217.40 55.56 217.40 50.07L217.40 49.45Q217.40 44.02 214.41 41.07Q211.42 38.11 206.82 38.11Q202.28 38.11 199.30 41.07Q196.31 44.02 196.31 49.45L196.31 50.07Q196.31 55.56 199.30 58.52Q202.28 61.47 206.82 61.47';

/**
 * The official lockup: the nova and "orq" next to it, in the proportions of the brand's file
 * (232 x 100: the mark in its 100 x 100 box, the letters in the 132 that follow). It is drawn as
 * two pieces of the same height so that the nova keeps its halo and the letters stay clean.
 * `cls`: its height (big | huge; 64 px without one).
 */
export function lockup(cls) {
  return h('span', { class: 'lockup' + (cls ? ' ' + cls : ''), role: 'img', 'aria-label': 'orq' },
    nova(),
    s('svg', { viewBox: '100 0 132 100', class: 'lockup-w', 'aria-hidden': 'true', focusable: 'false' }, s('path', { d: ORQ_WORD })));
}

/** The logotype as live text, with the product next to it: NOVA IA · orq. */
export function wordmark() {
  return [
    h('span', { class: 'nova-word' }, 'Nova ', h('span', { class: 'nova-ia', text: 'IA' })),
    h('span', { class: 'nova-product', text: '· orq' }),
  ];
}

// -- formatters ----------------------------------------------------------

export function fmtTokens(n) {
  n = Number(n) || 0;
  if (n >= 1e6) return (n / 1e6).toFixed(1).replace('.', ',') + 'M';
  if (n >= 1000) return Math.round(n / 1000) + 'k';
  return String(Math.round(n));
}

export function fmtAge(seconds) {
  const t = Math.max(0, Math.floor(Number(seconds) || 0));
  if (t < 3600) return `${Math.floor(t / 60)}:${String(t % 60).padStart(2, '0')}`;
  return `${Math.floor(t / 3600)}h${String(Math.floor((t % 3600) / 60)).padStart(2, '0')}`;
}

export function fmtAgo(ts, now = Date.now() / 1000) {
  if (!ts) return '';
  const t = Math.max(0, Math.floor(now - ts));
  if (t < 45) return 'ahora mismo';
  if (t < 3600) return `hace ${Math.max(1, Math.floor(t / 60))} min`;
  if (t < 86400) return `hace ${Math.floor(t / 3600)} h`;
  return `hace ${Math.floor(t / 86400)} d`;
}

const two = (n) => String(n).padStart(2, '0');
const MONTHS = ['ene', 'feb', 'mar', 'abr', 'may', 'jun', 'jul', 'ago', 'sep', 'oct', 'nov', 'dic'];

export function fmtClock(ts, seconds = false) {
  if (!ts) return '';
  const d = new Date(ts * 1000);
  return `${two(d.getHours())}:${two(d.getMinutes())}` + (seconds ? `:${two(d.getSeconds())}` : '');
}

/** A moment: only the time when it is today, otherwise day and month too. */
export function fmtWhen(ts) {
  if (!ts) return '';
  const d = new Date(ts * 1000);
  const today = new Date();
  const same = d.getFullYear() === today.getFullYear() && d.getMonth() === today.getMonth() && d.getDate() === today.getDate();
  return (same ? '' : `${d.getDate()} ${MONTHS[d.getMonth()]} `) + fmtClock(ts);
}

export function fmtRemaining(seconds) {
  if (seconds == null) return '?';
  const t = Math.max(0, Math.floor(seconds));
  const days = Math.floor(t / 86400);
  const hours = Math.floor((t % 86400) / 3600);
  const minutes = Math.floor((t % 3600) / 60);
  if (days) return `${days} d ${hours} h`;
  if (hours) return `${hours} h ${two(minutes)} min`;
  return `${minutes} min`;
}

export function fmtMoney(x) {
  const n = Number(x) || 0;
  return '$' + n.toFixed(2).replace('.', ',');
}

export function fmtPct(x) {
  return Math.round((Number(x) || 0) * 100) + ' %';
}

export function fmtBytes(n) {
  n = Number(n) || 0;
  if (n < 1024) return n + ' B';
  if (n < 1024 * 1024) return (n / 1024).toFixed(n < 10240 ? 1 : 0).replace('.', ',') + ' KB';
  if (n < 1024 ** 3) return (n / 1024 / 1024).toFixed(1).replace('.', ',') + ' MB';
  return (n / 1024 ** 3).toFixed(2).replace('.', ',') + ' GB';
}

export function shorten(text, limit = 80) {
  const flat = String(text == null ? '' : text).split(/\s+/).join(' ').trim();
  return flat.length <= limit ? flat : flat.slice(0, limit - 1) + '…';
}

/** Markdown reduced to its words, for a one-glance excerpt or for reading aloud. */
export function plainWords(markdown) {
  return String(markdown || '')
    .replace(/```[\s\S]*?```/g, ' ')
    .replace(/!?\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/^\s*(?:#+|>+)\s*/gm, '')
    .replace(/[*`|]+/g, '')
    // an underscore inside a word is part of a name (test_calc.py), not emphasis
    .replace(/(^|[^\p{L}\p{N}_])_+|_+(?![\p{L}\p{N}])/gu, '$1')
    .replace(/^\s*[-•]\s+/gm, '')
    .split(/\s+/).join(' ').trim();
}

/** Only http(s) links may leave the app. Returns the normalised URL or null. */
export function safeHttpUrl(raw) {
  try {
    const url = new URL(String(raw).trim());
    return url.protocol === 'http:' || url.protocol === 'https:' ? url.href : null;
  } catch {
    return null;
  }
}

/** Run `fn` at most once per animation frame, however many times it is asked for. */
export function framed(fn) {
  let queued = false;
  return () => {
    if (queued) return;
    queued = true;
    requestAnimationFrame(() => {
      queued = false;
      fn();
    });
  };
}

export const reducedMotion = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches;
