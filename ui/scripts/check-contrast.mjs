// Checks the contrast of every colour pair in the design note against the
// tokens the UI actually uses, in both themes.
//
// It reads the colours from src/styles/tokens.css and the pairs from the
// contrast table in docs/design/ui.md (Pair, Use, Needs, Light, Dark). It fails
// when a pair is below what it needs (4.5:1 for text, 3:1 for the borders and
// focus rings that identify a control), when a ratio in the table no longer
// matches the tokens, or when the two copies of the dark theme in tokens.css
// differ. Ratios use the WCAG 2.2 formula.
import { readFile } from "node:fs/promises";

const tokensPath = new URL("../src/styles/tokens.css", import.meta.url);
const notePath = new URL("../../docs/design/ui.md", import.meta.url);

function block(css, opener) {
  const start = css.indexOf(opener);
  if (start < 0) {
    throw new Error(`tokens.css has no block starting with ${opener}`);
  }
  const open = css.indexOf("{", start);
  const close = css.indexOf("}", open);
  return css.slice(open + 1, close);
}

function declarations(body) {
  const found = new Map();
  for (const match of body.matchAll(/--([a-z0-9-]+):\s*([^;]+);/g)) {
    found.set(match[1], match[2].replace(/\s+/g, " ").trim());
  }
  return found;
}

function colours(body) {
  const found = new Map();
  for (const [name, value] of declarations(body)) {
    if (/^#[0-9a-f]{6}$/i.test(value)) {
      found.set(name, value.toUpperCase());
    }
  }
  return found;
}

function luminance(hex) {
  const channel = (offset) => {
    const value = parseInt(hex.slice(offset, offset + 2), 16) / 255;
    return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * channel(1) + 0.7152 * channel(3) + 0.0722 * channel(5);
}

function ratio(a, b) {
  const [high, low] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (high + 0.05) / (low + 0.05);
}

const css = (await readFile(tokensPath, "utf8")).replaceAll("\r\n", "\n");
const note = await readFile(notePath, "utf8");
const problems = [];

// The stamps' inks are the same in both themes.
const shared = colours(block(css, "/* Tokens that are the same in both themes. */\n:root {"));
const light = new Map([...shared, ...colours(block(css, ":root {"))]);
const darkByMedia = block(css, ':root:not([data-theme="light"]) {');
const darkByAttribute = block(css, ':root[data-theme="dark"] {');
const dark = new Map([...shared, ...colours(darkByAttribute)]);

// The dark theme is written twice: for the system setting and for data-theme.
const viaMedia = declarations(darkByMedia);
const viaAttribute = declarations(darkByAttribute);
for (const name of new Set([...viaMedia.keys(), ...viaAttribute.keys()])) {
  if (viaMedia.get(name) !== viaAttribute.get(name)) {
    problems.push(
      `--${name} differs between the two dark blocks: ${viaMedia.get(name)} and ${viaAttribute.get(name)}`
    );
  }
}

const rows = [...note.matchAll(/^\| `([a-z0-9-]+)` on `([a-z0-9-]+)` \| ([^|]+) \| ([\d.]+) \| ([\d.]+) \| ([\d.]+) \|$/gm)];
if (rows.length === 0) {
  problems.push("docs/design/ui.md has no contrast table in the form | `fg` on `bg` | Use | Needs | Light | Dark |");
}

const report = ["| Pair | Use | Needs | Light | Dark |", "|---|---|---|---|---|"];
let checked = 0;
for (const [, fg, bg, use, needs, ...documented] of rows) {
  const cells = [];
  for (const [index, [theme, values]] of [
    ["light", light],
    ["dark", dark]
  ].entries()) {
    if (!values.has(fg) || !values.has(bg)) {
      problems.push(`\`${fg}\` on \`${bg}\`: no ${theme} token for ${values.has(fg) ? bg : fg}`);
      cells.push("missing");
      continue;
    }
    const actual = ratio(values.get(fg), values.get(bg));
    checked += 1;
    if (actual < Number(needs)) {
      problems.push(`\`${fg}\` on \`${bg}\` (${use.trim()}), ${theme}: ${actual.toFixed(2)}:1, needs ${needs}:1`);
    }
    if (actual.toFixed(2) !== documented[index]) {
      problems.push(
        `\`${fg}\` on \`${bg}\`, ${theme}: the design note says ${documented[index]}, the tokens give ${actual.toFixed(2)}`
      );
    }
    cells.push(actual.toFixed(2));
  }
  report.push(`| \`${fg}\` on \`${bg}\` | ${use.trim()} | ${needs} | ${cells[0]} | ${cells[1]} |`);
}

console.log(report.join("\n"));
if (problems.length > 0) {
  console.error(`\n${problems.length} problem(s):\n- ${problems.join("\n- ")}`);
  process.exit(1);
}
console.log(`\n${checked} of ${checked} ratios pass, and docs/design/ui.md matches the tokens.`);
