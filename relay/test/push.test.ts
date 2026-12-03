import assert from "node:assert/strict";
import { generateVapidKeys, Pusher, sendPush, validEndpoint, Vapid } from "../src/push.ts";
import { describe, test } from "./harness.ts";

const ENDPOINT = "https://fcm.googleapis.com/fcm/send/abc123";
const NOW = 1_764_300_000_000;

const unbase64url = (text: string): Uint8Array => Uint8Array.from(atob(text.replace(/-/g, "+").replace(/_/g, "/")), (c) => c.charCodeAt(0));
const json = (text: string): Record<string, unknown> => JSON.parse(new TextDecoder().decode(unbase64url(text)));

describe("push: VAPID", () => {
  test("the public key is an uncompressed P-256 point", async () => {
    const keys = await generateVapidKeys();
    const point = unbase64url(keys.publicKey);
    assert.equal(point.length, 65);
    assert.equal(point[0], 4);
    assert.match(keys.publicKey, /^[A-Za-z0-9_-]+$/);
    assert.equal(keys.privateJwk.crv, "P-256");
  });

  test("the header carries an ES256 token signed with the pair, for that push service only", async () => {
    const keys = await generateVapidKeys();
    const vapid = await Vapid.load(keys, "https://orq.ejemplo.net");
    const header = await vapid.authorization(ENDPOINT, NOW);
    const match = /^vapid t=([A-Za-z0-9_-]+)\.([A-Za-z0-9_-]+)\.([A-Za-z0-9_-]+), k=([A-Za-z0-9_-]+)$/.exec(header);
    assert.ok(match, header);
    const [, head, body, signature, key] = match;
    assert.equal(key, keys.publicKey);
    assert.deepEqual(json(head), { typ: "JWT", alg: "ES256" });
    assert.deepEqual(json(body), { aud: "https://fcm.googleapis.com", exp: NOW / 1000 + 12 * 3600, sub: "https://orq.ejemplo.net" });
    assert.equal(unbase64url(signature).length, 64); // r||s, not DER

    const publicKey = await crypto.subtle.importKey("raw", unbase64url(keys.publicKey), { name: "ECDSA", namedCurve: "P-256" }, false, ["verify"]);
    const signed = new TextEncoder().encode(`${head}.${body}`);
    assert.equal(await crypto.subtle.verify({ name: "ECDSA", hash: "SHA-256" }, publicKey, unbase64url(signature), signed), true);
  });

  test("the pair survives being stored as JSON, as the relay keeps it", async () => {
    const keys = JSON.parse(JSON.stringify(await generateVapidKeys()));
    const vapid = await Vapid.load(keys, "https://orq.ejemplo.net");
    assert.match(await vapid.authorization(ENDPOINT, NOW), /^vapid t=/);
  });

  test("a token is reused while it has time left, and made again near its end", async () => {
    const vapid = await Vapid.load(await generateVapidKeys(), "https://orq.ejemplo.net");
    const first = await vapid.authorization(ENDPOINT, NOW);
    assert.equal(await vapid.authorization("https://fcm.googleapis.com/fcm/send/otro", NOW + 3600_000), first);
    assert.notEqual(await vapid.authorization(ENDPOINT, NOW + 11.5 * 3600_000), first);
    assert.notEqual(await vapid.authorization("https://updates.push.services.mozilla.com/wpush/v2/x", NOW), first);
  });

  test("without a public URL there is no sub: never an invented one", async () => {
    const vapid = await Vapid.load(await generateVapidKeys(), null);
    const header = await vapid.authorization(ENDPOINT, NOW);
    assert.equal("sub" in json(header.split(", k=")[0].split(".")[1]), false);
  });
});

describe("push: sending", () => {
  test("an empty POST with the agreed headers", async () => {
    const vapid = await Vapid.load(await generateVapidKeys(), "https://orq.ejemplo.net");
    const calls: { url: string; init: RequestInit }[] = [];
    const fake = (async (url: string, init: RequestInit) => {
      calls.push({ url, init });
      return new Response(null, { status: 201 });
    }) as unknown as typeof fetch;
    assert.equal(await sendPush(vapid, ENDPOINT, fake, NOW), "sent");
    assert.equal(calls.length, 1);
    assert.equal(calls[0].url, ENDPOINT);
    assert.equal(calls[0].init.method, "POST");
    assert.equal(calls[0].init.body, undefined); // no payload: nothing for the push service to read
    assert.equal(calls[0].init.redirect, "manual");
    const headers = calls[0].init.headers as Record<string, string>;
    assert.equal(headers.TTL, "3600");
    assert.equal(headers.Urgency, "high");
    assert.match(headers.Authorization, /^vapid t=.+, k=.+$/);
  });

  test("404 and 410 mean the subscription is gone; anything else is a failure, never an exception", async () => {
    const vapid = await Vapid.load(await generateVapidKeys(), "https://orq.ejemplo.net");
    const answering = (status: number) => (async () => new Response(null, { status })) as unknown as typeof fetch;
    const broken = (async () => {
      throw new Error("sin red");
    }) as unknown as typeof fetch;
    assert.equal(await sendPush(vapid, ENDPOINT, answering(404), NOW), "gone");
    assert.equal(await sendPush(vapid, ENDPOINT, answering(410), NOW), "gone");
    assert.equal(await sendPush(vapid, ENDPOINT, answering(429), NOW), "failed");
    assert.equal(await sendPush(vapid, ENDPOINT, answering(302), NOW), "failed");
    assert.equal(await sendPush(vapid, ENDPOINT, broken, NOW), "failed");
    assert.equal(await sendPush(vapid, "no es una url", answering(201), NOW), "failed");
  });

  test("the pusher forgets what is gone and logs the host, not the endpoint", async () => {
    const vapid = await Vapid.load(await generateVapidKeys(), "https://orq.ejemplo.net");
    const gone: string[] = [];
    const lines: string[] = [];
    const fake = (async (url: string) => new Response(null, { status: url.endsWith("/viejo") ? 410 : 201 })) as unknown as typeof fetch;
    const pusher = new Pusher(vapid, fake, () => NOW, (endpoint) => gone.push(endpoint), (line) => lines.push(line));
    await pusher.send(["https://fcm.googleapis.com/fcm/send/vivo", "https://fcm.googleapis.com/fcm/send/viejo"]);
    assert.deepEqual(gone, ["https://fcm.googleapis.com/fcm/send/viejo"]);
    assert.equal(lines.length, 1);
    assert.ok(lines.every((line) => !line.includes("/fcm/send/")));
    assert.equal(pusher.publicKey, vapid.publicKey);
  });
});

describe("push: which endpoints are taken", () => {
  test("the push services of the browsers, over https on the default port", () => {
    const right = [
      "https://fcm.googleapis.com/fcm/send/abc", "https://FCM.googleapis.com/wp/abc", "https://updates.push.services.mozilla.com/wpush/v2/abc",
      "https://web.push.apple.com/abc", "https://api.sandbox.push.apple.com/abc", "https://wns2-par02p.notify.windows.com/w/?token=abc",
    ];
    for (const value of right) assert.equal(validEndpoint(value), true, value);
  });

  test("nowhere else: not a look-alike, not the relay's own network", () => {
    const wrong = [
      "http://fcm.googleapis.com/x", "https://fcm.googleapis.com:8443/x", "https://yo:clave@fcm.googleapis.com/x",
      "https://push.ejemplo.net/x", "https://xfcm.googleapis.com/x", "https://fcm.googleapis.com.atacante.net/x", "https://googleapis.com/x",
      "https://push.apple.com/x", "https://falsopush.apple.com/x", "https://x.push.apple.com.atacante.net/x", "https://notify.windows.com/x",
      "https://updates.push.services.mozilla.com.atacante.net/x", "https://fcm.googleapis.com@atacante.net/x",
      "https://127.0.0.1/x", "https://10.0.0.5/x", "https://[::1]/x", "https://localhost/x", "https://orq-voz/x", "https://orq-voz.internal/x",
      "https://nas.local/x", "https://0x7f.1/x", "file:///etc/passwd", "", "x".repeat(3000), null, 7, {},
    ];
    for (const value of wrong) assert.equal(validEndpoint(value), false, String(value));
  });
});
