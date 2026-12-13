import { defineConfig } from "vitest/config";

// Output goes straight into the Python package. It is gitignored and shipped in the wheel
// and sdist through hatch `artifacts` (see docs/architecture/webui.md).
export default defineConfig({
  base: "/ui/",
  oxc: { jsx: { runtime: "automatic", importSource: "preact" } },
  build: {
    outDir: "../src/einheri/webui/static",
    emptyOutDir: true,
    sourcemap: false,
    // No inline polyfill script: the CSP has no 'unsafe-inline'.
    modulePreload: { polyfill: false },
    assetsInlineLimit: 0,
    license: { fileName: "THIRD_PARTY_LICENSES.md" },
  },
  test: {
    environment: "jsdom",
    include: ["src/**/*.test.ts"],
  },
});
