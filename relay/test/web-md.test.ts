// The Markdown the phone reads (relay/web/md.js), on a small fake DOM (fake-dom.ts): task lists, callouts,
// tables, code with its copy button, and the two promises of the viewer — an image is only ever a file of the
// same artefact or ticket (never an address of the network), and nothing written in a document is taken as HTML.
// Also the pieces of the isolated preview (relay/web/preview.js) that are plain functions.

import { before, test } from "node:test";
import assert from "node:assert/strict";
import { addresses, byClass, byTag, elements, install } from "./fake-dom.ts";

let markdown: any;
let codeBlock: any;
let highlight: any;
let P: any;

before(async () => {
  install();
  // the client's modules look for `document` when they draw, so they come after the fake one is in place
  // @ts-ignore: plain JS modules of the web client
  ({ markdown, codeBlock } = await import("../web/md.js"));
  // @ts-ignore
  ({ highlight } = await import("../web/code.js"));
  // @ts-ignore
  P = await import("../web/preview.js");
});

test("task lists: a box per item, ticked or not", () => {
  const md = markdown("- [x] Publicar el plan\n- [ ] Enlazarlo a la decisión\n- [X] Probarlo\n- normal");
  const tasks = byClass(md, "md-task");
  assert.equal(tasks.length, 3);
  assert.deepEqual(byClass(md, "md-box").map((b) => b.classList.contains("on")), [true, false, true]);
  assert.match(tasks[1].textContent, /Enlazarlo a la decisión/);
  assert.equal(byTag(md, "li").length, 4);
});

test("an image of the same artefact is the caller's node; without it, or from the network, no image at all", () => {
  addresses.length = 0;
  const asked: string[][] = [];
  const own = (target: string, alt: string) => {
    asked.push([target, alt]);
    if (target !== "esquema.png") return null;
    const fig = (globalThis as any).document.createElement("figure");
    fig.className = "md-fig";
    return fig;
  };
  const source = "![El esquema](esquema.png)\n\n![otra](../fuera.png)\n\n![remota](https://example.com/x.png)\n\n![](//example.com/y.png)";
  const md = markdown(source, { image: own });
  assert.equal(byClass(md, "md-fig").length, 1);
  assert.deepEqual(asked, [["esquema.png", "El esquema"], ["../fuera.png", "otra"], ["//example.com/y.png", ""]]);
  // nothing is an <img>: the network one is a link that says it is an image, the others a quiet label
  assert.equal(byTag(md, "img").length, 0);
  assert.equal(byClass(md, "md-imglink").length, 1);
  assert.equal(byClass(md, "md-noimg").length, 2);
  assert.ok(addresses.every((a) => !a.startsWith("img ")), addresses.join(", "));
  // and without a caller that opens files, as before: no image is shown
  const plain = markdown("![El esquema](esquema.png)");
  assert.equal(byClass(plain, "md-fig").length, 0);
  assert.equal(byClass(plain, "md-noimg").length, 1);
});

test("nothing in a document reaches the network or runs: no img, script, iframe or handler, whatever it writes", () => {
  addresses.length = 0;
  const source = [
    "# Título <script>alert(1)</script>",
    '<img src="https://example.com/p.png" onerror="alert(1)">',
    '<iframe src="https://example.com"></iframe>',
    "[enlace](javascript:alert(1)) [otro](data:text/html,hola) [rel](plan.md)",
    "<style>body{background:url(https://example.com/b.png)}</style>",
    "```html",
    '<script src="https://example.com/s.js"></script>',
    "```",
    "> [!WARNING] <b>negrita</b>",
    "> <img src=x onerror=alert(1)>",
  ].join("\n");
  const md = markdown(source, { link: (t: string) => (t === "plan.md" ? "#view=archivo/A-001/plan.md" : null) });
  const tags = new Set(elements(md).map((e) => e.localName));
  for (const tag of ["script", "img", "iframe", "style", "b", "object", "embed"]) assert.ok(!tags.has(tag), "hay un <" + tag + ">");
  // the text is there, as text
  assert.match(md.textContent, /<script>alert\(1\)<\/script>/);
  assert.match(md.textContent, /<img src="https:\/\/example.com\/p.png" onerror="alert\(1\)">/);
  // links: the in-app one and the web addresses written as text (a link opens only when touched, outside the
  // app); the javascript: and data: ones stay as their words
  const links = byTag(md, "a").map((a) => a.getAttribute("href"));
  assert.ok(links.includes("#view=archivo/A-001/plan.md"));
  assert.ok(links.every((l) => /^(#view=|https:\/\/)/.test(l ?? "")), links.join(", "));
  assert.match(md.textContent, /enlace/);
  // and nothing but those links was given an address: no src anywhere
  assert.ok(addresses.every((a) => a.startsWith("a href ")), addresses.join(", "));
});

test("callouts in English and in Spanish, each with its tone; a plain quote stays a quote", () => {
  const md = markdown("> [!NOTE]\n> Una nota.\n\n> [!Atención] Cuidado con esto\n> Texto.\n\n> [!consejo]\n> Bien.\n\n> Solo una cita.");
  const callouts = byClass(md, "md-callout");
  assert.equal(callouts.length, 3);
  assert.ok(callouts[0].classList.contains("md-note"));
  assert.ok(callouts[1].classList.contains("md-warning"));
  assert.ok(callouts[2].classList.contains("md-tip"));
  assert.equal(byClass(callouts[1], "md-callout-t")[0].textContent, "Cuidado con esto");
  assert.equal(byClass(callouts[0], "md-callout-t")[0].textContent, "Nota");
  assert.equal(byTag(md, "blockquote").length, 1);
});

test("a table keeps its own box (it scrolls sideways by itself)", () => {
  const md = markdown("| Riesgo | Prob. | Impacto |\n|---|:-:|--:|\n| Cuota | alta | 3 |\n| Red | baja | 1 |");
  const box = byClass(md, "md-table");
  assert.equal(box.length, 1);
  assert.equal(byTag(box[0], "th").length, 3);
  assert.equal(byTag(box[0], "tr").length, 3);
});

test("a block of code: its language, a copy button and colours as text spans", () => {
  const md = markdown("```python\ndef plan(x):\n    return 'v01'  # hecho\n```");
  const block = byClass(md, "md-code")[0];
  assert.ok(block);
  assert.equal(byClass(block, "md-lang")[0].textContent, "python");
  assert.equal(byClass(block, "md-copy").length, 1);
  const code = byTag(block, "code")[0];
  assert.equal(code.textContent, "def plan(x):\n    return 'v01'  # hecho");
  const kinds = new Set(elements(code).map((e) => e.className));
  for (const k of ["hl-kw", "hl-str", "hl-com", "hl-fn"]) assert.ok(kinds.has(k), "falta " + k + " en " + [...kinds].join(" "));
  // a block of HTML is coloured text too, never elements
  const html = codeBlock('<a href="https://example.com" onclick="x()">hola</a>', "html");
  assert.equal(byTag(html, "a").length, 0);
  assert.match(html.textContent, /onclick="x\(\)"/);
  // highlight keeps the text exactly as it is
  const text = "SELECT id, 'a;b' FROM t -- nota\nWHERE n > 3;";
  const frag = highlight(text, "sql");
  const holder = (globalThis as any).document.createElement("div");
  holder.append(frag);
  assert.equal(holder.textContent, text);
});

test("the preview keeps only inlined images and styles without addresses", () => {
  assert.equal(P.inlineImage("data:image/png;base64,AAAA"), true);
  assert.equal(P.inlineImage("data:image/svg+xml,<svg/>"), true);
  assert.equal(P.inlineImage("https://example.com/a.png"), false);
  assert.equal(P.inlineImage("data:text/html,hola"), false);
  assert.equal(P.cssValueKept("red"), true);
  assert.equal(P.cssValueKept("url(data:image/png;base64,AAAA) no-repeat"), true);
  for (const bad of ["url(https://example.com/a.png)", "url('/a.png')", "url(a.png)", "image-set('a.png' 1x)",
    "-webkit-image-set(url(a.png) 1x)", "url( 'data:image/png;base64,A' ), url(b.png)", "src(\"a.woff\")"]) {
    assert.equal(P.cssValueKept(bad), false, bad);
  }
  assert.match(P.KEEP_POLICY, /default-src 'none'/);
  assert.doesNotMatch(P.KEEP_POLICY, /script-src|http/);
});

test("a document joins its wrapped lines (a backslash at the end breaks); a chat breaks at each", () => {
  const source = "Falta que confirmes si\nseguimos con él.\nOtra línea\\\ny la última";
  const doc = markdown(source, { soft: true });
  assert.equal(byTag(doc, "br").length, 1);
  assert.match(doc.textContent, /confirmes si seguimos con él\. Otra línea/);
  assert.doesNotMatch(doc.textContent, /\\/);
  const chat = markdown(source);
  assert.equal(byTag(chat, "br").length, 3);
});
