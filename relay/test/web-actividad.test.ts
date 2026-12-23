// The chat is only the conversation (T-068): what goes to it and what goes to «Actividad» (actividad.js), the two
// views under a fake DOM, that nothing moves the person while they read higher up, and that a new picture of the
// computer takes nothing away. The screens are walked in Chrome (relay/test/e2e/recorrido.mjs); what the computer
// does with the Maestro's log is in tests/test_chat_limpio.py.

import { after, before, beforeEach, describe, test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { FakeElement, byClass, elements, install } from "./fake-dom.ts";

let S: any;
let apply: any;
let AC: any;
let chat: any;
let activity: any;
const stored = new Map<string, string>();

// `node --test relay/test/` runs every file in one process: what this one puts in place stays inside its own suite,
// and the globals go back to what the files before it had set.
describe("el chat limpio", () => {
  const GLOBALS = ["Node", "Element", "document", "window", "requestAnimationFrame", "localStorage", "sessionStorage"];
  const kept = new Map<string, unknown>();
  after(() => {
    for (const [name, value] of kept) (globalThis as any)[name] = value;
  });

  before(async () => {
    const g = globalThis as any;
    for (const name of GLOBALS) kept.set(name, g[name]);
    install();
    Object.assign(g.document, { documentElement: new FakeElement("html"), addEventListener() {}, removeEventListener() {}, getElementById: () => null, querySelector: () => null, querySelectorAll: () => [] });
    g.window = { addEventListener() {}, removeEventListener() {}, matchMedia: () => ({ matches: false, addEventListener() {} }) };
    g.requestAnimationFrame = (fn: () => void) => fn();
    const storage = {
      getItem: (k: string) => (stored.has(k) ? stored.get(k) : null),
      setItem: (k: string, v: string) => void stored.set(k, String(v)),
      removeItem: (k: string) => void stored.delete(k),
    };
    g.localStorage = storage;
    g.sessionStorage = storage;
    const proto = FakeElement.prototype as any;
    const match = (e: FakeElement, sel: string) => (sel.startsWith(".") ? e.classList.contains(sel.slice(1)) : e.localName === sel);
    proto.querySelectorAll = function (sel: string) {
      return elements(this).slice(1).filter((e) => match(e, sel));
    };
    proto.querySelector = function (sel: string) {
      return this.querySelectorAll(sel)[0] ?? null;
    };
    proto.insertBefore = function (node: FakeElement, ref: FakeElement) {
      node.remove();
      node.parentNode = this;
      this.childNodes.splice(this.childNodes.indexOf(ref), 0, node);
    };
    proto.after = function (node: FakeElement) {
      const list = this.parentNode.childNodes;
      node.remove();
      node.parentNode = this.parentNode;
      list.splice(list.indexOf(this) + 1, 0, node);
    };
    proto.scrollIntoView = function () {};
    Object.defineProperty(proto, "lastElementChild", { configurable: true, get() { return this.children.at(-1) ?? null; } });
    Object.defineProperty(proto, "isConnected", { configurable: true, get() { return !!this.parentNode; } });
    // one item is 100 px: enough to say where a person is in a list
    Object.defineProperty(proto, "offsetHeight", { configurable: true, get: () => 100 });
    Object.defineProperty(proto, "offsetTop", { configurable: true, get() { return this.parentNode ? this.parentNode.childNodes.indexOf(this) * 100 : 0; } });
    // @ts-ignore: plain JS modules of the web client
    ({ S, apply } = await import("../web/state.js"));
    // @ts-ignore
    AC = await import("../web/actividad.js");
    // @ts-ignore
    chat = await import("../web/views/conversacion.js");
    // @ts-ignore
    activity = await import("../web/views/actividad.js");
  });

  let clock = 1000;
  const ev = (kind: string, data: object = {}, more: object = {}) => ({ ts: ++clock, agent_id: "maestro", kind, summary: "", parent: null, data, ...more });
  const me = (text: string) => ev("user", { text });
  const notice = (text: string) => ev("user", { text, internal: "aviso" });
  const said = (text: string) => ev("text", { text });
  const ran = (id: string, command: string) => ev("tool_start", { id, name: "Bash", input: { command } }, { summary: "Bash " + command });
  const output = (id: string, text: string) => ev("tool_end", { id, name: "Bash", is_error: false, output: text });
  const done = () => ev("result", { ok: true });

  /** A conversation with one of everything. */
  function sample() {
    return [
      me("¿Cómo lo repartes?"),
      said("Lo parto en tres."),
      ran("t1", "orq ticket new --title Calendario"),
      output("t1", "T-012 creado"),
      ev("status", { orq: true }, { agent_id: "orq", summary: "T-012: AUTOR" }),
      done(),
      notice("[aviso de orq] T-012 pasó las compuertas."),
      ran("t2", "orq status"),
      output("t2", "1 agente en marcha"),
      said("[registro] Miré el estado: nada para ti."),
      done(),
      notice("[mensaje de Inicio] El PC se reinicia a las 8."),
      said("[registro] Anotado.\nInicio dice que el PC se reinicia a las 8: cierra lo que tengas."),
      done(),
      ev("user", { text: "[orq: relevo] resume", internal: "relevo" }),
      said("1. Quiere reservas. Resumen para quien siga."),
      done(),
      ev("status", { orq: true, artifact: { id: "A-001", name: "maestro/A-001/plan.md", title: "Plan", version: 1 } }, { agent_id: "orq", summary: "Artefacto publicado" }),
    ];
  }

  function screen() {
    const scroller: any = {
      scrollHeight: 2000, scrollTop: 1400, clientHeight: 600, offsetTop: 0, offsetParent: null, moves: 0, listeners: {} as any,
      scrollTo({ top }: { top: number }) { this.moves += 1; this.scrollTop = top - this.clientHeight; },
      addEventListener(name: string, fn: () => void) { this.listeners[name] = fn; },
      removeEventListener() {},
    };
    const ctx = { scroller, net: null, quiet() {}, go() {}, voice: () => ({ toggle() {}, refresh() {}, dispose() {} }) };
    return { scroller, ctx, root: new FakeElement("div") };
  }

  let convs = 0;
  /** A phone joined to a computer that is on, with `events` as the conversation. */
  function phone(events: object[]) {
    stored.clear();
    Object.assign(S, { phase: "ready", link: "open", sid: "s1", sessions: [{ sid: "s1", online: true }], has: true, tickets: [], stream: "" });
    S.conversation = { id: "C-" + ++convs, title: "", events: [] };
    S.maestro = { lab: "anthropic", model: "opus", context: {} };
    for (const e of events) apply({ t: "ev", sid: "s1", ev: e });
  }

  const text = (el: any) => el.textContent as string;
  const log = (root: any) => byClass(root, "conv-log")[0];

  beforeEach(() => phone(sample()));

  test("the chat holds the person's words, the Maestro's for them and what it publishes; nothing else", () => {
    const { ctx, root } = screen();
    chat.mount(root, ctx);
    const shown = text(log(root));
    for (const want of ["¿Cómo lo repartes?", "Lo parto en tres.", "cierra lo que tengas", "Artefacto publicado"]) assert.ok(shown.includes(want), want);
    for (const not of ["orq ticket new", "orq status", "T-012 creado", "aviso de orq", "pasó las compuertas", "Inicio] El PC",
      "[registro]", "nada para ti", "Anotado", "T-012: AUTOR", "Resumen para quien siga", "orq → Maestro"]) assert.ok(!shown.includes(not), not);
    assert.equal(byClass(root, "acts").length + byClass(root, "orq-msg").length + byClass(root, "ctk").length, 0);
    assert.equal(byClass(root, "say").length, 2);
  });

  test("a turn that failed still says so in the chat", () => {
    phone([me("hola"), ev("result", { ok: false, error: "sin cuota" })]);
    const { ctx, root } = screen();
    chat.mount(root, ctx);
    assert.match(text(byClass(root, "bad")[0]), /sin cuota/);
  });

  test("Actividad holds everything else, in order, with each order in sight and its result folded", () => {
    const { ctx, root } = screen();
    activity.mount(root, ctx);
    const shown = text(log(root));
    const wanted = ["orq ticket new --title Calendario", "T-012: AUTOR", "pasó las compuertas", "orq status", "Miré el estado: nada para ti.",
      "Otra sesión → Maestro", "El PC se reinicia", "Anotado.", "Resumen para quien siga"];
    let at = -1;
    for (const want of wanted) {
      const next = shown.indexOf(want);
      assert.ok(next > at, `${want} (${next} tras ${at})`);
      at = next;
    }
    for (const not of ["¿Cómo lo repartes?", "Lo parto en tres.", "cierra lo que tengas"]) assert.ok(!shown.includes(not), not);
    assert.equal(byClass(root, "act").length, 2);
    for (const body of byClass(root, "act-d")) assert.equal((body as any).hidden, true);
    assert.match(text(byClass(root, "act-d")[0]), /T-012 creado/);
  });

  test("the card counts what is new in Actividad since it was last opened, and opening it clears the count", () => {
    const entries = AC.activityTimes(S.conversation.events).length;
    assert.equal(entries, 9);
    assert.equal(AC.newActivity(S.conversation.events, "s1"), entries);
    let view = screen();
    chat.mount(view.root, view.ctx);
    assert.equal(text(byClass(view.root, "conv-new")[0]), "9");

    const seen = screen();
    const open = activity.mount(seen.root, seen.ctx);
    assert.equal(AC.newActivity(S.conversation.events, "s1"), 0);
    assert.equal(byClass(seen.root, "act-new").length, 0);          // the first visit: no line, all of it is new
    open.unmount();

    view = screen();
    const talk = chat.mount(view.root, view.ctx);
    const tag = byClass(view.root, "conv-new")[0] as any;
    assert.equal(tag.hidden, true);
    const late = ran("t9", "orq lock");
    apply({ t: "ev", sid: "s1", ev: late });
    talk.update(new Set(["ev"]), late);
    assert.equal(tag.hidden, false);
    assert.equal(text(tag), "1");

    const again = screen();
    activity.mount(again.root, again.ctx);
    assert.equal(byClass(again.root, "act-new").length, 1);
  });

  test("higher up, a new message moves nothing and the arrow counts it; at the end it is followed", () => {
    const { ctx, root, scroller } = screen();
    const view = chat.mount(root, ctx);
    const arrow = byClass(root, "conv-jump")[0] as any;
    const count = byClass(root, "conv-jump-n")[0] as any;
    const arrive = (e: any) => {
      apply({ t: "ev", sid: "s1", ev: e });
      view.update(new Set(["ev"]), e);
    };
    let moves = scroller.moves;
    arrive(said("Al final."));
    assert.equal(scroller.moves, moves + 1);
    assert.equal(arrow.hidden, true);

    scroller.scrollTop = 200;
    scroller.listeners.scroll();
    moves = scroller.moves;
    arrive(ran("t3", "orq status"));
    arrive(said("[registro] sin novedad"));
    assert.equal(arrow.hidden, true);                 // nothing came for the chat
    arrive(said("Uno."));
    arrive(done());
    arrive(said("Dos."));
    assert.equal(scroller.moves, moves);
    assert.equal(scroller.scrollTop, 200);
    assert.equal(arrow.hidden, false);
    assert.equal(count.hidden, false);
    assert.equal(text(count), "2");

    // another tab and back: where they were, with the same count
    view.unmount();
    scroller.scrollTop = 0;
    const back = screen();
    back.scroller.scrollTop = 0;
    chat.mount(back.root, back.ctx);
    assert.equal(back.scroller.scrollTop, 200);
    assert.equal(back.scroller.moves, 0);
    assert.equal(text(byClass(back.root, "conv-jump-n")[0]), "2");
  });

  test("a new picture of the computer takes nothing the phone had, and does not move the person", () => {
    const { ctx, root, scroller } = screen();
    const view = chat.mount(root, ctx);
    scroller.scrollTop = 100;
    scroller.listeners.scroll();
    const before = S.conversation.events.length;
    // the picture brings only the last of the saved transcript
    apply({ t: "snapshot", sid: "s1", maestro: S.maestro, conversation: { id: S.conversation.id, events: S.conversation.events.slice(-4) } });
    view.update(new Set(["snapshot"]), null);
    assert.equal(S.conversation.events.length, before);
    assert.equal(scroller.scrollTop, 100);
    assert.ok(text(log(root)).includes("¿Cómo lo repartes?"));
    // another conversation starts clean
    apply({ t: "snapshot", sid: "s1", conversation: { id: "otra", events: [me("nueva")] } });
    assert.equal(S.conversation.events.length, 1);
  });

  test("a picture with older messages before its last events: in order, each once, also when the next one arrives", () => {
    phone([]);
    const messages: any[] = [];
    const events: any[] = [];
    for (let k = 0; k < 5; k++) {
      if (k) for (let n = 0; n < 300; n++) events.push(ran(`o${k}-${n}`, "orq status"));
      const m = k % 2 ? said(`mensaje ${k}`) : me(`mensaje ${k}`);
      messages.push(m);
      events.push(m);
    }
    // as the computer pictures it: the older messages and the last 120 events (tests/test_chat_limpio.py)
    const picture = (all: any[]) => [...all.slice(0, -120).filter((e) => e.kind !== "tool_start"), ...all.slice(-120)];
    const arrive = (all: any[]) => apply({ t: "snapshot", sid: "s1", maestro: S.maestro, conversation: { id: S.conversation.id, events: picture(all) } });
    const { ctx, root } = screen();
    const view = chat.mount(root, ctx);
    const shown = () => byClass(log(root), "me-t").concat(byClass(log(root), "say")).length;
    const order = () => [...text(log(root)).matchAll(/mensaje (\d)/g)].map((m) => Number(m[1]));

    arrive(events);
    view.update(new Set(["snapshot"]), null);
    assert.equal(S.conversation.events.length, 124);
    assert.deepEqual(order(), [0, 1, 2, 3, 4]);

    // the next picture, after more orders and one more message
    const more = [...events, ...Array.from({ length: 200 }, (_, n) => ran(`z${n}`, "orq lock")), said("mensaje 5")];
    arrive(more);
    view.update(new Set(["snapshot"]), null);
    assert.deepEqual(order(), [0, 1, 2, 3, 4, 5]);
    assert.equal(shown(), 6);
    const times = S.conversation.events.map((e: any) => e.ts);
    assert.deepEqual(times, [...new Set(times)].sort((a: any, b: any) => a - b));
  });

  test("on the phone, hours of orders do not push the messages out either", () => {
    phone([]);
    const first = me("el primero");
    const live = (e: any) => apply({ t: "ev", sid: "s1", ev: e });
    live(first);
    live(said("el segundo"));
    for (let n = 0; n < 600; n++) live(ran(`c${n}`, "orq status"));
    assert.equal(S.conversation.events.length, 400);
    assert.deepEqual(S.conversation.events.slice(0, 2).map((e: any) => e.data.text), ["el primero", "el segundo"]);
    // what is kept for when there is no relay (net.js) keeps them as well
    assert.equal(AC.capEvents(S.conversation.events, 180)[0], first);
  });

  test("a publication that arrives live and then in the picture, with another time, is one card", () => {
    phone([me("hazme un plan")]);
    const art = { id: "A-001", name: "maestro/A-001/plan.md", title: "Plan", version: 1 };
    const note = () => ev("status", { orq: true, artifact: art }, { agent_id: "orq" });
    const saved = note();
    apply({ t: "ev", sid: "s1", ev: note() });
    apply({ t: "snapshot", sid: "s1", maestro: S.maestro, conversation: { id: S.conversation.id, events: [...S.conversation.events.slice(0, 1), saved] } });
    const { ctx, root } = screen();
    chat.mount(root, ctx);
    assert.equal(byClass(root, "conv-art").length, 1);
  });

  test("what is being written shows without the log, not even half the mark", () => {
    assert.equal(AC.saidSoFar("Hola.\n[regi"), "Hola.");
    assert.equal(AC.saidSoFar("[registro] miré"), "");
    assert.equal(AC.saidSoFar("[registro] miré\nPara ti"), "Para ti");
  });

  test("the mark and its rule are the computer's", () => {
    const python = readFileSync(new URL("../../src/orq/core/maestro.py", import.meta.url), "utf8");
    assert.equal(/^REGISTRO = "(.*)"/m.exec(python)?.[1], AC.REGISTRO);
    const cases = JSON.parse(readFileSync(new URL("../../tests/registro_casos.json", import.meta.url), "utf8"));
    for (const c of cases) assert.deepEqual(AC.splitRegistro(c.text), { said: c.said, log: c.log }, c.name);
  });
});
