/// <reference types="vitest/config" />
import { createHash } from "node:crypto";
import { readdirSync, readFileSync } from "node:fs";
import react from "@vitejs/plugin-react";
import { defineConfig, type Plugin } from "vite";

const hosting = JSON.parse(readFileSync("vercel.json", "utf8")) as { headers: { headers: { key: string; value: string }[] }[] };

/** Writes the offline worker with the list of every file of this build. */
const offline = (): Plugin => ({
  name: "offline", apply: "build", enforce: "post",
  generateBundle(_o, bundle) {
    const open = readdirSync("public"), hash = createHash("sha256"), built = Object.values(bundle).filter((f) => f.fileName !== "index.html");
    for (const f of built) hash.update(f.fileName);
    for (const f of [...open.map((n) => `public/${n}`), "index.html", "src/sw.js"]) hash.update(readFileSync(f));
    const files = ["/", ...built.map((f) => `/${f.fileName}`), ...open.map((f) => `/${f}`)];
    const head = `const VERSION = ${JSON.stringify(hash.digest("hex").slice(0, 12))}, FILES = ${JSON.stringify(files)};\n`;
    this.emitFile({ type: "asset", fileName: "sw.js", source: head + readFileSync("src/sw.js", "utf8") });
  },
});

export default defineConfig({
  plugins: [react(), offline()],
  build: { assetsInlineLimit: 0 },
  server: { port: 3220, strictPort: true },
  preview: { port: 3221, strictPort: true, headers: Object.fromEntries(hosting.headers[0].headers.map((h) => [h.key, h.value])) },   // the same rules as when it is online
  test: { environment: "node", include: ["tests/**/*.test.ts"] },
});
