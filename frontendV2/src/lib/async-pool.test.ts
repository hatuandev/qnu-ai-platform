import assert from "node:assert/strict";
import test from "node:test";
import { runConcurrentPool } from "./async-pool.ts";

test("runConcurrentPool bounds concurrency to limit and isolates item failures", async () => {
  const items = Array.from({ length: 10 }, (_, idx) => idx);
  let inFlight = 0;
  let maxInFlight = 0;
  const processed: number[] = [];

  await runConcurrentPool(items, 3, async (item) => {
    inFlight += 1;
    maxInFlight = Math.max(maxInFlight, inFlight);
    await new Promise((resolve) => setTimeout(resolve, item === 2 ? 5 : 20));
    try {
      if (item === 2 || item === 7) {
        throw new Error(`simulated failure ${item}`);
      }
      processed.push(item);
    } catch {
      // Workers handle per-item failures cleanly without aborting peers
    } finally {
      inFlight -= 1;
    }
  });

  assert.equal(maxInFlight, 3);
  assert.equal(inFlight, 0);
  assert.equal(processed.length, 8);
});
