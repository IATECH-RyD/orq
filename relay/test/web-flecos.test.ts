// Six loose ends of the phone client (T-127), under a fake DOM: what holds a ticket on its card in «Actividad», the
// colour of an agent that repeats a call, a relocated citation, what approving does, and an order that outlasts the
// app's wait. The card and the list of «Espacio» draw on a canvas: the walk in Chrome covers them (e2e/recorrido.mjs).

import { after, before, beforeEach, describe, test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { FakeElement, byClass, byTag, install } from "./fake-dom.ts";

let S: any;
let apply: any;
let AC: any;
let RV: any;
let TK: any;
let UI: any;
let NET: any;
let KEYS: any;

const V = JSON.parse(readFileSync(fileURLToPath(new URL("../../docs/protocolo-rc-vectores.json", import.meta.url)), "utf8"));
const roots: Record<string, FakeElement> = { "toast-root": new FakeElement("div"), "sheet-root": new FakeElement("div") };
const sockets: any[] = [];

/** A socket that keeps what was sent; the test says what arrives. */
class Socket {
  static OPEN = 1;
  readyState = 1;
  sent: any[] = [];
  onopen?: () => void;
  onmessage?: (event: { data: string }) => void;
  onclose?: (event: object) => void;
  constructor() {
    sockets.push(this);
  }
  send(text: string) {
    this.sent.push(JSON.parse(text));
  }
  close() {}
  arrive(frame: object) {
    this.onmessage!({ data: JSON.stringify(frame) });
  }
}

/** Just enough of IndexedDB for keys.js to keep the house key: it forgets everything. */
const emptyDb = {
  open() {
    const req: any = {
      result: {
        close() {},
        transaction() {
          const t: any = { objectStore: () => ({ get: () => ({}), put: () => ({}), delete: () => ({}) }) };
          setImmediate(() => t.oncomplete());
          return t;
        },
      },
    };
    setImmediate(() => req.onsuccess());
    return req;
  },
};

describe("flecos de la web y la app (T-127)", () => {
  // all in one block, with the globals put back: index.js runs the relay's tests in this same process
  const GLOBALS = ["Node", "Element", "document", "window", "requestAnimationFrame", "localStorage", "sessionStorage", "WebSocket",
    "indexedDB", "location", "fetch", "setTimeout"];
  const kept = new Map<string, PropertyDescriptor | undefined>();
  after(() => {
    for (const [name, was] of kept) {
      if (was) Object.defineProperty(globalThis, name, was);
      else delete (globalThis as any)[name];
    }
  });

  before(async () => {
    for (const name of GLOBALS) kept.set(name, Object.getOwnPropertyDescriptor(globalThis, name));
    install();
    const g = globalThis as any;
    Object.assign(g.document, {
      documentElement: new FakeElement("html"),
      addEventListener() {},
      removeEventListener() {},
      querySelector: () => null,
      querySelectorAll: () => [],
      getElementById: (id: string) => roots[id] ?? null,
    });
    g.window = { addEventListener() {}, removeEventListener() {}, matchMedia: () => ({ matches: false, addEventListener() {} }) };
    g.requestAnimationFrame = (fn: () => void) => fn();
    const stored = new Map<string, string>();
    g.localStorage = g.sessionStorage = {
      getItem: (k: string) => stored.get(k) ?? null,
      setItem: (k: string, v: string) => void stored.set(k, String(v)),
      removeItem: (k: string) => void stored.delete(k),
    };
    g.WebSocket = Socket;
    g.indexedDB = emptyDb;
    Object.defineProperty(globalThis, "location", { configurable: true, value: { protocol: "https:", host: "relay.test", hash: "" } });
    g.fetch = async () => ({ ok: true, status: 200, json: async () => ({}) });
    // a toast stays for seconds: its timer must not hold the run open
    const real = g.setTimeout;
    g.setTimeout = (fn: () => void, ms?: number) => {
      const timer = real(fn, ms);
      if (Number(ms) > 1000) timer.unref?.();
      return timer;
    };
    const proto = FakeElement.prototype as any;
    proto.querySelector = () => null;
    proto.querySelectorAll = () => [];
    proto.showModal = function () {};
    proto.close = function () {};
    proto.focus = function () {};
    proto.scrollIntoView = function () {};
    proto.after = function (node: FakeElement) {
      this.parentNode.append(node);
    };
    Object.defineProperty(proto, "isConnected", { configurable: true, get() { return !!this.parentNode; } });
    // @ts-ignore: plain JS modules of the web client
    ({ S, apply } = await import("../web/state.js"));
    // @ts-ignore
    AC = await import("../web/views/actividad.js");
    // @ts-ignore
    RV = await import("../web/views/revision.js");
    // @ts-ignore
    TK = await import("../web/views/ticket.js");
    // @ts-ignore
    UI = await import("../web/ui.js");
    // @ts-ignore
    NET = await import("../web/net.js");
    // @ts-ignore
    KEYS = await import("../web/keys.js");
  });

  beforeEach(() => {
    roots["toast-root"].replaceChildren();
    roots["sheet-root"].replaceChildren();
  });

  const toasts = () => byClass(roots["toast-root"], "toast").map((t) => ({ text: t.textContent, error: t.classList.contains("error") }));
  const click = (el: FakeElement) => (el.listeners.click as ((e: object) => void)[]).forEach((fn) => fn({ preventDefault() {} }));
  const settle = () => new Promise((ok) => setImmediate(ok));
  const scroller = () => ({ scrollHeight: 0, scrollTop: 0, clientHeight: 0, offsetTop: 0, offsetParent: null, scrollTo() {}, addEventListener() {}, removeEventListener() {} });

  test("«Actividad» says on a ticket's card what holds it and since when, and nothing once it is free", () => {
    const since = new Date().setHours(9, 5, 0, 0) / 1000;
    const held = { id: "T-010", kind: "implement", title: "Sumar", state: "QUEUED", updated: 1,
      wait: { kind: "seat", text: "Espera plaza: ya hay 2 agentes en marcha", since } };
    S.sid = "s1";
    apply({ t: "snapshot", sid: "s1", tickets: [held], fleet: [], decisions: [], todo: null });
    S.conversation = { id: "C-1", title: "", events: [{ ts: 1, agent_id: "maestro", kind: "user", summary: "", parent: null, data: { text: "[aviso de orq] T-010 está en cola.", internal: "aviso" } }] };
    const root = new FakeElement("div");
    const view = AC.mount(root, { scroller: scroller(), net: null });
    const lines = () => byClass(root, "ctk-wait").map((e) => e.textContent);
    assert.deepEqual(lines(), [`Espera plaza: ya hay 2 agentes en marcha · ${TK.sinceText(since)}`]);
    assert.match(lines()[0], /desde \d{2}:\d{2}$/);
    apply({ t: "snapshot", sid: "s1", tickets: [{ ...held, wait: null }], fleet: [], decisions: [], todo: null });
    view.update(new Set(["tickets"]));
    assert.deepEqual(lines(), []);
    view.unmount();
  });

  test("an agent going round has a state colour of its own, unlike any other state", () => {
    const pill = UI.agentPill("DA VUELTAS");
    assert.equal(pill.className, "pill as-loop");
    assert.equal(pill.textContent, "DA VUELTAS");
    const css = readFileSync(new URL("../web/style.css", import.meta.url), "utf8");
    assert.match(css, /\.as-loop \{ --st: var\(--loop\); \}/);
    const values = [...css.matchAll(/--loop: (#[0-9a-f]{6});/g)].map((m) => m[1]);
    assert.equal(values.length, 3, "dark, light by the system and light by choice");
    for (const value of values) {
      assert.ok(!new RegExp(`--(warn|quota|bad|ok|perm|accent): ${value};`).test(css), value);
    }
  });

  test("a finding whose citation orq moved says the line the reviewer gave; the others say nothing", () => {
    const finding = { severity: "major", file: "a.py", line: 20, problem: "Se rompe.", citation: "ok" };
    const panel = (extra: object) => RV.reviewPanel({ reviews: [{ round: 0, verdict: "REQUEST_CHANGES", summary: "", report: "",
      author_report: "", criteria: [], not_checked: [], findings: [{ ...finding, ...extra }] }] }, { reviewerOf: () => ({ model: "haiku" }), fileHref: () => "" });
    assert.match(panel({ line_given: 3 }).textContent, /Línea recolocada: el revisor dio la 3\./);
    assert.match(byClass(panel({ line_given: 3 }), "rv-at")[0].textContent, /a\.py:20/);
    assert.doesNotMatch(panel({}).textContent, /recolocada/);
  });

  test("the sheet of more actions says what approving does, as the terminal does", () => {
    S.sid = "s1";
    S.sessions = [{ sid: "s1", online: true }];
    S.link = "open";
    S.phase = "ready";
    const ticket = { id: "T-001", title: "Sumar", state: "AWAITING_HUMAN", waiting_for: { action: "integrate" } };
    const row = TK.actionButtons({ net: {} }, ticket, ["integrate", "approve", "requeue", "cancel"], () => {});
    click(byTag(row, "button").at(-1)!);
    const item = byTag(roots["sheet-root"], "button").find((b) => b.textContent.startsWith("Aprobar"))!;
    assert.equal(item.textContent, "AprobarSe cierra si no le queda trabajo sin integrar; si lo tiene, queda esperando para integrarlo");
  });

  test("integrating that outlasts the wait is not said to have failed, and a late «no» is told", async () => {
    let late: ((err: Error) => void) | null = null;
    const net = { order: (_body: object, opts: any) => {
      late = opts.late;
      return Promise.reject(new NET.OrderError("El ordenador no contestó a tiempo.", "timeout"));
    } };
    const done = TK.runAction({ net }, { id: "T-001", title: "Sumar" }, "integrate");
    await settle();
    click(byTag(roots["sheet-root"], "button").find((b) => b.textContent === "Integrar")!);
    assert.equal(await done, false);
    assert.deepEqual(toasts(), [{ error: false,
      text: "La orden sigue en curso: el ordenador aún no ha contestado. El resultado llegará por el estado de T-001." }]);
    roots["toast-root"].replaceChildren();
    late!(new Error("La rama cambió después de la revisión. Para integrarlo igualmente: orq ticket integrate T-001 --accept-changes"));
    assert.deepEqual(toasts(), [{ error: true, text: "T-001: La rama cambió después de la revisión." }]);
  });

  test("an order that fails for another reason is still said as a failure", async () => {
    const net = { order: () => Promise.reject(new NET.OrderError("No se puede.", "rejected")) };
    assert.equal(await TK.runAction({ net }, { id: "T-001", title: "Sumar" }, "approve"), false);
    assert.deepEqual(toasts(), [{ error: true, text: "No se puede." }]);
  });

  test("the client gives up waiting with code timeout, and hands a «no» that arrives afterwards to `late`", async () => {
    const derived = await KEYS.derive(KEYS.b64urlToBytes(V.pairing.secret));
    const net = NET.createNet({ creds: { dev: V.pairing.dev, auth: derived.auth, key: derived.key, seal: derived.seal } });
    await net.start();
    const socket = sockets.at(-1);
    const sid = V.pairing.sid;
    socket.arrive({ t: "welcome", v: 2, door: "off", key: { pc: V.pairing.pc, kid: V.house.kid, wrap: V.house.wrap.sealed },
      sessions: [{ sid, pc: V.pairing.pc, online: true }] });
    for (let i = 0; i < 200 && S.link !== "open"; i++) await new Promise((ok) => setTimeout(ok, 5));
    assert.equal(S.link, "open");

    const said: string[] = [];
    const send = () => net.order({ op: "ticket.integrate", id: "T-001" }, { timeout: 5, late: (err: Error) => said.push(err.message) });
    for (const ok of [false, true]) {
      await assert.rejects(send(), (err: any) => err.code === "timeout");
      const n = socket.sent.filter((f: any) => f.t === "order").at(-1).n;
      // in the clear only a «no» counts (the relay's); a «yes» must come sealed
      socket.arrive({ t: "result", sid, n, ok, error: "La orden no llegó." });
      socket.arrive({ t: "result", sid, n, ok, error: "La orden no llegó." });        // said once
      await settle();
    }
    assert.deepEqual(said, ["La orden no llegó."]);
    net.stop();
  });
});
