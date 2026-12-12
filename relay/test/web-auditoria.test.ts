// What the audit of the web client found in the Artefactos tab and its viewer (T-042), each as a test that failed
// before its fix: a CSV that draws without end, regular expressions that take quadratic (or cubic) time on hostile
// text, what the isolated preview let through (CSS escapes, `url()` in SVG attributes, SMIL, the marks the painter
// uses, names that shadow the document's own methods), what forgetting the phone left behind, the note of a
// publication (only on its main row) and the links inside a document. The rest is walked in Chrome
// (relay/test/e2e/recorrido.mjs).

import { before, test } from "node:test";
import assert from "node:assert/strict";
import { FakeElement, byClass, byTag, elements, install } from "./fake-dom.ts";

let T: any;
let P: any;
let K: any;
let A: any;
let markdown: any;
let M: any;
let highlight: any;

before(async () => {
  install();
  // @ts-ignore: plain JS modules of the web client
  T = await import("../web/tabla.js");
  // @ts-ignore
  P = await import("../web/preview.js");
  // @ts-ignore
  K = await import("../web/keys.js");
  // @ts-ignore
  A = await import("../web/artefactos.js");
  // @ts-ignore
  M = await import("../web/md.js");
  markdown = M.markdown;
  // @ts-ignore
  ({ highlight } = await import("../web/code.js"));
});

/** How long `fn` takes, in milliseconds. */
function took(fn: () => unknown) {
  const t0 = performance.now();
  fn();
  return performance.now() - t0;
}

// -- A1: a CSV is drawn within bounds, and says how much of it is shown ------------------------------------------

test("a CSV of hundreds of columns draws a bounded number of cells and says how much it shows", () => {
  const cols = 400;
  const rows = 500;
  const line = (r: number) => Array.from({ length: cols }, (_, c) => (r < 0 ? "c" + c : String(r * c))).join(",");
  const text = [line(-1), ...Array.from({ length: rows }, (_, r) => line(r))].join("\n");
  const shape = T.shapeCsv("ancha.csv", text);
  assert.ok(shape.width <= T.COLS_MAX, `columnas dibujadas: ${shape.width}`);
  assert.ok(shape.width * shape.rows.length <= T.CELLS_MAX, `celdas dibujadas: ${shape.width * shape.rows.length}`);
  assert.equal(shape.totalCols, cols);
  assert.equal(shape.totalRows, rows);
  const said = T.csvSummary(shape);
  assert.match(said, /500 filas · 400 columnas/);
  assert.match(said, new RegExp(`se muestran las primeras ${shape.rows.length} filas y ${T.COLS_MAX} columnas`));
});

test("one line of a CSV with 200 000 separators keeps only the columns it shows", () => {
  const shape = T.shapeCsv("una.csv", "a" + ",b".repeat(200000));
  assert.ok(shape.head.length <= T.COLS_MAX, `celdas guardadas: ${shape.head.length}`);
  assert.equal(shape.totalCols, 200001);
  assert.match(T.csvSummary(shape), /200001 columnas · se muestran las primeras \d+ columnas/);
});

test("a CSV within the bounds shows whole, as before", () => {
  const shape = T.shapeCsv("ocupacion.csv", "día;sala;ocupación\n1;A;80 %\n2;B;75 %\n");
  assert.equal(shape.width, 3);
  assert.equal(shape.rows.length, 2);
  assert.deepEqual(shape.numeric, [true, false, true]);
  assert.equal(T.csvSummary(shape), "2 filas · 3 columnas");
});

// -- M1: a CSS value is judged in linear time, and an escape does not hide a url( ------------------------------

test("cssValueKept stays fast on a hostile value", () => {
  for (const value of ["url(".repeat(20000), 'url("'.repeat(20000), "url(data:image/png,".repeat(5000), "url( ".repeat(20000)]) {
    const ms = took(() => P.cssValueKept(value));
    assert.ok(ms < 100, `«${value.slice(0, 12)}…» (${value.length}): ${Math.round(ms)} ms`);
  }
});

test("a CSS value with a backslash is not kept: an escape writes url( another way", () => {
  for (const value of ["u\\72l(/notices)", "\\75 rl(/notices)", "url(/x\\)", "image-s\\65t(/x 1x)", 'url("data:image/png,\\")']) {
    assert.equal(P.cssValueKept(value), false, value);
  }
  assert.equal(P.cssValueKept("url(data:image/png;base64,AAAA)"), true);
  assert.equal(P.cssValueKept('URL( "data:image/svg+xml,%3Csvg%3E" )'), true);
  assert.equal(P.cssValueKept("red"), true);
  assert.equal(P.cssValueKept("1px solid #333"), true);
  assert.equal(P.cssValueKept("url(/notices)"), false);
  assert.equal(P.cssValueKept("url(data:image/png,x) url(/y)"), false);
  assert.equal(P.cssValueKept("url(data:text/html,x)"), false);
  assert.equal(P.cssValueKept("image-set(url(data:image/png,x) 1x)"), false);
  assert.equal(P.cssValueKept("url(data:image/png,x"), false);
});

// -- M2: colouring code takes linear time, whatever the text --------------------------------------------------------

const hostile = (scale: number): [string, string][] => [
  ["css", "a-".repeat(1000 * scale)],
  ["css", "texto sin llaves ".repeat(2000 * scale)],
  ["css", "1".repeat(16000 * scale) + "a"],
  ["js", "1".repeat(16000 * scale) + "a"],
  ["yaml", "a.".repeat(8000 * scale)],
  ["toml", "a.".repeat(8000 * scale)],
  ["html", "a:".repeat(8000 * scale)],
];

function colourFast(cases: [string, string][], budget: number) {
  const slow = [];
  for (const [lang, text] of cases) {
    // the best of three: a cold first run beside the other test files is not what this measures
    const ms = Math.min(...[0, 1, 2].map(() => took(() => highlight(text, lang))));
    if (ms >= budget) slow.push(`${lang} «${text.slice(0, 10)}…» (${text.length}): ${Math.round(ms)} ms`);
  }
  assert.deepEqual(slow, []);
}

test("hostile code of a few thousand characters is coloured fast", () => {
  colourFast(hostile(1), 100);
});

test("hostile code up to the colouring limit is coloured fast", () => {
  const limit = 79000;
  colourFast(hostile(1).map(([lang, text]) => [lang, text.repeat(Math.ceil(limit / text.length)).slice(0, limit)]), 500);
});

test("the colours stay where they were: keys, tags, numbers", () => {
  const spans = (text: string, lang: string) => {
    const frag = highlight(text, lang);
    return elements(frag).map((e: FakeElement) => e.className.replace("hl-", "") + ":" + e.textContent);
  };
  assert.deepEqual(spans(".nota a { color: red; margin: 0 4px; }", "css"), ["tag:.nota", "tag:a", "key:color", "key:margin", "num:0", "num:4px"]);
  assert.deepEqual(spans("nombre: valor\nlista.de-cosas: 3", "yaml"), ["key:nombre", "key:lista.de-cosas", "num:3"]);
  assert.deepEqual(spans("[tabla]\nclave.sub = 0x1F", "toml"), ["key:[tabla]", "key:clave.sub", "num:0x1F"]);
  assert.deepEqual(spans('<a href="x" data-y=1>', "html"), ["tag:<a", "key:href", 'str:"x"', "key:data-y", "tag:>"]);
  assert.deepEqual(spans("let n = 1_000.5e-3;", "js"), ["kw:let", "num:1_000.5e-3"]);
});

// -- M3: what the isolated preview keeps of a page ----------------------------------------------------------------

/** An element built as DOMParser builds it: attributes set raw (also the ones the fake DOM refuses to set). */
function el(tag: string, attrs: Record<string, string> = {}, ...kids: FakeElement[]) {
  const e = new FakeElement(tag);
  e.localName = tag;    // SVG keeps the case of its names (animateMotion)
  for (const [k, v] of Object.entries(attrs)) e.attributes.set(k, v);
  e.append(...kids);
  return e;
}

function inert(...kids: FakeElement[]) {
  const body = el("body", {}, ...kids);
  const html = el("html", { lang: "es" }, el("head"), body);
  return { documentElement: html, body, querySelectorAll: (sel: string) => byTag(html, sel) };
}

const attrsOf = (e: FakeElement) => [...e.attributes.keys()];

test("clean: SVG attributes that would fetch with url() go; a jump inside the page stays", () => {
  const fetching = ["fill", "stroke", "filter", "mask", "clip-path", "marker-start", "marker-mid", "marker-end", "cursor"];
  const shapes = fetching.map((name) => el("rect", { [name]: "url(/notices#a)", id: "r-" + name }));
  const local = el("rect", { fill: "url(#degradado)", stroke: "url( '#borde' )", mask: "red" });
  const escaped = el("rect", { fill: "u\\72l(/notices)", stroke: "red" });
  const doc = inert(el("svg", {}, ...shapes, local, escaped));
  P.clean(doc, null);
  for (const [k, shape] of shapes.entries()) assert.deepEqual(attrsOf(shape), ["id"], fetching[k]);
  assert.deepEqual(attrsOf(local).sort(), ["fill", "mask", "stroke"]);
  assert.deepEqual(attrsOf(escaped), ["stroke"]);
});

test("clean: SMIL animations go, whatever the case of their name", () => {
  const names = ["set", "animate", "animateMotion", "animateTransform", "discard", "mpath", "SET", "AnimateMotion"];
  const link = el("a", {}, ...names.map((n) => el(n, { attributeName: "href", to: "/notices" })), el("rect", { width: "10" }));
  const doc = inert(el("svg", {}, link));
  P.clean(doc, null);
  assert.deepEqual(link.children.map((c) => c.localName), ["rect"]);
});

test("clean: the painter's own marks cannot come in the page", () => {
  const img = el("img", { "data-orq-i": "0", "data-orq-s": "0", "data-orq-x": "1", "data-color": "rojo", alt: "logo" });
  const doc = inert(img);
  const shown = P.clean(doc, null);
  assert.deepEqual(attrsOf(img).sort(), ["alt", "data-color"]);
  assert.equal(shown.wanted.length, 0);
});

test("clean: a name that would shadow the document's own methods goes", () => {
  const img = el("img", { name: "querySelectorAll", alt: "a" });
  const form = el("form", { name: "adoptedStyleSheets" });
  const embedLike = el("div", { name: "importNode" });
  const doc = inert(img, form, embedLike);
  P.clean(doc, null);
  for (const e of [img, form, embedLike]) assert.ok(!e.hasAttribute("name"), e.localName);
});

test("clean: what it already took out stays out (scripts, handlers, addresses)", () => {
  const script = el("script");
  const a = el("a", { href: "https://ejemplo.invalid/", onclick: "x()" });
  const pic = el("img", { src: "https://ejemplo.invalid/a.png", srcset: "/b.png 1x" });
  const doc = inert(script, a, pic);
  P.clean(doc, null);
  assert.equal(byTag(doc.documentElement, "script").length, 0);
  assert.deepEqual(attrsOf(a), ["title"]);
  assert.deepEqual(attrsOf(pic), []);
});

test("clean: what a page may show stays (inline styles with data: images, inline SVG images, data-*)", () => {
  const box = el("div", { style: "background: url(data:image/png;base64,AAAA)", "data-color": "rojo", title: "url( en un texto )" });
  const pic = el("img", { src: "data:image/svg+xml,%3Csvg%3E%3Crect fill='url(%23a)'/%3E%3C/svg%3E", alt: "a" });
  const doc = inert(box, pic);
  const shown = P.clean(doc, null);
  assert.deepEqual(shown.styled.map(([, css]: [unknown, string]) => css), ["background: url(data:image/png;base64,AAAA)"]);
  assert.deepEqual(attrsOf(box), ["data-color"]);
  assert.deepEqual(attrsOf(pic).sort(), ["alt", "src"]);
});

test("the frame's own policy forbids, by name, everything the page does not need", () => {
  const policy = P.KEEP_POLICY;
  for (const rule of ["default-src 'none'", "style-src 'none'", "connect-src 'none'", "frame-src 'none'", "object-src 'none'",
    "base-uri 'none'", "form-action 'none'", "img-src data: blob:"]) {
    assert.ok(policy.includes(rule), rule);
  }
});

// -- M4: forgetting the phone, or a session, takes what was kept of it ----------------------------------------------

function fakeIo(kv: Record<string, unknown>, ls: Record<string, string>) {
  const store = new Map(Object.entries(kv));
  const local = new Map(Object.entries(ls));
  const storage = {
    get length() { return local.size; },
    key: (n: number) => [...local.keys()][n] ?? null,
    getItem: (k: string) => local.get(k) ?? null,
    removeItem: (k: string) => { local.delete(k); },
  };
  return { store, local, io: { keys: async () => [...store.keys()], del: async (k: string) => { store.delete(k); }, storage } };
}

test("forgetting the phone takes the kept index and the «nuevo» marks of every session", async () => {
  const { store, local, io } = fakeIo({ device: 1, pending: 1, house: 1, pass: 1, last: 1, "artefactos:aaa": {}, "artefactos:bbb": {} },
    { "orq.vistos.aaa": "{}", "orq.vistos.bbb": "{}", "orq.sid": "aaa", "orq.tema": "claro" });
  await K.forget(io);
  assert.deepEqual([...store.keys()], ["last"]);
  assert.deepEqual([...local.keys()], ["orq.sid", "orq.tema"]);
});

test("taking a session out of the list takes its kept index and its «nuevo» marks, and no other's", async () => {
  const { store, local, io } = fakeIo({ device: 1, "artefactos:aaa": {}, "artefactos:bbb": {} },
    { "orq.vistos.aaa": "{}", "orq.vistos.bbb": "{}" });
  await K.forgetSession("aaa", io);
  assert.deepEqual([...store.keys()], ["device", "artefactos:bbb"]);
  assert.deepEqual([...local.keys()], ["orq.vistos.bbb"]);
  await K.forgetSession("", io);
  assert.deepEqual([...store.keys()], ["device", "artefactos:bbb"]);
});

// -- the note of a publication is only on its main row (protocol §5, T-041 B5) -------------------------------------

test("a publication's card carries its note even when its main row is not the first", () => {
  const row = (name: string, main: boolean) => ({ name, file: name, title: "Plan", type: "text", bytes: 1, at: 1, version: 1, attachment: !main,
    origin: { kind: "maestro", id: "A-009", title: "Plan", by: "maestro", main, ...(main ? { note: "Léelo antes del viernes." } : {}) } });
  const [card] = A.cards([row("esquema.png", false), row("plan.md", true)]);
  assert.equal(card.lead.name, "plan.md");
  assert.equal(card.origin.note, "Léelo antes del viernes.");
});

// -- B5: a link to a section of the same document ---------------------------------------------------------------------

test("a link to a section of the same document is a jump, not plain text", () => {
  const md = markdown("Lo que puede fallar está en [los riesgos](#riesgos) y en [el anexo](#anexo-glosario).\n\n## Riesgos\n\n## Anexo: glosario", { anchors: true });
  const jumps = byClass(md, "md-jump");
  assert.deepEqual(jumps.map((j: FakeElement) => [j.textContent, j.dataset.to]), [["los riesgos", "riesgos"], ["el anexo", "anexo-glosario"]]);
  assert.ok(jumps.every((j: FakeElement) => !j.hasAttribute("href")));
  // without the option (a chat message), it stays text, as before
  assert.equal(byClass(markdown("[x](#riesgos)"), "md-jump").length, 0);
});

test("a section is found by its anchor as a person writes it, accents or not", () => {
  assert.equal(M.anchorOf("Riesgos"), "riesgos");
  assert.equal(M.anchorOf("Anexo: glosario"), "anexo-glosario");
  assert.equal(M.anchorOf("  Preguntas   abiertas "), "preguntas-abiertas");
  assert.ok(M.sameAnchor("configuracion", "Configuración"));
  assert.ok(M.sameAnchor("Configuraci%C3%B3n", "Configuración"));
  assert.ok(!M.sameAnchor("riesgo", "Riesgos"));
});

// -- every module of the client opens without network: the service worker keeps it --------------------------------

test("the service worker keeps every module of the client (a new one, like tabla.js, too)", async () => {
  const { readdirSync, readFileSync } = await import("node:fs");
  const { join, relative } = await import("node:path");
  const { fileURLToPath } = await import("node:url");
  const web = fileURLToPath(new URL("../web/", import.meta.url));
  const shell = new Set([...readFileSync(join(web, "sw.js"), "utf8").matchAll(/'([^']+\.js)'/g)].map((m) => m[1]));
  const modules = (readdirSync(web, { recursive: true }) as string[]).map((f) => relative(web, join(web, f)).replace(/\\/g, "/"))
    .filter((f) => f.endsWith(".js") && f !== "sw.js");
  assert.deepEqual(modules.filter((f) => !shell.has(f)), []);
});
