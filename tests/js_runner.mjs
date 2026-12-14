import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";

const [reportPath, ...files] = process.argv.slice(2);
const suites = [];
let anyFailed = false;

for (const file of files) {
  const abs = path.resolve(file);
  const cases = [];
  const stack = [];
  const hooks = [{ before: [], after: [] }];

  globalThis.describe = (title, fn) => {
    stack.push(title);
    hooks.push({ before: [], after: [] });
    try {
      fn();
    } finally {
      hooks.pop();
      stack.pop();
    }
  };
  globalThis.beforeEach = (fn) => hooks[hooks.length - 1].before.push(fn);
  globalThis.afterEach = (fn) => hooks[hooks.length - 1].after.push(fn);
  globalThis.test = globalThis.it = (title, fn) => {
    const ancestors = [...stack];
    const before = hooks.flatMap((h) => h.before);
    const after = [...hooks].reverse().flatMap((h) => h.after);
    cases.push({ ancestors, title, fn, before, after });
  };
  globalThis.expect = (actual) => ({
    toBe(expected) {
      if (!Object.is(actual, expected)) {
        throw new Error(`Expected ${JSON.stringify(expected)}, got ${JSON.stringify(actual)}`);
      }
    },
    toBeDefined() {
      if (actual === undefined) throw new Error("Expected value to be defined");
    },
  });

  try {
    await import(`${pathToFileURL(abs).href}?t=${Date.now()}_${Math.random()}`);
  } catch (err) {
    anyFailed = true;
    suites.push({
      name: abs,
      status: "failed",
      message: String(err?.stack || err),
      assertionResults: [],
    });
    continue;
  }

  const assertionResults = [];
  let suiteFailed = false;
  for (const c of cases) {
    const fullName = [...c.ancestors, c.title].join(" ");
    try {
      for (const b of c.before) await b();
      await c.fn();
      for (const a of c.after) await a();
      assertionResults.push({
        ancestorTitles: c.ancestors,
        title: c.title,
        fullName,
        status: "passed",
        failureMessages: [],
      });
    } catch (err) {
      suiteFailed = true;
      anyFailed = true;
      assertionResults.push({
        ancestorTitles: c.ancestors,
        title: c.title,
        fullName,
        status: "failed",
        failureMessages: [String(err?.stack || err)],
      });
    }
  }
  suites.push({
    name: abs,
    status: suiteFailed ? "failed" : "passed",
    message: "",
    assertionResults,
  });
}

fs.writeFileSync(reportPath, JSON.stringify({ testResults: suites }), "utf8");
process.exit(anyFailed ? 1 : 0);
