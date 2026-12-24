// What waits for the person, as the phone shows it (T-107), under a fake DOM: the permissions go first of all and say
// when they run out; nothing is redrawn under a finger; a ticket that is held says why and since when instead of
// «En cola» or «En marcha»; and one with grave findings nobody could verify is never titled «Listo».

import { after, before, beforeEach, test } from "node:test";
import assert from "node:assert/strict";
import { FakeElement, byClass, elements, install } from "./fake-dom.ts";

let S: any;
let apply: any;
let ST: any;
let ES: any;
let TK: any;
const onWindow: Record<string, Set<() => void>> = {};
const mounted: { unmount(): void }[] = [];

before(async () => {
  install();
  const g = globalThis as any;
  Object.assign(g.document, {
    documentElement: new FakeElement("html"),
    addEventListener() {},
    removeEventListener() {},
    querySelector: () => null,
    querySelectorAll: () => [],
    getElementById: () => null,
  });
  g.window = {
    addEventListener: (name: string, fn: () => void) => (onWindow[name] ||= new Set()).add(fn),
    removeEventListener: (name: string, fn: () => void) => onWindow[name]?.delete(fn),
    matchMedia: () => ({ matches: false, addEventListener() {} }),
  };
  g.requestAnimationFrame = (fn: () => void) => setTimeout(fn, 0);
  const proto = FakeElement.prototype as any;
  proto.querySelectorAll = function (sel: string) {
    const attr = /^\[data-([a-z]+)\]$/.exec(sel);
    return elements(this).slice(1).filter((e) => (attr ? attr[1] in e.dataset : e.classList.contains(sel.slice(1))));
  };
  const stored = new Map<string, string>();
  g.localStorage = {
    getItem: (k: string) => stored.get(k) ?? null,
    setItem: (k: string, v: string) => void stored.set(k, String(v)),
    removeItem: (k: string) => void stored.delete(k),
  };
  // @ts-ignore: plain JS modules of the web client
  ({ S, apply } = await import("../web/state.js"));
  // @ts-ignore
  ST = await import("../web/state.js");
  // @ts-ignore
  ES = await import("../web/views/esperan.js");
  // @ts-ignore
  TK = await import("../web/views/ticket.js");
});

beforeEach(() => {
  S.sid = "s1";
  S.sessions = [{ sid: "s1", online: true }];
  S.phase = "ready";
  S.link = "open";
  apply({ t: "snapshot", sid: "s1", tickets: [], fleet: [], decisions: [], todo: null });
});

after(() => {
  for (const view of mounted) view.unmount();
});

const now = () => Date.now() / 1000;
const permission = (id: string, extra: Record<string, unknown> = {}) => ({
  id, kind: "permiso", question: "autor de T-013 (claude:sonnet) pide usar Bash: npm pack",
  options: ["Permitir", "Rechazar"], tickets: ["T-013"], created: now() - 100, expires: now() + 1700, ...extra,
});
const ready = {
  id: "T-019", kind: "implement", title: "Exportar", state: "AWAITING_HUMAN", needs_human: true, reviewers: [], updated: 1,
  waiting_for: { kind: "ready", label: "Listo para integrar", action: "integrate" },
};
const TODO = { rev: "a", updated: 1, note: "", steps: [{ n: 1, text: "Prueba el pago", done: false }] };

function screen() {
  const root = new FakeElement("div");
  const sent: any[] = [];
  const ctx = {
    setTitle() {},
    net: { order: async (body: any) => (sent.push(body), { text: "Hecho.", ticket: null }) },
  };
  const view = ES.mount(root, ctx, []);
  mounted.push(view);
  const box = root.children[0];
  const fire = (el: any, name: string, event: unknown = {}) => {
    for (const fn of el.listeners[name] || []) (fn as (e: unknown) => void)(event);
  };
  const lift = () => { for (const fn of onWindow.pointerup) fn(); };
  return { root, box, view, sent, fire, lift };
}
const wait = (ms: number) => new Promise((ok) => setTimeout(ok, ms));
const perms = (box: any) => byClass(box, "perm");

test("«Te esperan»: the permissions go first of all, each with how long it has left", () => {
  apply({ t: "state", sid: "s1", decisions: [permission("D-001"), permission("D-002", { expires: now() + 130 })], tickets: [ready], todo: TODO });
  const { box } = screen();
  const sections = box.children.map((el: any) => el.dataset.section || el.className);
  assert.equal(sections[0], "permisos");
  assert.ok(sections.indexOf("tetoca") > 0 && sections.indexOf("listos") > sections.indexOf("tetoca"), sections.join(", "));
  assert.equal(sections.filter((s: string) => s === "permisos").length, 1, "once, not again in its old place");
  assert.deepEqual(byClass(box, "perm-age").map((e) => e.textContent), ["caduca en 28 min", "caduca en 2 min"]);
});

test("without a permission the list keeps «Te toca» on top; an older computer says since when instead", () => {
  apply({ t: "state", sid: "s1", tickets: [ready], todo: TODO });
  assert.equal(screen().box.children[0].dataset.section, "tetoca");
  apply({ t: "state", sid: "s1", decisions: [permission("D-001", { expires: undefined })] });
  assert.match(byClass(screen().box, "perm-age")[0].textContent, /^espera hace /);
});

test("how long is left, to the end", () => {
  assert.equal(ES.expiryText(1000 + 1800, 1000), "caduca en 30 min");
  assert.equal(ES.expiryText(1000 + 119, 1000), "caduca en 1 min");
  assert.equal(ES.expiryText(1000 + 59, 1000), "caduca en menos de 1 min");
  assert.equal(ES.expiryText(1000, 1000), "caducado");
});

test("nothing is redrawn under a finger: what arrives waits until the tap is over", async () => {
  apply({ t: "state", sid: "s1", decisions: [permission("D-002")] });
  const { box, view, fire, lift } = screen();
  const card = perms(box)[0];
  fire(box, "pointerdown", { button: 0 });
  // the first one is answered elsewhere and another arrives while the finger is down
  apply({ t: "state", sid: "s1", decisions: [permission("D-001"), permission("D-003")] });
  view.update(new Set(["decisions"]));
  assert.equal(perms(box)[0], card, "the card under the finger is still there");
  assert.equal(perms(box).length, 1);
  lift();
  assert.equal(perms(box)[0], card, "the click comes after the finger lifts");
  await wait(500);
  assert.equal(perms(box).length, 2);
});

test("a button let go outside the window: losing the focus draws what was owed; the view takes its listener away", () => {
  apply({ t: "state", sid: "s1", decisions: [permission("D-002")] });
  const before = onWindow.blur?.size ?? 0;
  const { box, view, fire } = screen();
  fire(box, "pointerdown", { button: 0 });
  apply({ t: "state", sid: "s1", decisions: [permission("D-001"), permission("D-002")] });
  view.update(new Set(["decisions"]));
  assert.equal(perms(box).length, 1, "held while the button is down");
  assert.equal(onWindow.blur.size, before + 1);
  for (const fn of onWindow.blur) fn();           // no pointerup ever comes
  assert.equal(perms(box).length, 2);
  view.unmount();
  assert.equal(onWindow.blur.size, before);
});

test("a tap answers the permission it was on, and then the list is drawn again", async () => {
  apply({ t: "state", sid: "s1", decisions: [permission("D-002")] });
  const { box, view, sent, fire, lift } = screen();
  fire(box, "pointerdown", { button: 0 });
  apply({ t: "state", sid: "s1", decisions: [permission("D-001"), permission("D-002")] });
  view.update(new Set(["decisions"]));
  const allow = elements(perms(box)[0]).find((e) => e.localName === "button" && e.textContent === "Permitir") as any;
  lift();
  fire(allow, "click");
  fire(box, "click");
  assert.deepEqual(sent.map((o) => [o.op, o.id, o.answer]), [["decision.answer", "D-002", "Permitir"]]);
  await wait(20);
  assert.equal(perms(box).length, 2);
});

test("the tab says its count: the badge is only drawn", () => {
  assert.equal(ST.waitingTabLabel(0), "Te esperan");
  assert.equal(ST.waitingTabLabel(1), "Te esperan, 1 cosa");
  assert.equal(ST.waitingTabLabel(12), "Te esperan, 12 cosas");
});

// -- why a ticket waits -------------------------------------------------------------------------------------------

const held = (state: string, kind: string, text: string, extra: Record<string, unknown> = {}) => ({
  id: "T-021", kind: "implement", state, reviewers: [], note: "una nota", wait: { kind, text, since: now() - 60 }, ...extra,
});

test("held, queued or waiting for its reviewer: the reason and since when, never «En cola» or «En marcha» alone", () => {
  for (const [state, kind, text] of [
    ["QUEUED", "seat", "Espera plaza: ya hay 2 agentes en marcha"],
    ["QUEUED", "after", "Espera a T-013"],
    ["REVIEW", "quota", "Espera cuota para lanzar revisor: sin margen"],
    ["WAITING_LOCK", "card", "Espera la tarjeta gráfica: la usa otro"],
    ["AUTHORING", "lock", "Espera el cerrojo adb (2.º en su cola)"],
    ["QUEUED", "disk", "Espera sitio en disco: quedan 2 GB"],
    ["PAUSED_QUOTA", "quota", "Espera cuota: ventana agotada"],
  ]) {
    const st = TK.standing(held(state, kind, text));
    assert.equal(st.title, text + ".", state);
    assert.match(st.text, /^Desde .*\d{2}:\d{2}\.$/, state);
  }
  const merging = TK.standing(held("MERGING", "batch", "Espera su turno en el lote: antes va T-019"));
  assert.match(merging.title, /^Integrando: espera su turno en el lote/);
  assert.equal(TK.standing(held("QUEUED", "seat", "x", { wait: null })).title, "En cola.", "nothing holds it: as before");
});

test("a computer that sends the reason only inside waiting_for, and one that sends neither", () => {
  const only = { id: "T-1", state: "QUEUED", reviewers: [], waiting_for: { kind: "seat", reason: "seat", label: "Espera plaza: llena", since: now() } };
  assert.equal(TK.standing(only).title, "Espera plaza: llena.");
  assert.equal(TK.standing({ id: "T-1", state: "QUEUED", reviewers: [] }).title, "En cola.");
});

test("grave findings nobody could verify: not «Listo» in its title, its section or its card", () => {
  const unverified = {
    ...ready, id: "T-030", waiting_for: { kind: "unverified", label: "El revisor pide cambios: cita sin verificar", action: "decide" },
  };
  // a second reviewer approved: still not an approval of the delivery
  const approve = [{ reviewer: "claude:haiku", verdict: "APPROVE", round: 0 }];
  const st = TK.standing(unverified, approve);
  assert.equal(st.title, "El revisor pide cambios: cita sin verificar.");
  assert.doesNotMatch(st.title + st.text, /Listo|Aprobado\./);
  apply({ t: "state", sid: "s1", tickets: [unverified, ready] });
  const groups = ST.waitingBySection();
  assert.deepEqual([groups.listos.map((t: any) => t.id), groups.fallos.map((t: any) => t.id)], [["T-019"], ["T-030"]]);
  S.full.set("T-030", { ...unverified, _summary: 1, verdicts: approve, actions: [] });
  const { box } = screen();
  const card = byClass(box, "wt").find((a) => a.textContent.includes("T-030")) as any;
  const strip = byClass(card, "wt-strip")[0];
  assert.match(strip.textContent, /cita sin verificar/);
  assert.doesNotMatch(strip.textContent, /Aprobado/);
});

test("paused by quota with another laboratory to offer: the offer stays the title, with the hour of the wait", () => {
  const offer = { kind: "quota_reassign", label: "Espera cuota de Gemini; Anthropic tiene margen", action: "reassign_suggested", to_label: "Anthropic" };
  const st = TK.standing(held("PAUSED_QUOTA", "quota", "Espera cuota: ventana de 5h agotada", { waiting_for: offer }));
  assert.equal(st.title, offer.label + ".");
  assert.match(st.text, /reasignarlo a Anthropic.* Desde .*\d{2}:\d{2}\.$/);
});
