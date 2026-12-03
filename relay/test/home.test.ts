import assert from "node:assert/strict";
import { canonicalIp, HomeFilter, isLocal, parseIp, ProxyTrust } from "../src/home.ts";
import { addressKey, inNet, parseNet } from "../src/ip.ts";
import { describe, test } from "./harness.ts";

describe("home: addresses", () => {
  test("one spelling per address", () => {
    assert.equal(canonicalIp("192.168.1.20"), "192.168.1.20");
    assert.equal(canonicalIp(" 10.66.0.3 "), "10.66.0.3");
    assert.equal(canonicalIp("::ffff:10.66.0.3"), "10.66.0.3"); // an IPv4 that came in over an IPv6 socket
    assert.equal(canonicalIp("::FFFF:0a42:0003"), "10.66.0.3");
    assert.equal(canonicalIp("[::1]"), "0:0:0:0:0:0:0:1");
    assert.equal(canonicalIp("2001:db8::1"), canonicalIp("2001:0DB8:0:0:0:0:0:1"));
    assert.equal(canonicalIp("fe80::1%eth0"), "fe80:0:0:0:0:0:0:1");
    assert.equal(canonicalIp("64:ff9b::192.0.2.33"), "64:ff9b:0:0:0:0:c000:221");
  });

  test("what is not an address is nobody's", () => {
    const wrong = [
      "", "casa", "1.2.3", "1.2.3.4.5", "256.1.1.1", "01.2.3.4", "1.2.3.4, 10.0.0.1", "::1::2", "1:2:3:4:5:6:7",
      "1:2:3:4:5:6:7:8:9", "12345::1", "g::1", "1.2.3.4::", "-1.2.3.4", "1:2:3:4:5:6:7::8", "::1.2.3.4.5",
    ];
    for (const text of wrong) assert.equal(parseIp(text), null, text);
    assert.equal(parseIp(null), null);
    assert.equal(parseIp(undefined), null);
  });

  test("loopback and the private ranges, and only those", () => {
    const local = (text: string): boolean => isLocal(parseIp(text) as Uint8Array);
    const inside = ["127.0.0.1", "127.9.9.9", "10.0.0.1", "10.255.255.255", "172.16.0.1", "172.31.255.255", "192.168.0.1", "::1", "fc00::1", "fdab:1234::5", "::ffff:192.168.1.1"];
    const outside = ["8.8.8.8", "172.15.0.1", "172.32.0.1", "192.169.0.1", "11.0.0.1", "100.64.0.1", "169.254.1.1", "2001:db8::1", "fe80::1", "::", "::ffff:8.8.8.8"];
    for (const text of inside) assert.equal(local(text), true, text);
    for (const text of outside) assert.equal(local(text), false, text);
  });
});

describe("home: the filter", () => {
  test("lets in the home's address, loopback and private ranges; nobody else", async () => {
    const home = new HomeFilter("casa.ejemplo.net", async () => ["203.0.113.7"]);
    await home.refresh();
    assert.equal(home.allows("203.0.113.7"), true);
    assert.equal(home.allows("::ffff:203.0.113.7"), true);
    assert.equal(home.allows("10.66.0.3"), true);
    assert.equal(home.allows("127.0.0.1"), true);
    assert.equal(home.allows("203.0.113.8"), false);
    assert.equal(home.allows("8.8.8.8"), false);
    assert.equal(home.allows(""), false);
    assert.equal(home.allows(null), false);
    assert.equal(home.allows("no es una dirección"), false);
  });

  test("with no answer yet, only private and loopback", async () => {
    const home = new HomeFilter("casa.ejemplo.net", async () => {
      throw new Error("NXDOMAIN");
    });
    await home.refresh();
    assert.equal(home.allows("192.168.1.5"), true);
    assert.equal(home.allows("203.0.113.7"), false);
  });

  test("a failed or empty answer keeps the last good one; a new answer replaces it", async () => {
    let answer: () => Promise<string[]> = async () => ["203.0.113.7"];
    const lines: string[] = [];
    const home = new HomeFilter("casa.ejemplo.net", () => answer(), (line) => lines.push(line));
    await home.refresh();
    answer = async () => {
      throw new Error("SERVFAIL");
    };
    await home.refresh();
    assert.equal(home.allows("203.0.113.7"), true);
    answer = async () => [];
    await home.refresh();
    assert.equal(home.allows("203.0.113.7"), true);
    answer = async () => ["no es una dirección"];
    await home.refresh();
    assert.equal(home.allows("203.0.113.7"), true);
    answer = async () => ["198.51.100.9", "2001:db8::9"]; // the house got a new address
    await home.refresh();
    assert.equal(home.allows("203.0.113.7"), false);
    assert.equal(home.allows("198.51.100.9"), true);
    assert.equal(home.allows("2001:0db8:0:0:0:0:0:9"), true);
    assert.equal(home.allows("2001:db8:0:1::9"), false);
    assert.ok(lines.some((line) => line.includes("198.51.100.9")));
  });

  test("an IPv6 home is its /64: the phone shares the network with the router, not the address", async () => {
    const home = new HomeFilter("casa.ejemplo.net", async () => ["2001:db8:1:2::1", "203.0.113.7"]);
    await home.refresh();
    assert.equal(home.allows("2001:db8:1:2:a1b2:c3d4:e5f6:789a"), true);
    assert.equal(home.allows("2001:db8:1:2::1"), true);
    assert.equal(home.allows("2001:db8:1:3::1"), false);
    assert.equal(home.allows("2001:db8:1::2:0:0:0:1"), false);
    assert.equal(home.allows("203.0.113.7"), true); // an IPv4 is matched exactly
    assert.equal(home.allows("203.0.113.8"), false);
  });

  test("an address instead of a name needs no DNS", async () => {
    const home = new HomeFilter("203.0.113.7", async () => {
      throw new Error("must not be asked");
    });
    await home.refresh();
    assert.equal(home.allows("203.0.113.7"), true);
  });
});

describe("home: counting addresses and reading networks", () => {
  test("an IPv4 counts as itself, an IPv6 as its /64", () => {
    assert.equal(addressKey("192.0.2.1"), "192.0.2.1");
    assert.equal(addressKey("::ffff:192.0.2.1"), "192.0.2.1");
    assert.equal(addressKey("2001:db8:1:2:3:4:5:6"), "2001:db8:1:2::/64");
    assert.equal(addressKey("2001:db8:1:2::"), addressKey("2001:0DB8:1:2:ffff:ffff:ffff:ffff"));
    assert.notEqual(addressKey("2001:db8:1:2::1"), addressKey("2001:db8:1:3::1"));
    assert.equal(addressKey("no"), null);
  });

  test("networks", () => {
    const inside = (net: string, address: string): boolean => inNet(parseNet(net)!, parseIp(address)!);
    assert.equal(inside("10.10.0.0/16", "10.10.200.9"), true);
    assert.equal(inside("10.10.0.0/16", "10.11.0.1"), false);
    assert.equal(inside("10.10.0.0/20", "10.10.15.255"), true);
    assert.equal(inside("10.10.0.0/20", "10.10.16.0"), false);
    assert.equal(inside("10.10.0.2", "10.10.0.2"), true);
    assert.equal(inside("10.10.0.2", "10.10.0.3"), false);
    assert.equal(inside("0.0.0.0/0", "8.8.8.8"), true);
    assert.equal(inside("fd00:1::/32", "fd00:1:ffff::9"), true);
    assert.equal(inside("fd00:1::/32", "fd00:2::9"), false);
    assert.equal(inside("10.10.0.0/16", "fd00::1"), false); // never across families
    for (const wrong of ["10.10.0.0/33", "10.10.0.0/", "10.10.0.0/x", "proxy", "fd00::/129", "/16", ""]) assert.equal(parseNet(wrong), null, wrong);
  });
});

describe("home: who is the gateway", () => {
  test("a fixed address, however the socket spells it", async () => {
    const trust = new ProxyTrust("10.10.0.2", async () => {
      throw new Error("must not be asked");
    });
    await trust.refresh();
    assert.equal(trust.trusts("10.10.0.2"), true);
    assert.equal(trust.trusts("::ffff:10.10.0.2"), true);
    assert.equal(trust.trusts("10.10.0.3"), false);
    assert.equal(trust.trusts("no es una dirección"), false);
    assert.equal(trust.trusts(null), false);
  });

  test("a network", async () => {
    const trust = new ProxyTrust("10.10.0.0/24");
    assert.equal(trust.trusts("10.10.0.200"), true);
    assert.equal(trust.trusts("10.10.1.1"), false);
  });

  test("a name: followed, the last good answer kept, and nobody trusted until there is one", async () => {
    let answer: () => Promise<string[]> = async () => {
      throw new Error("NXDOMAIN");
    };
    const lines: string[] = [];
    const trust = new ProxyTrust("proxy", () => answer(), (line) => lines.push(line));
    await trust.refresh();
    assert.equal(trust.trusts("10.10.0.2"), false);
    assert.ok(lines.some((line) => line.includes("no se cree ningún X-Real-IP")));

    answer = async () => ["10.10.0.2"];
    await trust.refresh();
    assert.equal(trust.trusts("10.10.0.2"), true);
    assert.equal(trust.trusts("10.10.0.3"), false); // exactly that machine, not its network
    answer = async () => [];
    await trust.refresh();
    assert.equal(trust.trusts("10.10.0.2"), true);
    answer = async () => ["10.10.0.7"]; // the gateway was restarted and got another address
    await trust.refresh();
    assert.equal(trust.trusts("10.10.0.2"), false);
    assert.equal(trust.trusts("10.10.0.7"), true);
  });

  test("asking again out of turn, when a stranger speaks like a gateway", async () => {
    let asked = 0;
    let answer = ["10.10.0.2"];
    const trust = new ProxyTrust("proxy", async () => {
      asked += 1;
      return answer;
    });
    await trust.refresh();
    answer = ["10.10.0.7"];
    trust.recheck();
    trust.recheck(); // not more than once every few seconds
    await new Promise((resolve) => setTimeout(resolve, 5));
    assert.equal(asked, 2);
    assert.equal(trust.trusts("10.10.0.7"), true);
  });
});
