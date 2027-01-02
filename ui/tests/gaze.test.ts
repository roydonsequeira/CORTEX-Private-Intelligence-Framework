import assert from "node:assert/strict";
import { test } from "node:test";

import { towards } from "@/lib/gaze";

test("the eyes turn as far as the cursor is away, and no further than they can", () => {
  assert.equal(towards(800, 800, 400), 0);
  assert.equal(towards(800, 600, 400), -0.5);
  assert.equal(towards(800, 1000, 400), 0.5);
  assert.equal(towards(800, 0, 400), -1);
  assert.equal(towards(0, 5000, 400), 1);
});

test("a box without a size turns nothing", () => {
  assert.equal(towards(0, 0, 0), 0);
  assert.equal(towards(0, Number.NaN, 10), 0);
});
