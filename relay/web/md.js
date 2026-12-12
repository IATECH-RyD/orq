// A small Markdown renderer that builds DOM nodes. The source is text written by AI agents, so it is
// never parsed as HTML: every piece ends up in a text node, links only leave to http(s) and images
// are not loaded from anywhere (they are shown as a link). The one exception is what the caller vouches for:
// `image(target, alt)` may give the node of an image that is a file of the same artefact or ticket, opened
// from the relay like any delivery (never a network address), and `link(target)` an address inside the app.

import { h, icon, safeHttpUrl } from './dom.js';
import { highlight, copyText } from './code.js';

const MAX_DEPTH = 6;
const FENCE = /^ {0,3}(`{3,}|~{3,})\s*([^`\s]*)[^`]*$/;
const HEADING = /^ {0,3}(#{1,6})\s+(.*?)\s*#*\s*$/;
const RULE = /^ {0,3}([-*_])(?:\s*\1){2,}\s*$/;
const QUOTE = /^ {0,3}>\s?/;
const ITEM = /^(\s*)([-*+]|\d{1,9}[.)])\s+(.*)$/;
const TABLE_SEP = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/;

/** What the caller said about images and links of this document, while it is being drawn (synchronously). */
let OPTS = {};

/** GitHub's notes in a quote: `> [!NOTE]`, `> [!TIP]`, `> [!IMPORTANT]`, `> [!WARNING]`, `> [!CAUTION]`. */
const CALLOUTS = {
  note: ['note', 'Nota', 'info'], tip: ['tip', 'Consejo', 'check'], important: ['important', 'Importante', 'info'],
  warning: ['warning', 'Atención', 'warn'], caution: ['caution', 'Cuidado', 'warn'],
  nota: ['note', 'Nota', 'info'], consejo: ['tip', 'Consejo', 'check'], importante: ['important', 'Importante', 'info'],
  aviso: ['warning', 'Atención', 'warn'], atencion: ['warning', 'Atención', 'warn'], cuidado: ['caution', 'Cuidado', 'warn'],
};

/**
 * Render Markdown into a new `<div class="md">`. `image(target, alt)`: the node to show for `![alt](target)`
 * when the target is a file the caller can open itself, or null; `link(target)`: an in-app address for a
 * relative link, or null. Without them, as before: no image is shown and only http(s) links are links.
 * `soft`: a document's way with line ends — a single one joins the lines (as Markdown says), a line that ends in
 * a backslash breaks; without it, as in a chat, every line end breaks.
 * `anchors`: a link to a section of the same document (`[riesgos](#riesgos)`) is a jump (`.md-jump`, its section
 * in `data-to`) that the viewer moves to (views/entregas.js); without it, as in a chat, it stays text.
 */
export function markdown(source, { compact = false, image = null, link = null, soft = false, anchors = false } = {}) {
  const before = OPTS;
  OPTS = { image: typeof image === 'function' ? image : null, link: typeof link === 'function' ? link : null, soft: !!soft, anchors: !!anchors };
  try {
    return render(source, compact);
  } finally {
    OPTS = before;
  }
}

function render(source, compact) {
  const root = h('div', { class: 'md' + (compact ? ' md-compact' : '') });
  // a very long run of blanks is what makes the line patterns below slow: nothing an agent writes needs one
  const text = String(source == null ? '' : source).replace(/\r\n?/g, '\n').replace(/\t/g, '    ')
    .replace(/[  ]{100,}/g, (run) => run.slice(0, 100));
  blocks(text.split('\n'), root, 0);
  return root;
}

function startsBlock(line, next) {
  return FENCE.test(line) || HEADING.test(line) || RULE.test(line) || QUOTE.test(line) || ITEM.test(line)
    || (line.includes('|') && next != null && TABLE_SEP.test(next) && next.includes('-'));
}

function blocks(lines, out, depth) {
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) {
      i += 1;
      continue;
    }
    if (depth > MAX_DEPTH) {
      out.append(h('p', { text: lines.slice(i).join('\n') }));
      return;
    }

    const fence = FENCE.exec(line);
    if (fence) {
      const mark = fence[1][0];
      const body = [];
      i += 1;
      while (i < lines.length) {
        const close = /^ {0,3}(`{3,}|~{3,})\s*$/.exec(lines[i]);
        if (close && close[1][0] === mark && close[1].length >= fence[1].length) break;
        body.push(lines[i]);
        i += 1;
      }
      i += 1;
      out.append(codeBlock(body.join('\n'), fence[2]));
      continue;
    }

    const heading = HEADING.exec(line);
    if (heading) {
      const el = h('h' + Math.min(6, heading[1].length + 1), { class: 'md-h md-h' + heading[1].length });
      inline(heading[2], el, 0);
      out.append(el);
      i += 1;
      continue;
    }

    if (RULE.test(line)) {
      out.append(h('hr'));
      i += 1;
      continue;
    }

    if (QUOTE.test(line)) {
      const body = [];
      while (i < lines.length && lines[i].trim() && (QUOTE.test(lines[i]) || body.length)) {
        if (!QUOTE.test(lines[i]) && startsBlock(lines[i], lines[i + 1])) break;
        body.push(lines[i].replace(QUOTE, ''));
        i += 1;
      }
      const kind = /^\s*\[!([A-Za-zÁÉÍÓÚáéíóú]+)\]\s*(.*)$/.exec(body[0] || '');
      const callout = kind && CALLOUTS[kind[1].toLowerCase().normalize('NFD').replace(/[̀-ͯ]/g, '')];
      if (callout) {
        const [tone, label, iconName] = callout;
        const title = h('p', { class: 'md-callout-t' }, icon(iconName), h('span', { text: kind[2].trim() || label }));
        const el = h('div', { class: 'md-callout md-' + tone, role: 'note' }, title);
        blocks(body.slice(1), el, depth + 1);
        out.append(el);
        continue;
      }
      const el = h('blockquote');
      blocks(body, el, depth + 1);
      out.append(el);
      continue;
    }

    if (line.includes('|') && i + 1 < lines.length && TABLE_SEP.test(lines[i + 1]) && lines[i + 1].includes('-')) {
      const head = cells(line);
      const align = cells(lines[i + 1]).map((c) => (/^:-+:$/.test(c) ? 'center' : /-+:$/.test(c) ? 'right' : ''));
      i += 2;
      const rows = [];
      while (i < lines.length && lines[i].trim() && lines[i].includes('|')) {
        rows.push(cells(lines[i]));
        i += 1;
      }
      out.append(table(head, align, rows));
      continue;
    }

    const item = ITEM.exec(line);
    if (item) {
      i = listBlock(lines, i, out, depth);
      continue;
    }

    const para = [line];
    i += 1;
    while (i < lines.length && lines[i].trim() && !startsBlock(lines[i], lines[i + 1])) {
      para.push(lines[i]);
      i += 1;
    }
    const el = h('p');
    inline(para.map((l) => l.trim()).join('\n'), el, 0);
    out.append(el);
  }
}

/** A block of code with its language, basic colours and a button that copies it as it is. */
export function codeBlock(text, lang) {
  const code = h('code');
  code.append(highlight(text, lang));
  const pre = h('pre', { class: 'md-pre', tabIndex: 0 }, code);
  const said = h('span', { text: 'Copiar' });
  const copy = h('button', { type: 'button', class: 'md-copy', 'aria-label': 'Copiar el código', on: { click: async () => {
    const ok = await copyText(text);
    copy.classList.toggle('done', ok);
    said.textContent = ok ? 'Copiado' : 'No se pudo';
    setTimeout(() => {
      copy.classList.remove('done');
      said.textContent = 'Copiar';
    }, 1600);
  } } }, icon('copy'), said);
  return h('div', { class: 'md-code' }, h('div', { class: 'md-code-h' }, h('span', { class: 'md-lang', text: (lang || 'código').slice(0, 24) }), copy), pre);
}

function cells(line) {
  let row = line.trim();
  if (row.startsWith('|')) row = row.slice(1);
  if (row.endsWith('|') && !row.endsWith('\\|')) row = row.slice(0, -1);
  return row.split(/(?<!\\)\|/).map((c) => c.trim().replace(/\\\|/g, '|'));
}

function table(head, align, rows) {
  const cell = (tag, text, index) => {
    const el = h(tag, align[index] ? { class: 'md-' + align[index] } : null);
    inline(text || '', el, 0);
    return el;
  };
  return h('div', { class: 'md-table' },
    h('table', null,
      h('thead', null, h('tr', null, head.map((c, k) => cell('th', c, k)))),
      h('tbody', null, rows.map((row) => h('tr', null, head.map((_, k) => cell('td', row[k], k)))))));
}

function listBlock(lines, start, out, depth) {
  const first = ITEM.exec(lines[start]);
  const indent = first[1].length;
  const ordered = /\d/.test(first[2]);
  const list = h(ordered ? 'ol' : 'ul');
  if (ordered) {
    const from = parseInt(first[2], 10);
    if (from > 1 && from < 1e9) list.start = from;
  }
  let i = start;
  while (i < lines.length) {
    const m = ITEM.exec(lines[i]);
    if (!m || m[1].length > indent + 1 || m[1].length < indent || /\d/.test(m[2]) !== ordered) break;
    const content = m[1].length + m[2].length + 1;
    const body = [m[3]];
    i += 1;
    while (i < lines.length) {
      const line = lines[i];
      if (!line.trim()) {
        // A blank line stays inside the item only when more of the item follows it.
        const next = lines[i + 1];
        if (next != null && next.trim() && /^\s*/.exec(next)[0].length >= Math.min(content, indent + 2)) {
          body.push('');
          i += 1;
          continue;
        }
        break;
      }
      const lead = /^\s*/.exec(line)[0].length;
      if (lead <= indent + 1 && ITEM.test(line)) break;
      if (lead <= indent && startsBlock(line, lines[i + 1])) break;
      body.push(line.slice(Math.min(lead, content)));
      i += 1;
    }
    const li = h('li');
    const task = /^\[([ xX])\]\s+/.exec(body[0]);
    if (task) {
      body[0] = body[0].slice(task[0].length);
      li.className = 'md-task';
      li.append(h('span', { class: 'md-box' + (task[1] === ' ' ? '' : ' on'), 'aria-hidden': 'true' }, task[1] === ' ' ? null : icon('check')));
    }
    const simple = body.every((l) => l.trim() && !startsBlock(l, null));
    if (simple) inline(body.map((l) => l.trim()).join('\n'), li, 0);
    else blocks(body, li, depth + 1);
    list.append(li);
    while (i < lines.length && !lines[i].trim()) i += 1;      // blank lines between items
  }
  out.append(list);
  return i;
}

// -- inline --------------------------------------------------------------

const PUNCT = /[!-/:-@[-`{-~]/;
const WORD = /[\p{L}\p{N}]/u;

function inline(text, out, depth) {
  let buffer = '';
  const exhausted = {};      // delimiters with no closer left: never look again
  const flush = () => {
    if (buffer) {
      out.append(document.createTextNode(buffer));
      buffer = '';
    }
  };
  const closer = (delim, from) => {
    if (exhausted[delim]) return -1;
    let at = text.indexOf(delim, from + 1);      // at least one character between the two
    while (at !== -1) {
      const before = text[at - 1];
      const escaped = before === '\\' && text[at - 2] !== '\\';
      if (!escaped && !/\s/.test(before || ' ')) {
        if (delim.length === 1 && delim !== '`') {
          // A single * or _ must not be half of a double one, and _ must not sit inside a word.
          const after = text[at + 1] || '';
          if (after === delim || before === delim) {
            at = text.indexOf(delim, at + 2);
            continue;
          }
          if (delim === '_' && WORD.test(after)) {
            at = text.indexOf(delim, at + 1);
            continue;
          }
        }
        return at;
      }
      at = text.indexOf(delim, at + 1);
    }
    exhausted[delim] = true;
    return -1;
  };

  let i = 0;
  while (i < text.length) {
    const ch = text[i];

    if (ch === '\\') {
      const next = text[i + 1];
      if (next === '\n') {
        flush();
        out.append(h('br'));
        i += 2;
        continue;
      }
      if (next && PUNCT.test(next)) {
        buffer += next;
        i += 2;
        continue;
      }
    }

    if (ch === '\n') {
      if (OPTS.soft) {
        buffer = buffer.replace(/ +$/, '') + ' ';
        i += 1;
        continue;
      }
      buffer = buffer.replace(/ +$/, '');
      flush();
      out.append(h('br'));
      i += 1;
      continue;
    }

    if (ch === '`') {
      let run = 1;
      while (text[i + run] === '`') run += 1;
      const fence = '`'.repeat(run);
      let end = text.indexOf(fence, i + run);
      while (end !== -1 && (text[end + run] === '`' || text[end - 1] === '`')) end = text.indexOf(fence, end + 1);
      if (end !== -1) {
        flush();
        out.append(h('code', { text: text.slice(i + run, end).replace(/\n/g, ' ').replace(/^ (.+) $/, '$1') }));
        i = end + run;
        continue;
      }
      buffer += fence;
      i += run;
      continue;
    }

    if (ch === '!' && text[i + 1] === '[') {
      const link = readLink(text, i + 1);
      if (link) {
        flush();
        const url = safeHttpUrl(link.url);
        // a file of the same artefact or ticket, opened by the caller; never an address of the network
        const own = OPTS.image && !url ? OPTS.image(link.url, link.label) : null;
        const label = 'imagen' + (link.label ? ': ' + link.label : '');
        if (own instanceof Node) out.append(own);
        else if (url) out.append(anchor(url, [icon('image'), label], 'md-imglink'));
        else out.append(h('span', { class: 'md-noimg', text: '[' + label + ']' }));
        i = link.end;
        continue;
      }
    }

    if (ch === '[') {
      const link = readLink(text, i);
      if (link) {
        flush();
        const url = safeHttpUrl(link.url);
        const inside = !url && OPTS.link ? OPTS.link(link.url) : null;
        if (url && depth < MAX_DEPTH) {
          const a = anchor(url, []);
          inline(link.label, a, depth + 1);
          out.append(a);
        } else if (typeof inside === 'string' && inside.startsWith('#view=') && depth < MAX_DEPTH) {
          const a = h('a', { href: inside, class: 'md-inlink' });
          inline(link.label, a, depth + 1);
          out.append(a);
        } else if (OPTS.anchors && /^#[^\s#]{1,200}$/.test(link.url) && depth < MAX_DEPTH) {
          // no address: the app's own routes live in the hash, and a jump inside a document must not leave it
          const a = h('a', { class: 'md-jump', role: 'link', tabIndex: 0, data: { to: link.url.slice(1) } });
          inline(link.label, a, depth + 1);
          out.append(a);
        } else {
          inline(link.label, out, depth + 1);
        }
        i = link.end;
        continue;
      }
    }

    if (ch === '<') {
      const auto = /^<(https?:\/\/[^\s<>]+)>/.exec(text.slice(i, i + 2100));
      const url = auto && safeHttpUrl(auto[1]);
      if (url) {
        flush();
        out.append(anchor(url, [auto[1]]));
        i += auto[0].length;
        continue;
      }
    }

    if (ch === 'h' && (text.startsWith('http://', i) || text.startsWith('https://', i)) && !WORD.test(text[i - 1] || ' ')) {
      const bare = /^https?:\/\/[^\s<>\\]+/.exec(text.slice(i, i + 2100));
      if (bare) {
        let raw = bare[0];
        while (/[.,;:!?'"*_)\]]$/.test(raw) && !(raw.endsWith(')') && raw.split('(').length > raw.split(')').length - 1)) raw = raw.slice(0, -1);
        const url = safeHttpUrl(raw);
        if (url) {
          flush();
          out.append(anchor(url, [raw]));
          i += raw.length;
          continue;
        }
      }
    }

    if ((ch === '*' || ch === '_' || ch === '~') && depth < MAX_DEPTH) {
      const double = text[i + 1] === ch;
      const delim = double ? ch + ch : ch;
      const opens = text[i + delim.length] && !/\s/.test(text[i + delim.length])
        && !(ch === '_' && WORD.test(text[i - 1] || ' '))
        && !(ch === '~' && !double);
      if (opens) {
        const end = closer(delim, i + delim.length);
        if (end !== -1) {
          flush();
          const el = h(ch === '~' ? 'del' : double ? 'strong' : 'em');
          inline(text.slice(i + delim.length, end), el, depth + 1);
          out.append(el);
          i = end + delim.length;
          continue;
        }
      }
      buffer += delim;
      i += delim.length;
      continue;
    }

    buffer += ch;
    i += 1;
  }
  flush();
}

/** Read `[label](url "title")` starting at the `[`. Returns `{label, url, end}` or null. */
function readLink(text, start) {
  let depth = 0;
  let i = start;
  const limit = Math.min(text.length, start + 4000);
  for (; i < limit; i++) {
    const ch = text[i];
    if (ch === '\\') i += 1;
    else if (ch === '[') depth += 1;
    else if (ch === ']') {
      depth -= 1;
      if (depth === 0) break;
    }
  }
  if (depth !== 0 || text[i] !== ']' || text[i + 1] !== '(') return null;
  let j = i + 2;
  let parens = 1;
  for (; j < limit + 2100 && j < text.length; j++) {
    const ch = text[j];
    if (ch === '\\') j += 1;
    else if (ch === '\n') return null;
    else if (ch === '(') parens += 1;
    else if (ch === ')') {
      parens -= 1;
      if (parens === 0) break;
    }
  }
  if (parens !== 0) return null;
  let target = text.slice(i + 2, j).trim();
  const titled = /^(\S+)\s+["'(].*["')]$/.exec(target);
  if (titled) target = titled[1];
  if (target.startsWith('<') && target.endsWith('>')) target = target.slice(1, -1);
  return { label: text.slice(start + 1, i), url: target, end: j + 1 };
}

function anchor(url, kids, cls) {
  return h('a', { href: url, rel: 'noopener noreferrer', target: '_blank', class: cls || null }, kids);
}

/** A heading's anchor as GitHub writes it: lower case, punctuation out, a hyphen for each space. */
export function anchorOf(text) {
  return String(text || '').trim().toLowerCase().replace(/[^\p{L}\p{N}\s_-]/gu, '').replace(/\s+/g, '-');
}

/** Whether the anchor of a link (`#configuracion`, `#Configuraci%C3%B3n`) names this heading, accents or not. */
export function sameAnchor(target, heading) {
  let wanted = String(target || '');
  try {
    wanted = decodeURIComponent(wanted);
  } catch { /* as it is */ }
  const bare = (x) => anchorOf(x).normalize('NFD').replace(/\p{M}+/gu, '');
  return anchorOf(wanted) === anchorOf(heading) || bare(wanted) === bare(heading);
}
