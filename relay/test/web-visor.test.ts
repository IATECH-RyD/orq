// The viewer of artefacts and the way back from it (T-099): relay/web/historia.js (every entry of the browser's
// history knows its place), the order the viewer goes through (relay/web/artefactos.js `walk`, `around`) and what a
// finger or a key asks for (relay/web/visor.js). The screens are walked in Chrome (relay/test/e2e/recorrido.mjs).

import { before, test } from "node:test";
import assert from "node:assert/strict";
import { FakeElement, install } from "./fake-dom.ts";

let H: any;
let V: any;
let A: any;

before(async () => {
  install();
  (globalThis as any).getComputedStyle = (el: any) => ({ overflowX: el.sideways ? "auto" : "visible" });
  // @ts-ignore: plain JS modules of the web client
  H = await import("../web/historia.js");
  // @ts-ignore
  V = await import("../web/visor.js");
  // @ts-ignore
  A = await import("../web/artefactos.js");
});

/** A browser's history: entries with an address and a state, and what the app does with it. */
class Browser {
  entries: { hash: string; state: any }[] = [{ hash: "", state: null }];
  k = 0;
  get state() {
    return this.entries[this.k].state;
  }
  get hash() {
    return this.entries[this.k].hash;
  }
  replaceState(state: any, _t: string, hash?: string) {
    this.entries[this.k] = { hash: hash ?? this.hash, state: structuredClone(state) };
  }
  pushState(state: any, _t: string, hash: string) {
    this.entries.splice(this.k + 1, Infinity, { hash, state: structuredClone(state) });
    this.k += 1;
  }
  /** A link followed: a new entry, with no state. */
  link(hash: string) {
    this.pushState(null, "", hash);
  }
  go(n: number) {
    this.k = Math.max(0, Math.min(this.entries.length - 1, this.k + n));
  }
}

test("an artefact is one step: opened, gone through, and a single step back leaves the list", () => {
  const b = new Browser();
  const t = H.createTrail(b);
  b.replaceState(null, "", "#view=artefactos");
  assert.equal(t.arrive("artefactos"), "first");
  assert.equal(t.at, 0);
  b.link("#view=archivo/T-1/a.png");
  assert.equal(t.arrive("archivo"), "new");
  assert.deepEqual([t.at, t.under], [1, "artefactos"]);
  // next, next, previous: the same entry, opened from the same list
  for (const hash of ["#b", "#c", "#b"]) {
    t.swap(hash);
    assert.equal(t.arrive("archivo"), "same");
  }
  assert.deepEqual([b.entries.length, b.hash, t.at, t.under], [2, "#b", 1, "artefactos"]);
  b.go(-1);
  assert.equal(t.arrive("artefactos"), "back");
  assert.deepEqual([b.hash, t.at], ["#view=artefactos", 0]);
  // and the browser's forward button is not a step deeper than it is
  b.go(1);
  assert.equal(t.arrive("archivo"), "forward");
  assert.equal(t.at, 1);
});

test("a page loaded again knows how many steps it has below; opened straight on an artefact, the list is below", () => {
  const b = new Browser();
  const t = H.createTrail(b);
  t.arrive("artefactos");
  b.link("#a");
  t.arrive("archivo");
  const again = H.createTrail(b);       // the reload: memory gone, the browser's entries still there
  assert.equal(again.arrive("archivo"), "first");
  assert.deepEqual([again.at, again.under], [1, "artefactos"]);

  const cold = new Browser();
  cold.replaceState(null, "", "#view=archivo/T-1/a.png");
  const c = H.createTrail(cold);
  assert.equal(c.arrive("archivo"), "first");
  assert.equal(c.at, 0);
  c.ground("#view=artefactos", "artefactos", "#view=archivo/T-1/a.png");
  assert.deepEqual([cold.hash, c.at, c.under], ["#view=archivo/T-1/a.png", 1, "artefactos"]);
  cold.go(-1);
  assert.equal(c.arrive("artefactos"), "back");
  assert.deepEqual([cold.hash, c.at], ["#view=artefactos", 0]);
});

test("a state that is not the app's counts as none", () => {
  const b = new Browser();
  for (const state of [{ at: -1 }, { at: "2" }, "x", 7]) {
    b.replaceState(state, "", "#a");
    const t = H.createTrail(b);
    assert.equal(t.arrive("archivo"), "first");
    assert.equal(t.at, 0);
  }
});

test("the viewer goes through the list as it is shown: a publication's files together, the others by date", () => {
  const row = (id: string, name: string, at: number, main?: boolean) => ({ name, file: name, title: name, type: "image", at,
    origin: main === undefined ? { kind: "ticket", id, title: id } : { kind: "maestro", id, title: id, main } });
  const list = A.walk([row("A-1", "plan.md", 9, true), row("T-1", "x.png", 8), row("A-1", "esquema.png", 7, false), row("T-2", "x.png", 6)]);
  assert.deepEqual(list.map((r: any) => r.origin.id + "/" + r.name), ["A-1/plan.md", "A-1/esquema.png", "T-1/x.png", "T-2/x.png"]);
  const mid = A.around(list, "T-1", "x.png");       // the same name in two tickets: by both
  assert.deepEqual([mid.at, mid.total, mid.prev.name, mid.next.origin.id], [2, 4, "esquema.png", "T-2"]);
  assert.equal(A.around(list, "A-1", "plan.md").prev, null);
  assert.equal(A.around(list, "T-2", "x.png").next, null);
  assert.equal(A.around(list, "T-3", "x.png"), null);
  assert.equal(A.around([], "T-3", "x.png"), null);
});

test("a swipe: far or quick, and sideways; anything else is not one", () => {
  assert.equal(V.swipeStep(-150, 10, 400, 412), 1);
  assert.equal(V.swipeStep(150, -10, 400, 412), -1);
  assert.equal(V.swipeStep(-50, 5, 80, 412), 1);          // short but quick
  assert.equal(V.swipeStep(-50, 5, 500, 412), 0);         // short and slow
  assert.equal(V.swipeStep(-150, 140, 300, 412), 0);      // aslant: the page scrolling
  assert.equal(V.swipeStep(3, 2, 20, 412), 0);
});

test("an image uses all of the screen without being cut, and the double tap covers it", () => {
  assert.deepEqual(V.fitBox(1200, 560, 412, 863), { w: 412, h: 192 });
  assert.deepEqual(V.fitBox(1200, 560, 863, 412), { w: 863, h: 403 });
  assert.deepEqual(V.fitBox(64, 64, 1792, 1028), { w: 256, h: 256 });      // a small one grows, not without end
  assert.deepEqual(V.fitBox(0, 0, 412, 863), { w: 0, h: 0 });
  assert.equal(V.doubleZoom({ w: 412, h: 192 }, 412, 863).toFixed(2), (863 / 192).toFixed(2));
  assert.equal(V.doubleZoom({ w: 400, h: 850 }, 412, 863), 2);
  assert.equal(V.doubleZoom({ w: 412, h: 20 }, 412, 863), 5);
});

test("the keys: arrows and Escape, but not over what is typed, played or scrolled sideways", () => {
  const on = (key: string, target: any = new FakeElement("body"), more = {}) => V.keyAsk({ key, target, ...more });
  assert.equal(on("ArrowRight"), "next");
  assert.equal(on("ArrowLeft"), "prev");
  assert.equal(on("Escape"), "close");
  assert.equal(on("a"), "");
  assert.equal(on("ArrowRight", undefined, { altKey: true }), "");      // the browser's own way back
  assert.equal(on("Escape", new FakeElement("input")), "");
  assert.equal(on("ArrowRight", new FakeElement("video")), "");         // it seeks
  assert.equal(on("Escape", new FakeElement("video")), "close");
  const table = Object.assign(new FakeElement("div"), { sideways: true, scrollWidth: 900, clientWidth: 400 });
  assert.equal(on("ArrowRight", table), "");
});
