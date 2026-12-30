// Lets Node run the interface's own TypeScript modules in a test: it finds "@/..." and
// names without an extension, as the bundler does. Node strips the types itself.
import { registerHooks } from "node:module";
import { existsSync } from "node:fs";
import { fileURLToPath } from "node:url";

const src = new URL("../src/", import.meta.url);
const tests = new URL("./", import.meta.url).href;

registerHooks({
  resolve(specifier, context, next) {
    const inside = specifier.startsWith("@/") || specifier.startsWith(".");
    if (inside && !/\.\w+$/.test(specifier)) {
      const url = specifier.startsWith("@/") ? new URL(specifier.slice(2), src) : new URL(specifier, context.parentURL);
      const file = `${url.href}.ts`;
      if (existsSync(fileURLToPath(file))) {
        return { ...next(file, context), format: "module-typescript" };
      }
    }
    const found = next(specifier, context);
    return found.url.startsWith(tests) && found.url.endsWith(".ts") ? { ...found, format: "module-typescript" } : found;
  }
});
