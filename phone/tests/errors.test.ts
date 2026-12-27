// The list of errors: nothing a person typed can get into it.
import { beforeEach, expect, test, vi } from "vitest";

let errors: typeof import("../src/data/errors"), kept: Record<string, string>;
beforeEach(async () => {
  kept = {};
  vi.stubGlobal("localStorage", { getItem: (k: string) => kept[k] ?? null, setItem: (k: string, v: string) => { kept[k] = v; } });
  vi.stubGlobal("location", { hash: "#/trade/secret-id/edit" });
  vi.resetModules();
  errors = await import("../src/data/errors");
});

const SECRETS = [new Error("There is already one called “secret account”."), new SyntaxError(`Unexpected token 's', "secret note" is not valid JSON`), new RangeError("Invalid time zone specified: secret"), "secret", { name: "secret", message: "secret" }, null,
  Object.assign(new Error("x"), { name: "secret name 1" }), Object.assign(new TypeError("Cannot read properties of undefined (reading 'secret')"), { stack: "TypeError: secret\n at secret (https://secret.example/assets/index-Ab_1.js:17:60970)\n at https://secret.example/secret.js:1:2" })];

test("only what is allowed is written down", () => {
  for (const e of SECRETS) errors.note("page", e);
  const text = errors.report([]);
  expect(text + JSON.stringify(kept)).not.toContain("secret");
  expect(text).toContain("Working (trade): TypeError, Cannot read properties of undefined\n  index-Ab_1.js:17:60970\n");
});
test("the list stays short, and the same error is counted", async () => {
  const at = (n: number) => Object.assign(new TypeError("x is not a function"), { stack: `at /assets/index-a.js:1:${n}` });
  for (let n = 0; n < 80; n++) errors.note("page", at(n));
  for (let n = 0; n < 5; n++) errors.note("page", at(79));
  expect(JSON.parse(kept["journal-errors"])).toHaveLength(50);
  expect(errors.report([])).toContain(", 6 times\n");
  vi.resetModules();
  expect((await import("../src/data/errors")).report([])).toBe(errors.report([]));       // still there the next time
});
test("two tabs keep one list", async () => {
  const heard: Record<string, (e: unknown) => void> = {};
  vi.stubGlobal("addEventListener", (type: string, f: (e: unknown) => void) => { heard[type] = f; });
  errors.watchErrors();
  vi.resetModules();
  (await import("../src/data/errors")).note("button", new RangeError());
  heard.storage({ key: "journal-errors" });
  errors.note("page", new TypeError());
  expect(JSON.parse(kept["journal-errors"])).toHaveLength(2);
});
test("the browser without the name of the phone", () => {
  expect(errors.browser("Mozilla/5.0 (Linux; Android 14; SM-S918B Build/UP1A) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Mobile Safari/537.36")).toBe("Linux, Android 14, Chrome/158.0");
  expect(errors.browser("Mozilla/5.0 (iPhone; CPU iPhone OS 19_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/19.1 Mobile/15E148 Safari/604.1")).toBe("OS 19_1, Version/19.1");
});
