// Basic syntax colouring for code in documents and previews: comments, strings, numbers, keywords, tags and
// keys, in a few families of languages. It only splits text into spans: every piece is a text node, nothing is
// ever read as HTML. Past HIGHLIGHT_MAX characters the code is shown plain (colouring is a comfort, not a must).

import { h } from './dom.js';

const HIGHLIGHT_MAX = 80000;

const C_LIKE = 'abstract async await break case catch class const continue debugger default delete do else enum export extends final finally for from function get goto if implements import in instanceof interface let namespace new of override package private protected public readonly return set static struct super switch this throw try type typeof using var virtual void volatile while with yield fn func go impl match mod mut pub crate trait where loop unsafe defer select chan map range';
const PY = 'and as assert async await break class continue def del elif else except finally for from global if import in is lambda nonlocal not or pass raise return try while with yield match case self';
const SH = 'if then else elif fi for while until do done case esac function in return local export source echo set unset shift exit cd';
const PS = 'begin break catch class continue data do dynamicparam else elseif end exit filter finally for foreach from function if in param process return switch throw trap try until using var while';
const SQL = 'select from where and or not insert into values update set delete create table index view drop alter add join left right inner outer on group by order having limit offset as distinct union all null is in exists between like primary key references foreign default unique';
const LITERALS = 'true false null undefined none nil True False None NaN Infinity';

const words = (list) => new Set(list.split(/\s+/));

// Every rule is tried at every position the colouring reaches, so none may look ahead without bound: a word, a
// number or a key is at most 64 characters, what follows a CSS key or selector is looked at for 400 at most, and
// `(?=(x+))\1` takes a run whole without trying it shorter (a hostile `a-a-a-…` of css went cubic before).

const STR_D = /"(?:[^"\\\n]|\\.)*"?/y;
const STR_S = /'(?:[^'\\\n]|\\.)*'?/y;
const STR_B = /`(?:[^`\\]|\\.)*`?/y;
const NUM = /-?(?:0x[0-9a-fA-F_]{1,64}|\d[\d_]{0,63}(?:\.\d{1,64})?(?:[eE][+-]?\d{1,8})?)\b/y;
const WORD = /[A-Za-z_$][\w$]*/y;
const COM_LINE = /\/\/[^\n]*/y;
const COM_BLOCK = /\/\*[\s\S]*?(?:\*\/|$)/y;
const COM_HASH = /#[^\n]*/y;
const COM_SQL = /--[^\n]*/y;

/** Each family: the rules tried at every position, in order, and its keywords. */
const FAMILIES = {
  c: { rules: [['com', COM_BLOCK], ['com', COM_LINE], ['str', STR_D], ['str', STR_S], ['str', STR_B], ['num', NUM]], kw: words(C_LIKE) },
  py: { rules: [['com', COM_HASH], ['str', /("""|''')[\s\S]*?(?:\1|$)/y], ['str', STR_D], ['str', STR_S], ['num', NUM]], kw: words(PY) },
  sh: { rules: [['com', COM_HASH], ['str', STR_D], ['str', STR_S], ['var', /\$\{?[\w@#?*!-]+\}?/y], ['num', NUM]], kw: words(SH) },
  ps: { rules: [['com', /<#[\s\S]*?(?:#>|$)/y], ['com', COM_HASH], ['str', STR_D], ['str', STR_S], ['var', /\$[\w:]+/y], ['num', NUM]], kw: words(PS) },
  sql: { rules: [['com', COM_SQL], ['com', COM_BLOCK], ['str', STR_S], ['str', STR_D], ['num', NUM]], kw: words(SQL), fold: true },
  json: { rules: [['key', /"(?:[^"\\\n]|\\.)*"(?=\s*:)/y], ['str', STR_D], ['num', NUM]], kw: new Set() },
  yaml: { rules: [['com', COM_HASH], ['key', /[\w.-]{1,64}(?=[ \t]{0,16}:(\s|$))/y], ['str', STR_D], ['str', STR_S], ['num', NUM]], kw: new Set() },
  toml: { rules: [['com', COM_HASH], ['key', /^\s*\[[^\]\n]*\]/my], ['key', /[\w.-]{1,64}(?=[ \t]{0,16}=)/y], ['str', /("""|''')[\s\S]*?(?:\1|$)/y], ['str', STR_D], ['str', STR_S], ['num', NUM]], kw: new Set() },
  css: { rules: [['com', COM_BLOCK], ['str', STR_D], ['str', STR_S], ['key', /(?=([\w-]{1,64}))\1(?=\s{0,16}:[^;{}]{0,400}[;}])/y], ['num', /-?\d[\d.]{0,63}(?:px|em|rem|%|vh|vw|s|ms|deg|fr)?\b/y], ['tag', /[.#]?(?=([A-Za-z][\w-]{0,63}))\1(?=[^;{}]{0,400}\{)/y]], kw: new Set() },
  ml: { rules: [['com', /<!--[\s\S]*?(?:-->|$)/y], ['tag', /<\/?[A-Za-z][\w:-]*|\/?>/y], ['key', /[A-Za-z_:][\w:.-]{0,63}(?==)/y], ['str', STR_D], ['str', STR_S]], kw: new Set() },
};

const LANGS = {
  js: 'c', javascript: 'c', mjs: 'c', cjs: 'c', jsx: 'c', ts: 'c', typescript: 'c', tsx: 'c', java: 'c', kotlin: 'c', kt: 'c',
  c: 'c', h: 'c', cpp: 'c', 'c++': 'c', cc: 'c', cs: 'c', csharp: 'c', 'c#': 'c', go: 'c', rust: 'c', rs: 'c', swift: 'c',
  dart: 'c', php: 'c', scala: 'c', shader: 'c', glsl: 'c', hlsl: 'c', gdscript: 'py',
  py: 'py', python: 'py', rb: 'py', ruby: 'py',
  sh: 'sh', bash: 'sh', shell: 'sh', zsh: 'sh', console: 'sh',
  ps1: 'ps', powershell: 'ps', pwsh: 'ps',
  sql: 'sql',
  json: 'json', jsonc: 'c', json5: 'c',
  yaml: 'yaml', yml: 'yaml',
  toml: 'toml', ini: 'toml', cfg: 'toml',
  css: 'css', scss: 'css', less: 'css',
  html: 'ml', htm: 'ml', xml: 'ml', svg: 'ml', vue: 'ml',
};

/** The family for a fence's language or a file's extension; `diff` and `''` are handled apart. */
export function familyOf(lang) {
  const key = String(lang || '').toLowerCase().replace(/^\./, '');
  return LANGS[key] || '';
}

/** The code as a fragment of spans (`hl-com`, `hl-str`, `hl-num`, `hl-kw`, `hl-lit`, `hl-key`, `hl-tag`, `hl-var`,
 *  `hl-add`, `hl-del`, `hl-meta`) and text nodes. */
export function highlight(text, lang) {
  const frag = document.createDocumentFragment();
  const code = String(text == null ? '' : text);
  const key = String(lang || '').toLowerCase();
  if (key === 'diff' || key === 'patch') {
    for (const line of code.split('\n')) {
      const cls = /^(\+\+\+|---|@@|diff |index )/.test(line) ? 'hl-meta' : line.startsWith('+') ? 'hl-add' : line.startsWith('-') ? 'hl-del' : '';
      frag.append(cls ? h('span', { class: cls, text: line }) : document.createTextNode(line), '\n');
    }
    if (frag.lastChild) frag.lastChild.remove();
    return frag;
  }
  const family = FAMILIES[familyOf(key)];
  if (!family || code.length > HIGHLIGHT_MAX) {
    frag.append(code);
    return frag;
  }
  const literals = words(LITERALS);
  let plain = '';
  const flush = () => {
    if (plain) frag.append(document.createTextNode(plain));
    plain = '';
  };
  let i = 0;
  while (i < code.length) {
    let hit = null;
    for (const [cls, rule] of family.rules) {
      rule.lastIndex = i;
      const m = rule.exec(code);
      if (m && m[0].length) {
        hit = [cls, m[0]];
        break;
      }
    }
    if (!hit) {
      const prev = code[i - 1] || ' ';
      if (/[A-Za-z_$]/.test(code[i]) && !/[\w$]/.test(prev)) {
        WORD.lastIndex = i;
        const m = WORD.exec(code);
        const word = m[0];
        const probe = family.fold ? word.toLowerCase() : word;
        if (family.kw.has(probe)) hit = ['kw', word];
        else if (literals.has(word) && familyOf(key) !== 'ml') hit = ['lit', word];
        else if (code[i + word.length] === '(' && familyOf(key) !== 'ml') hit = ['fn', word];
        else {
          plain += word;
          i += word.length;
          continue;
        }
      }
    }
    if (hit) {
      flush();
      frag.append(h('span', { class: 'hl-' + hit[0], text: hit[1] }));
      i += hit[1].length;
    } else {
      plain += code[i];
      i += 1;
    }
  }
  flush();
  return frag;
}

/** Copy text: the clipboard API where it may, and the old way where it may not (an http page, an old WebView). */
export async function copyText(text) {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch { /* the old way below */ }
  const area = document.createElement('textarea');
  area.value = text;
  area.setAttribute('readonly', '');
  area.style.position = 'fixed';
  area.style.opacity = '0';
  document.body.append(area);
  area.select();
  let ok = false;
  try {
    ok = document.execCommand('copy');
  } catch {
    ok = false;
  }
  area.remove();
  return ok;
}
