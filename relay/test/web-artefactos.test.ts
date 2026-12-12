// The Artefactos tab's own logic (relay/web/artefactos.js): the search that forgives accents, case and separators,
// the filters, the cards (a publication is one card), the days, the versions, the relative paths a document names
// and the «nuevo» mark. Plain functions, no DOM.

import { test } from "node:test";
import assert from "node:assert/strict";

// @ts-ignore: a plain JS module of the web client
import * as A from "../web/artefactos.js";

const NOW = Date.UTC(2026, 11, 11, 12) / 1000;
const HOUR = 3600;

function ticketRow(id: string, title: string, name: string, type: string, at: number) {
  return { name, file: name.split("/").pop(), title: name.split("/").pop(), type, bytes: 1000, at, version: 0, attachment: name.includes("/"),
    origin: { kind: "ticket", id, title } };
}
function published(id: string, title: string, version: number, files: [string, string][], at: number, by = "maestro") {
  return files.map(([name, type], k) => ({ name, file: name.split("/").pop(), title, type, bytes: 2000, at, version, attachment: k > 0,
    origin: { kind: "maestro", id, title, by, note: "", main: k === 0 } }));
}

const ROWS = [
  ...published("A-002", "Plan de implementación", 2, [["plan.md", "text"], ["esquema.png", "image"]], NOW - HOUR),
  ticketRow("T-007", "Textos del mundo", "T-007-adjuntos/guia_de-estilo-preview.html", "text", NOW - 2 * HOUR),
  ticketRow("T-007", "Textos del mundo", "T-007-adjuntos/recorrido.mp4", "video", NOW - 3 * HOUR),
  ...published("A-001", "Plan de implementación", 1, [["plan.md", "text"]], NOW - 30 * HOUR),
  ticketRow("T-012", "Reservas: cancelar con aviso", "T-012-agente-r0.md", "text", NOW - 50 * HOUR),
  ticketRow("T-012", "Reservas: cancelar con aviso", "T-012-adjuntos/datos.bin", "other", NOW - 9 * 24 * HOUR),
];

test("fold forgets accents, case and separators", () => {
  assert.equal(A.fold("Plan de Implementación_v01"), "plan de implementacion v01");
  assert.equal(A.fold("  GUÍA--de__estilo.preview  "), "guia de estilo preview");
  assert.equal(A.fold("Ñandú"), "nandu");
  assert.equal(A.fold(null), "");
});

test("the search finds by name, title, id and the ticket's title, without accents or case", () => {
  const found = (q: string) => A.filterRows(ROWS, { query: q }).map((r: any) => r.origin.id + "/" + r.name);
  // the title, with the accent written or not and in any case
  assert.deepEqual(found("plan implementacion"), ["A-002/plan.md", "A-002/esquema.png", "A-001/plan.md"]);
  assert.deepEqual(found("PLAN IMPLEMENTACIÓN"), found("plan implementacion"));
  // a file name with underscores and hyphens, by its words
  assert.deepEqual(found("guia estilo"), ["T-007/T-007-adjuntos/guia_de-estilo-preview.html"]);
  assert.deepEqual(found("guía_de-estilo"), ["T-007/T-007-adjuntos/guia_de-estilo-preview.html"]);
  // the ticket's id, in any case, and its title
  assert.equal(found("t-012").length, 2);
  assert.equal(found("textos mundo").length, 2);
  // every word must be there
  assert.deepEqual(found("plan mundo"), []);
  assert.equal(found("   ").length, ROWS.length);
});

test("the filters: origin and kind, with the search together", () => {
  const ids = (o: object) => A.filterRows(ROWS, o).map((r: any) => r.name);
  assert.equal(A.filterRows(ROWS, { origin: "maestro" }).length, 3);
  assert.ok(A.filterRows(ROWS, { origin: "tickets" }).every((r: any) => r.origin.kind === "ticket"));
  assert.deepEqual(ids({ kind: "image" }), ["esquema.png"]);
  assert.deepEqual(ids({ kind: "media" }), ["T-007-adjuntos/recorrido.mp4"]);
  assert.deepEqual(ids({ kind: "other" }), ["T-012-adjuntos/datos.bin"]);
  assert.deepEqual(ids({ kind: "doc", origin: "tickets", query: "t-007" }), ["T-007-adjuntos/guia_de-estilo-preview.html"]);
  assert.deepEqual(A.filterRows(null, {}), []);
});

test("a publication is one card led by its main file; a ticket's file is a card", () => {
  const list = A.cards(ROWS);
  assert.deepEqual(list.map((c: any) => c.key), ["A-002", "T-007/T-007-adjuntos/guia_de-estilo-preview.html",
    "T-007/T-007-adjuntos/recorrido.mp4", "A-001", "T-012/T-012-agente-r0.md", "T-012/T-012-adjuntos/datos.bin"]);
  assert.equal(list[0].lead.name, "plan.md");
  assert.deepEqual(list[0].rest.map((r: any) => r.name), ["esquema.png"]);
  // filtered to images, the publication is still one card, led by the file that passed
  const images = A.cards(A.filterRows(ROWS, { kind: "image" }));
  assert.equal(images.length, 1);
  assert.equal(images[0].lead.name, "esquema.png");
});

test("cards by day, the most recent first, with words a person says", () => {
  const days = A.byDay(A.cards(ROWS), NOW).map((d: any) => [d.label, d.cards.length]);
  assert.equal(days[0][0], "Hoy");
  assert.equal(days[0][1], 3);
  assert.ok(["Ayer", "Hoy"].includes(days[1][0]));
  assert.equal(A.dayLabel(NOW - 24 * HOUR, NOW), "Ayer");
  assert.match(A.dayLabel(NOW - 4 * 24 * HOUR, NOW), /^(Lunes|Martes|Miércoles|Jueves|Viernes|Sábado|Domingo)$/);
  assert.match(A.dayLabel(NOW - 40 * 24 * HOUR, NOW), /^\d{1,2} de [a-z]+$/);
  assert.match(A.dayLabel(NOW - 400 * 24 * HOUR, NOW), /^\d{1,2} de [a-z]+ de 2025$/);
});

test("the versions of a title, oldest first, and their label", () => {
  assert.deepEqual(A.versionsOf(ROWS, "plan de IMPLEMENTACION"), [
    { id: "A-001", version: 1, name: "plan.md" },
    { id: "A-002", version: 2, name: "plan.md" },
  ]);
  assert.deepEqual(A.versionsOf(ROWS, "otro"), []);
  assert.equal(A.vLabel(1), "v01");
  assert.equal(A.vLabel(12), "v12");
});

test("a relative path a document names: only a file of the same list, never a scheme, an absolute path or above it", () => {
  const names = ["plan.md", "esquema.png", "img/logo.png", "docs/guia.md", "docs/img/a.png"];
  assert.equal(A.resolveSibling("plan.md", "esquema.png", names), "esquema.png");
  assert.equal(A.resolveSibling("plan.md", "./img/logo.png", names), "img/logo.png");
  assert.equal(A.resolveSibling("docs/guia.md", "img/a.png", names), "docs/img/a.png");
  assert.equal(A.resolveSibling("docs/guia.md", "../esquema.png", names), "esquema.png");
  assert.equal(A.resolveSibling("plan.md", "esquema.png#arriba", names), "esquema.png");
  assert.equal(A.resolveSibling("plan.md", "img%2Flogo.png", names), "img/logo.png");
  for (const bad of ["../esquema.png", "../../etc/passwd", "/esquema.png", "//host/x.png", "https://example.com/esquema.png",
    "data:image/png;base64,AAAA", "javascript:alert(1)", "file:///C:/x.png", "C:/x.png", "nada.png", ""]) {
    assert.equal(A.resolveSibling("plan.md", bad, names), null, bad);
  }
  assert.equal(A.resolveSibling("plan.md", "esquema.png", null), null);
});

test("«nuevo»: what this device has not opened, and nothing from before its first look", () => {
  const row = ROWS[0];
  const seen = new Set<string>();
  assert.equal(A.isNew(row, seen, 0), true);
  assert.equal(A.isNew(row, seen, NOW), true);                    // published an hour before the first look
  assert.equal(A.isNew(ROWS[ROWS.length - 1], seen, NOW), false); // nine days before it
  seen.add(A.seenKey(row.origin.id, row.name));
  assert.equal(A.isNew(row, seen, NOW), false);
  assert.equal(A.isNew(null, seen, NOW), false);
});

test("kind and format of a row", () => {
  assert.equal(A.kindOf({ type: "pdf" }), "doc");
  assert.equal(A.kindOf({ type: "audio" }), "media");
  assert.equal(A.formatOf({ file: "x.HTML", type: "text" }), "html");
  assert.equal(A.formatOf({ file: "x.tsv", type: "text" }), "csv");
  assert.equal(A.formatOf({ file: "x.png", type: "image" }), "image");
  assert.equal(A.formatOf({ file: "x", type: "other" }), "other");
});
