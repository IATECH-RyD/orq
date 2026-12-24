// An agent that makes the same call again and again, as its screen shows it (T-110), under a fake DOM.

import { before, test } from "node:test";
import assert from "node:assert/strict";
import { FakeElement, byClass, elements, install } from "./fake-dom.ts";

let S: any;
let apply: any;
let AG: any;
const onWindow: Record<string, Set<() => void>> = {};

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
  AG = await import("../web/views/agente.js");
});

const agent = (extra: Record<string, unknown> = {}) => ({
  id: "a1", number: "1", role: "autor", engine: "claude", model: "opus", lab: "anthropic", lab_name: "Anthropic",
  ticket: "T-001", parent: null, state: "HERRAMIENTA", activity: "Bash: npm test", live: true, conversation: false,
  started: 1, ended: null, turns: 1, cost: 0, tokens_in: 0, tokens_out: 0, context: null, tools: 5, error: "", ...extra,
});

function lines(fleet: any): string[] {
  S.sid = "s1";
  apply({ t: "snapshot", sid: "s1", tickets: [], fleet: [fleet], decisions: [], todo: null });
  const root = new FakeElement("div");
  const view = AG.mount(root, { setTitle() {}, net: { order: async () => ({ agent: null, events: [] }) } }, ["a1"]);
  const out = byClass(root, "agh-act").map((e: any) => e.textContent);
  view.unmount();
  return out;
}

test("an agent that repeats a call says how many times and which one, above what it does now", () => {
  assert.deepEqual(lines(agent({ state: "DA VUELTAS", loop: { times: 7, call: "Bash: npm test" } })),
    ["Da vueltas: repite la misma llamada (7 seguidas): Bash: npm test", "Bash: npm test"]);
});

test("without it, from an older computer, or once it ended, nothing is said", () => {
  assert.equal(lines(agent({ loop: null })).length, 1);
  assert.equal(lines(agent()).length, 1);
  assert.equal(lines(agent({ live: false, ended: 2, state: "DETENIDO", loop: { times: 7, call: "x" } })).length, 1);
});
