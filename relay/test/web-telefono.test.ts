// The phone up to date with orq (T-048): the full power card, «Integrar todos», «Te toca» and an audit that is not
// independent, as the web client draws them under a fake DOM. What these check: a ticket whose reviewer is of its
// author's lab is never shown as approved (its standing, its review rounds, its report); what a computer with an
// older orq sends (no `pleno`, `todo`, `batch`) hides those sections without failing; and the small rules each
// card follows. The orders themselves are the bridge's (tests/test_rc_pleno_lote.py); the screens are walked in
// Chrome (relay/test/e2e/recorrido.mjs).

import { before, beforeEach, test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { FakeElement, byClass, byTag, elements, install } from "./fake-dom.ts";

let S: any;
let apply: any;
let AU: any;
let TK: any;
let RV: any;
let EN: any;
let PL: any;
let TT: any;
let LT: any;
let DR: any;
const sheetRoot = new FakeElement("div");

const stored = new Map<string, string>();

before(async () => {
  install();
  const g = globalThis as any;
  // what the views touch when they load, beyond the elements: none of it is exercised here
  Object.assign(g.document, {
    documentElement: new FakeElement("html"),
    addEventListener() {},
    removeEventListener() {},
    querySelector: () => null,
    querySelectorAll: () => [],
    getElementById: (id: string) => (id === "sheet-root" ? sheetRoot : null),
  });
  g.window = { addEventListener() {}, removeEventListener() {}, matchMedia: () => ({ matches: false, addEventListener() {} }) };
  g.requestAnimationFrame = (fn: () => void) => setTimeout(fn, 0);
  // the report's dressing looks its parts up: simple selectors (a tag, a class; the last step of a `>` chain) are enough
  const proto = FakeElement.prototype as any;
  proto.querySelectorAll = function (sel: string) {
    const last = sel.split(",").map((s) => s.trim().split(/\s*>\s*|\s+/).pop() as string);
    return elements(this).slice(1).filter((e) => last.some((p) => (p.startsWith(".") ? e.classList.contains(p.slice(1)) : e.localName === p)));
  };
  proto.querySelector = function (sel: string) {
    return this.querySelectorAll(sel)[0] ?? null;
  };
  Object.defineProperty(proto, "firstElementChild", { get() { return this.children[0] ?? null; } });
  proto.focus = function () {};
  // the browser's side of the fingerprint (door.js `presence`): a platform authenticator the test steers
  g.location = { hostname: "orq.ejemplo.net" };
  g.window.PublicKeyCredential = g.PublicKeyCredential = { isUserVerifyingPlatformAuthenticatorAvailable: async () => true };
  Object.defineProperty(globalThis, "navigator", { configurable: true, value: { credentials: { get: async (o: any) => authenticator(o) } } });
  g.localStorage = {
    getItem: (k: string) => (stored.has(k) ? stored.get(k) : null),
    setItem: (k: string, v: string) => void stored.set(k, String(v)),
    removeItem: (k: string) => void stored.delete(k),
  };
  // @ts-ignore: plain JS modules of the web client
  ({ S, apply } = await import("../web/state.js"));
  // @ts-ignore
  AU = await import("../web/audit.js");
  // @ts-ignore
  TK = await import("../web/views/ticket.js");
  // @ts-ignore
  RV = await import("../web/views/revision.js");
  // @ts-ignore
  EN = await import("../web/views/entregas.js");
  // @ts-ignore
  PL = await import("../web/views/pleno.js");
  // @ts-ignore
  TT = await import("../web/views/tetoca.js");
  // @ts-ignore
  LT = await import("../web/views/lote.js");
  // @ts-ignore
  DR = await import("../web/door.js");
});

/** What the platform authenticator answers to `navigator.credentials.get`: set by each test. */
let authenticator: (o: any) => Promise<any> = async () => null;
const asked: any[] = [];
const credential = (flags: number) => {
  const data = new Uint8Array(37);
  data[32] = flags;
  return { response: { authenticatorData: data.buffer } };
};

/** A phone joined to a computer that is on: what makes `canOrder()` true. */
function online() {
  S.sid = "s1";
  S.sessions = [{ sid: "s1", online: true }];
  S.phase = "ready";
  S.link = "open";
}

beforeEach(() => {
  stored.clear();
  online();
  apply({ t: "snapshot", sid: "s1", tickets: [], fleet: [], decisions: [] });
});

const text = (el: any) => (el ? el.textContent : "");
const ctx = (answers: Record<string, unknown> = {}) => {
  const sent: any[] = [];
  return {
    sent,
    net: {
      order: async (body: any) => {
        sent.push(body);
        return answers[body.op] ?? { text: "Hecho." };
      },
      presence: async () => true,
    },
  };
};

// -- D: an audit of the author's own lab is never shown as an approval -------------------------------------------

const HAIKU = { label: "claude:haiku", model: "haiku", effort: null, lab: "anthropic", lab_name: "Anthropic" };
const SONNET = { label: "claude:sonnet", model: "sonnet", effort: null, lab: "anthropic", lab_name: "Anthropic" };

/** As orq really leaves one (models.py): only audit_only and spec_review carry the mark, and they wait to be
 *  reviewed (approve), never to be integrated. */
function sameLabTicket(extra: Record<string, unknown> = {}) {
  return {
    id: "T-018", kind: "audit_only", title: "Auditar los avisos por correo", state: "AWAITING_HUMAN", label: "TE ESPERA",
    author: SONNET, reviewers: [HAIKU], same_lab_audit: true, needs_human: true, merge_requested: false,
    waiting_for: { kind: "review", label: "Listo para que lo revises", action: "approve" }, ...extra,
  };
}
const APPROVED = [{ round: 0, reviewer: "claude:haiku", verdict: "APPROVE", findings: [], summary: "Todo en orden." }];

test("the audit's words are the same everywhere, and only a real true marks a ticket", () => {
  assert.equal(AU.SAME_LAB_TEXT, "Auditoría NO independiente (mismo laboratorio): no cuenta como aprobación");
  assert.equal(AU.sameLab({ same_lab_audit: true }), true);
  for (const v of [false, "true", 1, null, undefined]) assert.equal(AU.sameLab({ same_lab_audit: v }), false);
  assert.equal(AU.sameLab({}), false, "an orq that does not send the field: as if it said false");
  assert.deepEqual(AU.verdictLabel("APPROVE", {}), ["APRUEBA", "ok"]);
  const [label, tone] = AU.verdictLabel("APPROVE", { same_lab_audit: true });
  assert.notEqual(label, "APRUEBA");
  assert.equal(tone, "warn");
  assert.deepEqual(AU.verdictLabel("REQUEST_CHANGES", { same_lab_audit: true }), ["PIDE CAMBIOS", "warn"]);
});

test("a same-lab ticket's standing warns, and says it does not count, over «Listo para que lo revises»", () => {
  const st = TK.standing(sameLabTicket(), APPROVED);
  assert.equal(st.tone, "warn");
  assert.match(st.title, /^Auditoría NO independiente \(mismo laboratorio\): no cuenta como aprobación/);
  assert.match(st.text, /mismo laboratorio \(Anthropic\)/);
  assert.doesNotMatch(st.title + st.text, /Listo para|aprobó|Aprobado/i);
  // the same ticket without the mark, and with it from an orq that does not send it: the usual standing
  const plain = TK.standing(sameLabTicket({ same_lab_audit: undefined }), APPROVED);
  assert.notEqual(plain.kind, "same_lab");
  assert.match(plain.title, /Listo para que lo revises/);
  // a later round that asks for changes is what it is: the mark only takes away an approval
  const asks = TK.standing(sameLabTicket({ waiting_for: null }), [...APPROVED, { round: 1, verdict: "REQUEST_CHANGES", findings: [] }]);
  assert.notEqual(asks.kind, "same_lab");
});

test("the review rounds of a same-lab ticket never show APRUEBA, and say why under the round", () => {
  const full = { ...sameLabTicket(), verdicts: APPROVED, reviews: [] };
  const opts = { reviewerOf: () => HAIKU, fileHref: () => "" };
  const marked = RV.reviewPanel(full, { ...opts, notIndependent: true });
  assert.doesNotMatch(text(marked), /aprueba/i);
  assert.match(text(marked), /no independiente/i);
  assert.equal(byClass(marked, "v-samelab").length, 1);
  assert.match(text(byClass(marked, "v-samelab")[0]), /no cuenta como aprobación/);
  const plain = RV.reviewPanel(full, opts);
  assert.match(text(plain), /aprueba/i);
  assert.equal(byClass(plain, "v-samelab").length, 0);
});

test("a reviewer's report of a same-lab ticket: its APPROVE title in a warning's tone, and said under it", () => {
  const md = "# Veredicto de claude:haiku: APPROVE\n\nTodo en orden.\n\n## Hallazgos\n\nNinguno.\n";
  const marked = EN.textView("T-018-revisor-r0.md", md, { sameLab: true });
  const title = byClass(marked, "rp-title")[0];
  assert.ok(title, "the report has its title");
  assert.ok(title.classList.contains("tone-warn"), `title classes: ${title.className}`);
  assert.ok(!title.classList.contains("tone-ok"));
  assert.match(text(byClass(marked, "v-samelab")[0]), /Auditoría NO independiente \(mismo laboratorio\): no cuenta como aprobación/);
  const plain = EN.textView("T-018-revisor-r0.md", md, {});
  assert.equal(byClass(plain, "v-samelab").length, 0);
  assert.ok(!byClass(plain, "rp-title")[0].classList.contains("tone-warn"));
});

test("B2: without a real APPROVE the mark never takes the place of the ticket's own cause: it goes apart", () => {
  // escalated by its budget, no verdict yet: «Parado: …» stays
  const stuck = sameLabTicket({ state: "ESCALATED", waiting_for: { kind: "budget", label: "Parado: presupuesto agotado", action: "budget" } });
  const st = TK.standing(stuck, []);
  assert.notEqual(st.kind, "same_lab");
  assert.match(st.title, /^Parado: presupuesto agotado/);
  assert.equal(AU.markApart(stuck, []), true);
  // waiting, its whole ticket not loaded yet (no verdicts known): its own cause, the mark apart
  assert.match(TK.standing(sameLabTicket(), []).title, /Listo para que lo revises/);
  assert.equal(AU.approvalDoesNotCount(sameLabTicket(), []), false);
  // the last round asks for changes: it says so, in the rounds and in the report
  const asks = [{ round: 0, reviewer: "claude:haiku", verdict: "REQUEST_CHANGES", findings: [], summary: "Falta una prueba." }];
  assert.notEqual(TK.standing(sameLabTicket(), asks).kind, "same_lab");
  const panel = RV.reviewPanel({ ...sameLabTicket(), verdicts: asks, reviews: [] }, { reviewerOf: () => HAIKU, fileHref: () => "", notIndependent: true });
  assert.match(text(panel), /pide cambios/i);
  assert.equal(byClass(panel, "v-samelab").length, 0, "no approval to take away");
  const report = EN.textView("T-018-revisor-r0.md", "# Veredicto de claude:haiku: REQUEST_CHANGES\n\nFalta una prueba.\n", { sameLab: true });
  assert.equal(byClass(report, "v-samelab").length, 0);
  // an APPROVE of it, escalated or waiting: then it does take its place
  assert.equal(TK.standing(stuck, APPROVED).kind, "same_lab");
  assert.equal(AU.markApart(stuck, APPROVED), false);
});

// -- the fingerprint before an order (door.js `presence`, views/pleno.js `afterFingerprint`) ----------------------

test("presence: given, cancelled, without a key, and without the person verified", async () => {
  const keys = { rp: "orq.ejemplo.net", registered: [{ id: "AAEC", kind: "webauthn" }] };
  authenticator = async (o) => (asked.push(o), credential(0x05));
  assert.equal(await DR.presence(keys), true);
  const opts = asked.pop().publicKey;
  assert.equal(opts.userVerification, "required");
  assert.equal(opts.rpId, "orq.ejemplo.net");
  assert.equal(opts.allowCredentials.length, 1);
  assert.equal(opts.challenge.length, 32);
  authenticator = async () => { const e = new Error("no"); e.name = "NotAllowedError"; throw e; };
  await assert.rejects(DR.presence(keys), (e: any) => e.code === "cancelled" && /no se mandó nada/.test(e.message));
  await assert.rejects(DR.presence({ rp: "orq.ejemplo.net", registered: [] }), (e: any) => e.code === "closed");
  await assert.rejects(DR.presence({ rp: "orq.ejemplo.net", registered: [{ id: "AAEC", kind: "app" }] }), (e: any) => e.code === "closed");
  authenticator = async () => credential(0x01);          // present, not verified: a tap is not the fingerprint
  await assert.rejects(DR.presence(keys), (e: any) => e.code === "failed");
});

test("the order leaves only after the fingerprint, and not at all without it", async () => {
  const calls: string[] = [];
  const net = { presence: async () => { calls.push("huella"); return true; }, order: async (o: any) => { calls.push(o.op); return { ok: true }; } };
  await PL.afterFingerprint(net, { op: "pleno.on", hours: 4 });
  assert.deepEqual(calls, ["huella", "pleno.on"]);
  calls.length = 0;
  const refused = { ...net, presence: async () => { calls.push("huella"); throw new Error("No se confirmó la huella: no se mandó nada."); } };
  await assert.rejects(PL.afterFingerprint(refused, { op: "pleno.on", hours: 4 }), /no se mandó nada/);
  assert.deepEqual(calls, ["huella"]);
  calls.length = 0;
  await assert.rejects(PL.afterFingerprint({ order: net.order }, { op: "pleno.on", hours: 4 }), /no sabe pedir la huella/);
  assert.deepEqual(calls, []);
});

// -- an older orq: no pleno, no todo, no batch — and nothing breaks ----------------------------------------------

test("a snapshot from an older orq hides the three sections, and a later state with junk does not break them", () => {
  assert.equal(S.pleno, null);
  assert.equal(S.todo, null);
  assert.equal(S.batch, null);
  const c = ctx();
  assert.equal(PL.plenoCard(c), null);
  assert.equal(TT.todoCard(c), null);
  assert.equal(LT.integrateAllRow(c), null);
  assert.equal(LT.batchEndCard(), null);
  // a ticket without `batch` or `same_lab_audit` reads as before
  assert.equal(LT.batchText({ id: "T-001", state: "AWAITING_HUMAN" }), "");
  assert.equal(LT.batchLine({ id: "T-001" }), null);
  // what a broken or foreign computer could send instead
  for (const junk of [[], "x", 3, true, { steps: "no" }]) {
    apply({ t: "state", sid: "s1", pleno: junk, todo: junk, batch: junk });
    assert.equal(PL.plenoCard(c), null, `pleno ${JSON.stringify(junk)}`);
    assert.equal(TT.todoCard(c), null, `todo ${JSON.stringify(junk)}`);
    assert.equal(LT.integrateAllRow(c), null, `batch ${JSON.stringify(junk)}`);
  }
});

// -- A: full power ---------------------------------------------------------------------------------------------

test("the full power card, off: it offers to turn on (behind the fingerprint) unless this orq does not let the phone", () => {
  apply({ t: "state", sid: "s1", pleno: { active: false, may_on: true, max_hours: 24, trail: true } });
  const card = PL.plenoCard(ctx());
  assert.equal(card.dataset.pleno, "off");
  assert.match(text(card), /Encender/);
  assert.match(text(card), /Último resumen/);
  apply({ t: "state", sid: "s1", pleno: { active: false, may_on: false, max_hours: 24, trail: false } });
  const closed = PL.plenoCard(ctx());
  assert.doesNotMatch(text(closed), /Último resumen/);
  // A1: «Encender…» says where and how it is allowed, instead of the form (and asks for no fingerprint)
  const c = ctx();
  const button = byTag(closed, "button").find((b) => /Encender/.test(b.textContent)) as any;
  for (const fn of button.listeners.click) (fn as () => void)();
  assert.match(text(sheetRoot), /no deja encender ni alargar el poder pleno desde el teléfono/);
  assert.match(text(sheetRoot), /orq perfil cambiar pleno\.phone_on true/);
  assert.match(text(sheetRoot), /el Maestro no, ni con el poder pleno/);
  assert.equal(byTag(sheetRoot, "textarea").length, 0);
  assert.deepEqual(c.sent, []);
});

test("the full power card, on: objective, who, a countdown from `until`, and off / extend / summary", () => {
  const now = Date.now() / 1000;
  apply({ t: "state", sid: "s1", pleno: { active: true, may_on: true, max_hours: 24, trail: true, id: "P-1", by: "humano",
    start: now - 3600, until: now + 3 * 3600 + 120, objective: "Cerrar las reservas" } });
  const card = PL.plenoCard(ctx());
  assert.equal(card.dataset.pleno, "on");
  assert.match(text(card), /Cerrar las reservas/);
  assert.match(text(card), /quedan 3 h/);
  for (const word of ["Apagar", "Alargar", "Resumen"]) assert.match(text(card), new RegExp(word));
  const bar = byClass(card, "pl-bar")[0];
  assert.ok(bar.dataset.plUntil && bar.dataset.plStart);
});

test("the countdown and the form's rules", () => {
  assert.equal(PL.leftText(1000 + 30, 1000), "caduca ahora");
  assert.match(PL.leftText(1000 + 2 * 3600 + 600, 1000), /^quedan 2 h/);
  assert.equal(PL.leftText("x", 1000), "");
  assert.equal(PL.leftShare(0, 100, 50), 0.5);
  assert.equal(PL.leftShare(0, 100, 200), 0);
  assert.equal(PL.leftShare(100, 100, 50), 0);
  assert.ok(PL.formProblem(0, "algo", false), "0 hours");
  assert.ok(PL.formProblem(25, "algo", false, 24), "over the maximum");
  assert.ok(PL.formProblem(2.5, "algo", false), "not whole hours");
  assert.ok(PL.formProblem(4, "  ", false), "turning on needs an objective");
  assert.equal(PL.formProblem(4, "", true), "", "extending keeps the one it had");
  assert.ok(PL.formProblem(4, "x".repeat(1001), false), "too long");
  assert.equal(PL.formProblem(4, "Cerrar las reservas", false), "");
  // M1: extending never offers fewer hours than are left (extending counts from now)
  const now = 1_000_000;
  const on = { active: true, until: now + 19 * 3600 + 30 * 60 };
  assert.equal(PL.minHours(on, now), 20);
  assert.equal(PL.minHours({ active: false }, now), 1);
  assert.equal(PL.minHours({ active: true, until: now + 30 * 3600 }, now, 24), 24);
  assert.match(PL.formProblem(4, "", true, 24, 20), /Eso lo acortaría/);
  assert.equal(PL.formProblem(20, "", true, 24, 20), "");
});

// -- C: «Te toca» ------------------------------------------------------------------------------------------------

const TODO = { rev: "3be07c51a9d2", updated: 1, note: "", steps: [
  { n: 1, text: "Prueba el pago en el móvil (T-013)", done: true, done_by: "humano", done_at: 1 },
  { n: 2, text: "Decide el texto del correo", done: false, done_by: "", done_at: null },
] };

test("«Te toca»: one box per step, the progress, and the tickets a step names as links", () => {
  apply({ t: "state", sid: "s1", todo: TODO });
  const card = TT.todoCard(ctx());
  assert.equal(card.dataset.section, "tetoca");
  const boxes = elements(card).filter((e) => e.localName === "input");
  assert.equal(boxes.length, 2);
  assert.equal((boxes[0] as any).checked, true);
  assert.equal((boxes[1] as any).checked, false);
  assert.match(text(card), /Te queda 1 · 1 de 2 hechos/);
  const links = byTag(card, "a").map((a) => a.getAttribute("href"));
  assert.deepEqual(links.length, 1);
  assert.match(String(links[0]), /T-013/);
  assert.deepEqual(TT.ticketsIn("T-7, T-007 y XT-9 y T-12"), ["T-007", "T-012"]);
  apply({ t: "state", sid: "s1", todo: { ...TODO, steps: [] } });
  assert.equal(TT.todoCard(ctx()), null, "an empty list is not shown");
  apply({ t: "state", sid: "s1", todo: { ...TODO, steps: [], note: "no se pudo leer" } });
  assert.match(text(TT.todoCard(ctx())), /no se puede leer: no se pudo leer/);
});

test("«Te toca»: a tap sends the step, what it becomes and the revision seen; nothing else can be done from here", async () => {
  apply({ t: "state", sid: "s1", todo: TODO });
  const after = { ...TODO, rev: "aa11", steps: TODO.steps.map((s) => ({ ...s, done: true })) };
  const c = ctx({ "todo.mark": { text: "Paso 2 hecho.", todo: after } });
  const card = TT.todoCard(c);
  const box: any = elements(card).filter((e) => e.localName === "input")[1];
  box.checked = true;
  for (const fn of box.listeners.change) (fn as () => void)();
  await new Promise((r) => setTimeout(r, 10));
  assert.deepEqual(c.sent, [{ op: "todo.mark", n: 2, done: true, rev: "3be07c51a9d2" }]);
  assert.equal(S.todo.rev, "aa11", "the list the computer answered is kept at once");
  const src = readFileSync(new URL("../web/views/tetoca.js", import.meta.url), "utf8");
  assert.doesNotMatch(src, /todo\.(put|clear)/, "the phone never puts or clears the list");
});

// -- B: «Integrar todos» -----------------------------------------------------------------------------------------

const PLAN = { target: "main", problem: "", rehearsed: true, ahead: [],
  places: [{ id: "T-019", title: "Exportar", reason: "el primero que llegó", commit: "ab12" },
    { id: "T-018", title: "Avisos", reason: "después de T-019", commit: "cd34" }],
  left: [{ id: "T-020", title: "Festivos", reason: "choca con T-019", files: ["src/horario.ts"], clashes_with: ["T-019"] }] };

test("«Integrar todos» is offered with two or more, and the plan shows order, reasons and who is left out", () => {
  apply({ t: "state", sid: "s1", batch: { candidates: 1, last: null } });
  assert.equal(LT.integrateAllRow(ctx()), null);
  apply({ t: "state", sid: "s1", batch: { candidates: 3, last: null } });
  assert.match(text(LT.integrateAllRow(ctx())), /Integrar todos \(3\)/);
  const view = LT.planView(PLAN);
  const said = text(view);
  assert.ok(said.indexOf("T-019") < said.indexOf("T-018"), "in its order");
  assert.match(said, /el primero que llegó/);
  assert.match(said, /Quedan fuera \(1\)/);
  assert.match(said, /choca con T-019/);
  assert.match(said, /src\/horario\.ts/);
  assert.match(text(LT.planView(PLAN, { changed: true })), /El plan cambió mientras lo mirabas: no se pidió nada/);
  assert.match(text(LT.planView({ ...PLAN, problem: "la rama no existe" })), /No hay plan: la rama no existe/);
  assert.deepEqual(LT.shownOf(PLAN), [{ id: "T-019", commit: "ab12" }, { id: "T-018", commit: "cd34" }]);
  assert.deepEqual(LT.shownOf(null), []);
  // M2: what happens on a yes says whether the branch is published, as the terminal does
  assert.match(LT.ruleText({ ...PLAN, publishes: true }), /se publica la rama \(nunca forzado\)/);
  assert.doesNotMatch(LT.ruleText({ ...PLAN, publishes: true }), /nunca hace push/);
  assert.match(LT.ruleText({ ...PLAN, publishes: false }), /orq nunca hace push/);
  assert.match(LT.ruleText(PLAN), /orq nunca hace push/, "an orq that does not say it: as before");
  // B4: how many are left out, even if the list of them is cut
  assert.match(text(LT.planView({ ...PLAN, left_total: 75 })), /Quedan fuera \(75\)/);
});

test("B7: a second tap on «Integrar todos» while its sheet is open opens nothing and asks for nothing", async () => {
  let release: (v: unknown) => void = () => {};
  const sent: any[] = [];
  const c = { net: { order: (o: any) => (sent.push(o), new Promise((r) => { release = r; })) } };
  const first = LT.openBatchPlan(c);
  const second = LT.openBatchPlan(c);
  assert.equal(sent.length, 1);
  release({ plan: PLAN });
  const [a, b] = await Promise.all([first, second]);
  assert.equal(a, b);
  a.close();
  const third = LT.openBatchPlan(c);
  assert.equal(sent.length, 2, "once closed, a tap opens it again");
  release({ plan: PLAN });
  (await third).close();
});

test("a ticket of a batch says whether it goes in now or waits its turn, and a stopped batch says where and why", () => {
  assert.equal(LT.batchText({ state: "MERGING", batch: { pos: 1, total: 2, running: true, wait: "" } }), "Lote · 1 de 2 · se integra ahora");
  assert.equal(LT.batchText({ state: "AWAITING_HUMAN", batch: { pos: 2, total: 2, running: false, wait: "antes va T-019" } }),
    "Lote · 2 de 2 · espera su turno: antes va T-019");
  apply({ t: "state", sid: "s1", batch: { candidates: 0, last: { batch: "L-1", at: Date.now() / 1000, failed: "T-019", stopped: true,
    text: "Lote parado: 0 de 2 integrados. no entró T-019: la compuerta falló; no se intentaron T-018." } } });
  const card = LT.batchEndCard();
  assert.ok(card.classList.contains("tone-bad"));
  assert.match(text(card), /Lote parado: 0 de 2 integrados/);
  assert.match(text(card), /no entró T-019: la compuerta falló/);
  assert.match(String(byTag(card, "a")[0].getAttribute("href")), /T-019/);
  stored.set("orq.lote.visto", "L-1");
  assert.equal(LT.batchEndCard(), null, "once seen on this phone it goes");
});

// -- the shell carries the new modules (an installed app would miss them otherwise) ------------------------------

test("the service worker's shell lists the new modules", () => {
  const sw = readFileSync(new URL("../web/sw.js", import.meta.url), "utf8");
  for (const f of ["audit.js", "views/pleno.js", "views/lote.js", "views/tetoca.js"]) assert.ok(sw.includes(`'${f}'`), f);
});
