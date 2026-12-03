import assert from "node:assert/strict";
import { ConfigError, GOOD_TOKEN, loadConfig, MIN_TOKEN } from "../src/config.ts";
import { describe, test } from "./harness.ts";

const TOKEN = "un-token-largo-de-prueba";
const URL = "https://orq.ejemplo.net";
/** The least a relay needs: its token and, because the door is on unless said otherwise, its own URL. */
const BASE = { ORQ_RELAY_TOKEN: TOKEN, ORQ_RELAY_URL: URL };

describe("config", () => {
  test("the token and the URL are enough; the rest has the protocol's defaults", () => {
    const config = loadConfig(BASE);
    assert.equal(config.token, TOKEN);
    assert.equal(config.port, 8000);
    assert.equal(config.dataDir, "/data");
    assert.equal(config.url, URL);
    assert.equal(config.origin, URL);
    assert.equal(config.home, null);
    assert.equal(config.pcHome, null);
    assert.equal(config.proxy, null);
    assert.equal(config.voiceUrl, null);
    assert.equal(config.cacheBytes, 5 * 1024 ** 3);
    assert.deepEqual(config.door, { rp: "orq.ejemplo.net", origin: URL, hours: 12 });
  });

  test("a missing, short or spaced token stops the relay with words for the person", () => {
    assert.throws(() => loadConfig({}), ConfigError);
    assert.throws(() => loadConfig({ ...BASE, ORQ_RELAY_TOKEN: "corto" }), /demasiado corto/);
    assert.throws(() => loadConfig({ ...BASE, ORQ_RELAY_TOKEN: "con espacios dentro del token" }), /espacios/);
  });

  test("the URL gives the origin that Origin is checked against, and the name the door is for", () => {
    const config = loadConfig({ ORQ_RELAY_TOKEN: TOKEN, ORQ_RELAY_URL: "https://orq.ejemplo.net/", ORQ_VOICE_URL: "http://orq-voz:8080/" });
    assert.equal(config.url, "https://orq.ejemplo.net");
    assert.equal(config.origin, "https://orq.ejemplo.net");
    assert.equal(config.voiceUrl, "http://orq-voz:8080");
    const odd = loadConfig({ ORQ_RELAY_TOKEN: TOKEN, ORQ_RELAY_URL: "https://ORQ.Ejemplo.NET:8443/algo/" });
    assert.deepEqual(odd.door, { rp: "orq.ejemplo.net", origin: "https://orq.ejemplo.net:8443", hours: 12 }); // the name has no port; the origin does
  });

  test("the door is on unless it is turned off in so many words, and it needs the relay's URL", () => {
    assert.throws(() => loadConfig({ ORQ_RELAY_TOKEN: TOKEN }), /ORQ_RELAY_URL/); // on by default, and nothing to be the door of
    assert.throws(() => loadConfig({ ORQ_RELAY_TOKEN: TOKEN, ORQ_RELAY_DOOR: "on" }), /ORQ_RELAY_URL/);
    for (const on of ["on", "ON", " on ", ""]) assert.ok(loadConfig({ ...BASE, ORQ_RELAY_DOOR: on }).door, on);
    for (const off of ["off", "OFF", " Off "]) assert.equal(loadConfig({ ...BASE, ORQ_RELAY_DOOR: off }).door, null, off);
    // a typo must not leave the door open
    for (const typo of ["of", "0", "false", "no", "apagada", "on off"]) assert.throws(() => loadConfig({ ...BASE, ORQ_RELAY_DOOR: typo }), /ORQ_RELAY_DOOR/, typo);
    // with the door off the URL is optional, as it was
    const open = loadConfig({ ORQ_RELAY_TOKEN: TOKEN, ORQ_RELAY_DOOR: "off" });
    assert.equal(open.door, null);
    assert.equal(open.origin, null);
  });

  test("how long a pass lasts: twelve hours unless told, never zero and never for ever", () => {
    assert.equal(loadConfig({ ...BASE, ORQ_RELAY_DOOR_HOURS: "1" }).door?.hours, 1);
    assert.equal(loadConfig({ ...BASE, ORQ_RELAY_DOOR_HOURS: "0.5" }).door?.hours, 0.5);
    assert.equal(loadConfig({ ...BASE, ORQ_RELAY_DOOR_HOURS: "720" }).door?.hours, 720);
    for (const wrong of ["0", "-1", "doce", "721", "Infinity", "NaN", "1e9"]) {
      assert.throws(() => loadConfig({ ...BASE, ORQ_RELAY_DOOR_HOURS: wrong }), /ORQ_RELAY_DOOR_HOURS/, wrong);
    }
    assert.throws(() => loadConfig({ ...BASE, ORQ_RELAY_DOOR: "off", ORQ_RELAY_DOOR_HOURS: "0" }), /ORQ_RELAY_DOOR_HOURS/); // wrong is wrong, door or not
  });

  test("values that make no sense are refused", () => {
    assert.throws(() => loadConfig({ ...BASE, ORQ_RELAY_URL: "orq.ejemplo.net" }), ConfigError);
    assert.throws(() => loadConfig({ ...BASE, ORQ_RELAY_URL: "ftp://orq.ejemplo.net" }), ConfigError);
    assert.throws(() => loadConfig({ ...BASE, ORQ_RELAY_URL: "https://yo:clave@orq.ejemplo.net" }), ConfigError);
    assert.throws(() => loadConfig({ ...BASE, ORQ_RELAY_PORT: "ochenta" }), ConfigError);
    assert.throws(() => loadConfig({ ...BASE, ORQ_RELAY_CACHE_GB: "0" }), ConfigError);
    assert.throws(() => loadConfig({ ...BASE, ORQ_RELAY_HOME: "casa; rm -rf" }), ConfigError);
  });

  test("the computer's routes may be kept at home on their own, named the same way as the home", () => {
    for (const name of ["casa.ejemplo.net", "203.0.113.7", "2001:db8::1"]) {
      const config = loadConfig({ ...BASE, ORQ_RELAY_PC_HOME: name });
      assert.equal(config.pcHome, name);
      assert.equal(config.home, null); // one does not turn the other on
    }
    assert.equal(loadConfig({ ...BASE, ORQ_RELAY_HOME: "casa.ejemplo.net" }).pcHome, null);
    assert.equal(loadConfig({ ...BASE, ORQ_RELAY_PC_HOME: "  " }).pcHome, null);
    assert.throws(() => loadConfig({ ...BASE, ORQ_RELAY_PC_HOME: "casa; rm -rf" }), /ORQ_RELAY_PC_HOME/);
    assert.throws(() => loadConfig({ ...BASE, ORQ_RELAY_PC_HOME: "10.0.0.0/8" }), /ORQ_RELAY_PC_HOME/);
  });

  test("a token shorter than 32 characters still starts the relay (the server says so in its log); under 16 it does not", () => {
    assert.ok(GOOD_TOKEN > MIN_TOKEN);
    assert.equal(loadConfig({ ...BASE, ORQ_RELAY_TOKEN: "x".repeat(MIN_TOKEN) }).token.length, MIN_TOKEN);
    assert.throws(() => loadConfig({ ...BASE, ORQ_RELAY_TOKEN: "x".repeat(MIN_TOKEN - 1) }), /demasiado corto/);
  });

  test("the gateway is a name, an address or a network", () => {
    for (const proxy of ["proxy", "10.10.0.2", "10.10.0.0/16", "fd00::2", "fd00::/64"]) {
      assert.equal(loadConfig({ ...BASE, ORQ_RELAY_PROXY: proxy }).proxy, proxy);
    }
    assert.throws(() => loadConfig({ ...BASE, ORQ_RELAY_PROXY: "mi proxy" }), ConfigError);
  });

  test("the cache cap may be a fraction of a gigabyte", () => {
    assert.equal(loadConfig({ ...BASE, ORQ_RELAY_CACHE_GB: "0.5" }).cacheBytes, 512 * 1024 * 1024);
  });
});
