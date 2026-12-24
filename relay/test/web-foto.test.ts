// A new picture of the computer over what the phone already shows (T-098): it takes away neither the messages nor
// the text being written, and keeps the order of what has the same time; and what is left out first when there are
// too many events, with the same cases as the computer (tests/rango_casos.json, tests/test_rc_foto.py).

import { before, beforeEach, describe, test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

let S: any;
let apply: any;
let AC: any;

describe("la foto sobre lo que ya se ve", () => {
  before(async () => {
    // @ts-ignore: plain JS modules of the web client
    ({ S, apply } = await import("../web/state.js"));
    // @ts-ignore
    AC = await import("../web/actividad.js");
  });

  const ev = (ts: number, kind: string, data: object = {}, more: object = {}) =>
    ({ ts, agent_id: "maestro", kind, summary: "", parent: null, data, ...more });
  const live = (e: object) => apply({ t: "ev", sid: "s1", ev: e });
  const picture = (events: object[], more: object = {}) =>
    apply({ t: "snapshot", sid: "s1", maestro: { busy: true }, conversation: { id: "C-1", events }, ...more });
  const held = () => S.conversation.events as any[];

  beforeEach(() => {
    Object.assign(S, { sid: "s1", has: false, maestro: null, stream: "", streamAt: 0 });
    S.conversation = { id: "", title: "", events: [] };
    picture([ev(1, "user", { text: "hola" }), ev(2, "text", { text: "Hola." })]);
  });

  test("a picture with no events takes no message away", () => {
    picture([]);
    assert.equal(held().length, 2);
    // of another conversation it does start clean
    apply({ t: "snapshot", sid: "s1", conversation: { id: "C-2", events: [] } });
    assert.equal(held().length, 0);
  });

  test("what the Maestro is writing stays with a new picture of the same conversation", () => {
    live(ev(3, "text_delta", { text: "Voy " }));
    live(ev(4, "text_delta", { text: "a ello" }));
    picture([ev(1, "user", { text: "hola" }), ev(2, "text", { text: "Hola." })]);
    assert.equal(S.stream, "Voy a ello");
    // an older answer the phone had missed is not the one being written
    picture([ev(2.5, "text", { text: "Antes." })]);
    assert.equal(S.stream, "Voy a ello");
    // nor is a subagent's text
    picture([ev(5, "text", { text: "sub" }, { parent: "t1" })]);
    assert.equal(S.stream, "Voy a ello");
  });

  test("it goes when the picture brings it, when the Maestro is done or with another conversation", () => {
    for (const end of [
      () => picture([ev(4, "text", { text: "Voy a ello." })]),
      () => picture([ev(9, "result", { ok: true })]),
      () => picture([], { maestro: { busy: false } }),
      () => picture([], { maestro: null }),
      () => apply({ t: "snapshot", sid: "s1", maestro: { busy: true }, conversation: { id: "C-9", events: [] } }),
    ]) {
      picture([]);
      live(ev(3, "text_delta", { text: "Voy " }));
      live(ev(4, "text_delta", { text: "a ello" }));
      end();
      assert.equal(S.stream, "", String(end));
      S.conversation.id = "C-1";
    }
  });

  test("what was only seen live stays behind what the picture brings with its same time", () => {
    const start = ev(3, "tool_start", { id: "t1", name: "Bash" });
    const asked = ev(5, "user", { text: "resume", internal: "relevo" });
    live(start);
    live(ev(3, "tool_end", { id: "t1", name: "Bash", output: "ok" }));
    live(asked);
    live(ev(5, "exit", { ok: true }));
    picture([start, asked]);
    assert.deepEqual(held().slice(2).map((e) => e.kind), ["tool_start", "tool_end", "user", "exit"]);
  });

  test("the phone ranks each line as the computer does", () => {
    const cases = JSON.parse(readFileSync(new URL("../../tests/rango_casos.json", import.meta.url), "utf8"));
    for (const c of cases) {
      const events = c.events.map((e: any) => ({ agent_id: "maestro", parent: null, summary: "", ...e }));
      assert.deepEqual(AC.ranks(events), c.ranks, c.name);
    }
  });

  test("the «Listo» of an opening is left out before its request", () => {
    const request = ev(1, "user", { text: "solo es contexto", internal: "apertura" });
    assert.deepEqual(AC.capEvents([request, ev(2, "text", { text: "Listo." })], 1), [request]);
  });
});
