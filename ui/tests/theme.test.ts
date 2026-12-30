import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { runInNewContext } from "node:vm";

import { FIELD, THEME_KEY, THEME_SCRIPT } from "@/lib/themeScript";

/** What the script in the page's head does with what the browser kept. */
function themeAfter(getItem: (key: string) => string | null): string | undefined {
  const dataset: { theme?: string } = {};
  runInNewContext(THEME_SCRIPT, { localStorage: { getItem }, document: { documentElement: { dataset } } });
  return dataset.theme;
}

test("a kept choice is there before the page is drawn", () => {
  for (const theme of ["light", "dark"]) {
    assert.equal(themeAfter((key) => (key === THEME_KEY ? theme : null)), theme);
  }
});

test("anything else leaves the computer's setting", () => {
  for (const kept of [null, "", "system", "Dark", 'dark" onload="x', "sepia"]) {
    assert.equal(themeAfter(() => kept), undefined);
  }
  assert.equal(
    themeAfter(() => {
      throw new Error("This browser keeps nothing");
    }),
    undefined
  );
});

test("the browser's bars have the colour of the field", () => {
  const css = readFileSync(new URL("../src/styles/tokens.css", import.meta.url), "utf8");
  const posts = [...css.matchAll(/--post: (#[0-9A-F]{6});/g)].map((match) => match[1]);
  assert.deepEqual(posts, [FIELD.light, FIELD.dark, FIELD.dark]);
});
