import assert from "node:assert/strict";
import { Budget, countedAs, DoorLocks, MAX_FAILS, retryAfter, Strikes } from "../src/limits.ts";
import { describe, test } from "./harness.ts";

const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const T0 = 1_764_300_000_000;

/** Ten failures, one after another. */
const burst = (strikes: Strikes, key: string, now: number): void => {
  for (let i = 0; i < 10; i++) strikes.fail(key, now + i);
};

describe("limits: failed attempts", () => {
  test("ten in a minute block; nine do not, nor ten spread over more than a minute", () => {
    const strikes = new Strikes();
    for (let i = 0; i < 9; i++) strikes.fail("a", T0 + i * 1000);
    assert.equal(strikes.blocked("a", T0 + 9000), 0);
    strikes.fail("a", T0 + 9000);
    assert.equal(strikes.blocked("a", T0 + 9000), MINUTE);
    assert.equal(strikes.blocked("b", T0 + 9000), 0);

    const slow = new Strikes();
    for (let i = 0; i < 30; i++) slow.fail("a", T0 + i * 7000); // one every seven seconds: never ten in sixty
    assert.equal(slow.blocked("a", T0 + 30 * 7000), 0);
  });

  test("the block grows: a minute, a quarter of an hour, an hour, and stays there while they insist", () => {
    const strikes = new Strikes();
    let now = T0;
    const lengths: number[] = [];
    for (let round = 0; round < 5; round++) {
      burst(strikes, "a", now);
      now += 10;
      const left = strikes.blocked("a", now);
      lengths.push(Math.round(left / MINUTE));
      // failing while blocked changes nothing: neither longer nor renewed
      burst(strikes, "a", now);
      assert.equal(strikes.blocked("a", now), left);
      now += left; // the moment it ends
      assert.equal(strikes.blocked("a", now), 0);
    }
    assert.deepEqual(lengths, [1, 15, 60, 60, 60]);
  });

  test("an hour of quiet after a block and it is forgotten; less, and it is not", () => {
    const strikes = new Strikes();
    burst(strikes, "a", T0);
    const end = T0 + 9 + MINUTE;
    burst(strikes, "a", end + HOUR - 1000); // just inside the hour
    assert.equal(Math.round(strikes.blocked("a", end + HOUR) / MINUTE), 15);

    const calm = new Strikes();
    burst(calm, "a", T0);
    burst(calm, "a", end + HOUR); // the hour has passed
    assert.equal(Math.round(calm.blocked("a", end + HOUR + 10) / MINUTE), 1);
  });

  test("what no longer says anything is swept", () => {
    const strikes = new Strikes();
    strikes.fail("once", T0);
    burst(strikes, "blocked", T0);
    assert.equal(strikes.size, 2);
    strikes.sweep(T0 + MINUTE + 100);
    assert.equal(strikes.size, 1); // the one that was blocked is remembered for an hour more
    strikes.sweep(T0 + MINUTE + HOUR - 1000);
    assert.equal(strikes.size, 1);
    strikes.sweep(T0 + MINUTE + HOUR + 1000);
    assert.equal(strikes.size, 0);
  });

  test("the table never grows past its cap, and never forgets a blocked address to make room", () => {
    const strikes = new Strikes(1000);
    burst(strikes, "blocked", T0);
    for (let i = 0; i < 25_000; i++) {
      strikes.fail(`flood-${i}`, T0 + 100);
      assert.ok(strikes.size <= 1000, `size ${strikes.size} after ${i}`);
    }
    assert.ok(strikes.blocked("blocked", T0 + 200) > 0);

    // a table full of blocked addresses: the newcomer is the one not remembered, and none of them is let go
    const full = new Strikes(50);
    for (let i = 0; i < 50; i++) burst(full, `blocked-${i}`, T0);
    assert.equal(full.size, 50);
    for (let i = 0; i < 500; i++) full.fail(`new-${i}`, T0 + 100);
    assert.equal(full.size, 50);
    for (let i = 0; i < 50; i++) assert.ok(full.blocked(`blocked-${i}`, T0 + 200) > 0, String(i));

    // addresses that were blocked once and no longer are give way to who is failing now
    const stale = new Strikes(50);
    for (let i = 0; i < 50; i++) burst(stale, `old-${i}`, T0);
    for (let i = 0; i < 40; i++) {
      burst(stale, `new-${i}`, T0 + 5 * MINUTE);
      assert.ok(stale.size <= 50);
      assert.ok(stale.blocked(`new-${i}`, T0 + 5 * MINUTE + 100) > 0, String(i));
    }
  });
});

describe("limits: requests per address", () => {
  test("so many in a minute, then a wait until the minute is over", () => {
    const budget = new Budget(240);
    for (let i = 0; i < 240; i++) assert.equal(budget.take("a", T0 + i * 100), 0, String(i));
    assert.equal(budget.take("a", T0 + 24_000), 36_000);
    assert.equal(budget.take("a", T0 + 59_999), 1);
    assert.equal(budget.take("b", T0 + 24_000), 0); // another address has its own
    assert.equal(budget.take("a", T0 + 60_000), 0); // a new minute
    for (let i = 1; i < 240; i++) assert.equal(budget.take("a", T0 + 60_001), 0);
    assert.ok(budget.take("a", T0 + 60_002) > 0);
  });

  test("the table never grows past its cap, and keeps who has spent its budget", () => {
    const budget = new Budget(3, MINUTE, 500);
    for (let i = 0; i < 4; i++) budget.take("greedy", T0);
    assert.ok(budget.take("greedy", T0 + 1) > 0);
    for (let i = 0; i < 20_000; i++) {
      assert.equal(budget.take(`flood-${i}`, T0 + 10), 0);
      assert.ok(budget.size <= 500, `size ${budget.size} after ${i}`);
    }
    assert.ok(budget.take("greedy", T0 + 20) > 0); // still refused
    budget.sweep(T0 + MINUTE + 10);
    assert.equal(budget.size, 0);

    // full of addresses that have all spent theirs: a newcomer is served and not remembered
    const full = new Budget(1, MINUTE, 20);
    for (let i = 0; i < 20; i++) {
      full.take(`spent-${i}`, T0);
      full.take(`spent-${i}`, T0);
    }
    for (let i = 0; i < 100; i++) assert.equal(full.take(`new-${i}`, T0 + 5), 0);
    assert.equal(full.size, 20);
    for (let i = 0; i < 20; i++) assert.ok(full.take(`spent-${i}`, T0 + 6) > 0);
  });
});

describe("limits: a table that is full of what must be kept", () => {
  test("is not walked again for every newcomer, and takes newcomers again once there is room", () => {
    const budget = new Budget(1, 60_000, 50);
    for (let i = 0; i < 50; i++) {
      budget.take(`10.0.0.${i}`, T0);
      budget.take(`10.0.0.${i}`, T0); // spent: kept, so that it stays refused
    }
    // a scan from everywhere: nobody is remembered, nothing grows, and who had spent it all stays refused
    for (let i = 0; i < 5_000; i++) assert.equal(budget.take(`172.16.${Math.floor(i / 250)}.${i % 250}`, T0 + Math.floor(i / 5)), 0);
    assert.equal(budget.size, 50);
    assert.ok(budget.take("10.0.0.7", T0 + 500) > 0);
    // the minute ends: there is room, and the next newcomer is counted like anybody
    assert.equal(budget.take("192.0.2.1", T0 + 60_000), 0);
    assert.ok(budget.take("192.0.2.1", T0 + 60_001) > 0);
    assert.ok(budget.size <= 50);

    const strikes = new Strikes(50);
    for (let i = 0; i < 50; i++) for (let n = 0; n < MAX_FAILS; n++) strikes.fail(`10.0.0.${i}`, T0);
    for (let i = 0; i < 5_000; i++) strikes.fail(`172.16.${Math.floor(i / 250)}.${i % 250}`, T0 + 1 + Math.floor(i / 5));
    assert.equal(strikes.size, 50);
    assert.ok(strikes.blocked("10.0.0.7", T0 + 500) > 0);
    // the blocks end (they are remembered for an hour more, but may now make room)
    for (let n = 0; n < MAX_FAILS; n++) strikes.fail("192.0.2.1", T0 + 61_000);
    assert.ok(strikes.blocked("192.0.2.1", T0 + 61_001) > 0);
    assert.ok(strikes.size <= 50);
  });
});

describe("limits: a device's door", () => {
  test("five failed proofs lock it for a quarter of an hour; five more the same day, an hour", () => {
    const locks = new DoorLocks();
    for (let i = 0; i < 4; i++) locks.fail("d", T0);
    assert.equal(locks.locked("d", T0), 0);
    locks.fail("d", T0);
    assert.equal(locks.locked("d", T0), 15 * MINUTE);
    assert.equal(locks.locked("otro", T0), 0);
    assert.equal(locks.locked("d", T0 + 15 * MINUTE), 0);
    for (let i = 0; i < 5; i++) locks.fail("d", T0 + 16 * MINUTE);
    assert.equal(locks.locked("d", T0 + 16 * MINUTE), HOUR);
    for (let i = 0; i < 5; i++) locks.fail("d", T0 + 20 * HOUR);
    assert.equal(locks.locked("d", T0 + 20 * HOUR), HOUR);
    for (let i = 0; i < 5; i++) locks.fail("d", T0 + 45 * HOUR); // more than a day after the last lock
    assert.equal(locks.locked("d", T0 + 45 * HOUR), 15 * MINUTE);
  });

  test("a good proof starts the count again, without forgetting that it was locked today", () => {
    const locks = new DoorLocks();
    for (let round = 0; round < 10; round++) {
      for (let i = 0; i < 4; i++) locks.fail("d", T0);
      locks.pass("d");
    }
    assert.equal(locks.locked("d", T0), 0);
    assert.equal(locks.size, 0);
    for (let i = 0; i < 5; i++) locks.fail("d", T0);
    locks.pass("d"); // after its quarter of an hour, say
    for (let i = 0; i < 4; i++) locks.fail("d", T0 + HOUR);
    assert.equal(locks.locked("d", T0 + HOUR), 0);
    locks.fail("d", T0 + HOUR);
    assert.equal(locks.locked("d", T0 + HOUR), HOUR);
  });

  test("a device that is removed, or quiet for a day, is forgotten", () => {
    const locks = new DoorLocks();
    for (let i = 0; i < 5; i++) locks.fail("a", T0);
    for (let i = 0; i < 5; i++) locks.fail("b", T0);
    locks.forget("a");
    assert.equal(locks.locked("a", T0), 0);
    locks.sweep(T0 + 23 * HOUR);
    assert.equal(locks.size, 1);
    locks.sweep(T0 + 25 * HOUR);
    assert.equal(locks.size, 0);
  });
});

describe("limits: whom an address counts as", () => {
  test("an IPv4 as itself, an IPv6 as its /64, anything else as it came", () => {
    assert.equal(countedAs("203.0.113.7"), "203.0.113.7");
    assert.equal(countedAs("::ffff:203.0.113.7"), "203.0.113.7");
    assert.equal(countedAs("2001:db8:1:2::1"), countedAs("2001:db8:1:2:ffff:ffff:ffff:ffff"));
    assert.notEqual(countedAs("2001:db8:1:2::1"), countedAs("2001:db8:1:3::1"));
    assert.equal(countedAs("desconocida"), "desconocida");
  });

  test("Retry-After is whole seconds, never zero", () => {
    assert.equal(retryAfter(1), 1);
    assert.equal(retryAfter(1000), 1);
    assert.equal(retryAfter(1001), 2);
    assert.equal(retryAfter(59_990), 60);
    assert.equal(retryAfter(0), 1);
  });
});
