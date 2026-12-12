// A web page an agent or the Maestro left (a preview), painted for real but isolated.
//
// How it is isolated, and why this way (measured in Chrome with the app's own policy, 2026-12-11):
// - It goes in an `<iframe sandbox="allow-same-origin">`: no scripts (no `allow-scripts`), no forms, no popups, no
//   navigating the app. `allow-same-origin` without `allow-scripts` lets nothing run inside; it lets *this* page
//   fill the frame and hand it its styles.
// - The page's text is never parsed in a live document: `DOMParser` makes an inert one (nothing loads, nothing
//   runs), `clean` keeps only what can be shown, and the result is copied into the frame.
// - Nothing reaches the network. The frame inherits the app's policy (relay/src/http.ts `staticCsp`, and the same in
//   android/…/WebAssets.java) and gets a stricter one of its own before anything else (`KEEP_POLICY`: only `data:`
//   and `blob:` images). Addresses are taken out of every attribute but images inlined in the page (`data:`) and
//   files of the same artefact, which the app opens from the relay like any delivery and hands over as `blob:`.
// - Styles: the app's policy forbids inline styles (`<style>`, `style=""`), so they are read here and given to the
//   frame through the CSSOM (a sheet built in the frame, `style.cssText`), with every `url()` that is not `data:`
//   taken out.
// A frame without `allow-same-origin` would keep its styles out (the inherited policy blocks them and nobody could
// hand them over): the page would show without its look. Where any of this is missing (`sandbox`, `DOMParser`,
// constructed sheets), the page is only shown as code (views/entregas.js).

// compared in lower case: SVG keeps the case of its names (`animateMotion`)
const DROP = new Set(['script', 'iframe', 'frame', 'frameset', 'object', 'embed', 'applet', 'base', 'meta', 'link',
  'portal', 'fencedframe', 'noscript', 'template', 'slot', 'style', 'title',
  // SMIL: it changes attributes with no script (`<set attributeName="href" to="…">` gives a link back its address)
  'set', 'animate', 'animatemotion', 'animatetransform', 'animatecolor', 'discard', 'mpath']);
const URL_ATTRS = new Set(['src', 'href', 'xlink:href', 'srcset', 'poster', 'background', 'action', 'formaction', 'data',
  'codebase', 'cite', 'longdesc', 'lowsrc', 'dynsrc', 'ping', 'manifest', 'icon', 'profile', 'archive', 'classid',
  'usemap', 'imagesrcset', 'attributionsrc', 'itemtype']);
// SVG attributes read as CSS: an escape is refused in them as in a style (cssValueKept)
const PAINT_ATTRS = new Set(['fill', 'stroke', 'filter', 'mask', 'clip-path', 'marker', 'marker-start', 'marker-mid',
  'marker-end', 'cursor']);
/** `url(#id)`: a gradient, a pattern or a clip of the page itself. */
const LOCAL_URL = /^\s*url\(\s*(['"]?)#[\w.:-]{1,128}\1\s*\)\s*$/i;
/** Whatever in a value could fetch: `url(`, `image-set(`, `src(`. */
const FETCHES = /url\s*\(|image-set\s*\(|src\s*\(/i;
// The styles reach the frame through the CSSOM, which no policy governs: `style-src 'none'` keeps out any other way.
export const KEEP_POLICY = "default-src 'none'; img-src data: blob:; media-src data: blob:; font-src data:; style-src 'none'; "
  + "connect-src 'none'; frame-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'";

/** Whether this browser can show a page isolated as above. */
export function canIsolate() {
  try {
    const frame = document.createElement('iframe');
    return 'sandbox' in frame && typeof DOMParser === 'function' && typeof CSSStyleSheet === 'function'
      && 'replaceSync' in CSSStyleSheet.prototype && 'adoptedStyleSheets' in Document.prototype;
  } catch {
    return false;
  }
}

/** An image inlined in the page itself: the only address an attribute may keep as it came. */
export function inlineImage(value) {
  return /^\s*data:image\/(png|jpe?g|gif|webp|avif|bmp|svg\+xml)[;,]/i.test(String(value || ''));
}

const INLINE_DATA = /^\s*['"]?\s*data:(image|font|application\/(x-)?font)[\w.+/-]{0,64}[;,]/i;

/**
 * Whether a CSS value may stay: no `url()` but inlined `data:` ones, none of the other ways to fetch, and no
 * backslash (an escape writes `url(` another way: `u\72l(`). In one pass: what it looks at never grows with the
 * value's length (a hostile value of thousands of `url(` is judged as fast as a short one).
 */
export function cssValueKept(value) {
  const text = String(value || '');
  if (text.includes('\\')) return false;
  const lower = text.toLowerCase();
  if (lower.includes('image-set(') || lower.includes('element(') || lower.includes('src(')) return false;
  let at = lower.indexOf('url(');
  while (at !== -1) {
    const close = lower.indexOf(')', at + 4);
    if (close === -1 || !INLINE_DATA.test(text.slice(at + 4, Math.min(close, at + 4 + 96)))) return false;
    at = lower.indexOf('url(', close + 1);
  }
  return true;
}

/**
 * The parts of an inert document that may be shown. `resolve(target)` names a file of the same artefact for a
 * relative image (or null). Returns `{body, lang, dir, css: [text], styled: [[node, cssText]], wanted: [[img, name]]}`.
 */
export function clean(doc, resolve) {
  const css = [];
  for (const style of doc.querySelectorAll('style')) css.push(style.textContent || '');
  const wanted = [];
  const styled = [];
  const walk = (el) => {
    for (const child of [...el.children]) {
      const tag = String(child.localName || '').toLowerCase();
      if (DROP.has(tag)) {
        child.remove();
        continue;
      }
      for (const attr of [...child.attributes]) {
        const name = attr.name.toLowerCase();
        const value = attr.value;
        if (name.startsWith('on') || name === 'srcdoc' || name === 'target' || name === 'http-equiv' || name === 'nonce'
          || name === 'autofocus' || name === 'is'
          // the painter's own marks (paint), and a name that would shadow the document's methods (`document.images`)
          || name.startsWith('data-orq-') || name === 'name'
          || (name !== 'style' && !URL_ATTRS.has(name) && FETCHES.test(value) && !LOCAL_URL.test(value)) || (PAINT_ATTRS.has(name) && value.includes('\\'))) {
          child.removeAttribute(attr.name);
        } else if (name === 'style') {
          styled.push([child, value]);
          child.removeAttribute(attr.name);
        } else if (URL_ATTRS.has(name)) {
          if ((name === 'href' || name === 'xlink:href') && value.trim().startsWith('#')) continue;     // a jump inside
          if ((name === 'src' || name === 'href' || name === 'xlink:href') && (tag === 'img' || tag === 'image') && inlineImage(value)) continue;
          const own = name === 'src' && tag === 'img' && resolve ? resolve(value) : null;
          child.removeAttribute(attr.name);
          if (own) wanted.push([child, own]);
          if (name === 'href' && tag === 'a') child.setAttribute('title', 'Enlace desactivado en la vista previa: ' + value.slice(0, 200));
        }
      }
      walk(child);
    }
  };
  walk(doc.documentElement);
  return { body: doc.body, lang: doc.documentElement.getAttribute('lang') || '', dir: doc.documentElement.getAttribute('dir') || '', css, styled, wanted };
}

function scrub(style) {
  for (let k = style.length - 1; k >= 0; k--) {
    const prop = style[k];
    if (!cssValueKept(style.getPropertyValue(prop))) style.removeProperty(prop);
  }
}

function scrubRules(rules) {
  for (let k = rules.length - 1; k >= 0; k--) {
    const rule = rules[k];
    if (rule.style) scrub(rule.style);
    if (rule.cssRules) scrubRules(rule.cssRules);
  }
}

/**
 * Paint `text` (a whole page) in `frame`, which must already be in the document with its sandbox. `resolve` as in
 * `clean`; `open(name)` gives a promise of a `blob:` address for a file of the same artefact.
 */
export function paint(frame, text, { resolve = null, open = null } = {}) {
  const doc = frame.contentDocument;
  const win = frame.contentWindow;
  if (!doc || !win || !doc.head || !doc.body) throw new Error('el marco aislado no se dejó preparar');
  // the document's own methods, from its prototype: an element the page names (`<img name="querySelectorAll">`)
  // shadows them on the document itself (clean takes `name` out; this does not count on it)
  const D = win.Document.prototype;
  const find = (selector) => D.querySelectorAll.call(doc, selector);
  const body = () => Object.getOwnPropertyDescriptor(D, 'body').get.call(doc);
  const meta = doc.createElement('meta');
  meta.httpEquiv = 'Content-Security-Policy';
  meta.content = KEEP_POLICY;
  doc.head.append(meta);
  const inert = new DOMParser().parseFromString(String(text || ''), 'text/html');
  const shown = clean(inert, resolve);
  if (shown.lang) doc.documentElement.setAttribute('lang', shown.lang);
  if (shown.dir) doc.documentElement.setAttribute('dir', shown.dir);
  const sheets = [];
  for (const source of shown.css) {
    const sheet = new win.CSSStyleSheet();
    try {
      sheet.replaceSync(source);          // @import is ignored by replaceSync: nothing is fetched
      scrubRules(sheet.cssRules);
      sheets.push(sheet);
    } catch { /* a sheet that does not parse is left out */ }
  }
  // the inline styles and the images go with the copies, found again by a mark
  shown.styled.forEach(([node], k) => node.setAttribute('data-orq-s', String(k)));
  shown.wanted.forEach(([node], k) => node.setAttribute('data-orq-i', String(k)));
  body().replaceWith(D.importNode.call(doc, shown.body, true));
  for (const node of find('[data-orq-s]')) {
    const css = (shown.styled[Number(node.getAttribute('data-orq-s'))] || [])[1] || '';
    node.removeAttribute('data-orq-s');
    node.style.cssText = css;
    scrub(node.style);
  }
  Object.getOwnPropertyDescriptor(D, 'adoptedStyleSheets').set.call(doc, sheets);
  const pending = [];
  for (const node of find('[data-orq-i]')) {
    const name = (shown.wanted[Number(node.getAttribute('data-orq-i'))] || [])[1];
    node.removeAttribute('data-orq-i');
    if (name && open) {
      pending.push(Promise.resolve(open(name)).then((url) => {
        if (typeof url === 'string' && url.startsWith('blob:')) node.setAttribute('src', url);
      }).catch(() => {}));
    }
  }
  return Promise.all(pending);
}
