// The browser patcher's logic, run in Node on the same cases as the Python patcher.
//
//   node tests/test_browser.cjs
//   BLUEBOX_BIN=/path/to/official/BLUEBOX.BIN node tests/test_browser.cjs
//
// It takes the <script id="logic"> and the manifest out of patcher.html itself, so what runs here is
// what runs in the page. With BLUEBOX_BIN it also checks that the page's output is byte for byte the
// command-line patcher's.
"use strict";
const fs = require("fs");
const path = require("path");
const vm = require("vm");
const assert = require("assert");
const { execFileSync } = require("child_process");
const crypto = require("crypto");

const root = path.join(__dirname, "..");
const html = fs.readFileSync(path.join(root, "patcher.html"), "utf8");
const block = (id) => {
  const m = html.match(new RegExp('<script id="' + id + '"[^>]*>\\n([\\s\\S]*?)\\n</script>'));
  assert(m, "patcher.html has no " + id + " block");
  return m[1];
};
const M = JSON.parse(block("manifest"));
const sandbox = { module: { exports: null }, crypto: globalThis.crypto, Uint8Array, Error, parseInt };
vm.runInNewContext(block("logic"), sandbox);
const BB = sandbox.module.exports;

const sha = (b) => crypto.createHash("sha256").update(b).digest("hex");
const tests = [];
const test = (name, fn) => tests.push([name, fn]);

function synthetic() {
  let seed = 1;
  const data = new Uint8Array(M.size).map(() => (seed = (seed * 1103515245 + 12345) >>> 0) >>> 24);
  const base = parseInt(M.base, 16);
  for (const p of M.patches) data.set(Buffer.from(p.old, "hex"), parseInt(p.address, 16) - base);
  return { data, m: Object.assign({}, M, { stock_sha256: sha(data) }) };
}

test("the manifest in the page is patches.json", () => {
  assert.deepStrictEqual(M, JSON.parse(fs.readFileSync(path.join(root, "patches.json"), "utf8")));
});

test("patch then restore gives the original", async () => {
  const { data, m } = synthetic();
  assert.strictEqual(await BB.identify(data, m), "stock");
  const out = await BB.convert(data, m, false);
  assert.strictEqual(await BB.identify(out, m), "patched");
  const back = await BB.convert(out, m, true);
  assert.strictEqual(sha(back), sha(data));
});

test("refuses what it shouldn't touch", async () => {
  const { data, m } = synthetic();
  const out = await BB.convert(data, m, false);
  await assert.rejects(BB.convert(data, m, true));
  await assert.rejects(BB.convert(out, m, false));
  const other = data.slice(); other[12345] ^= 0xff;
  assert.strictEqual(await BB.identify(other, m), null);
  await assert.rejects(BB.convert(other, m, false));
  assert.strictEqual(await BB.identify(data.slice(0, -1), m), null);
});

const fw = process.env.BLUEBOX_BIN;
if (fw) {
  test("the official file: the same output as the command-line patcher", async () => {
    const data = new Uint8Array(fs.readFileSync(fw));
    assert.strictEqual(await BB.identify(data, M), "stock");
    const out = await BB.convert(data, M, false);
    const py = execFileSync("python3", ["-c",
      "import sys; sys.path.insert(0, sys.argv[1]); import patch_bluebox as pb; " +
      "d = open(sys.argv[2], 'rb').read(); print(pb.sha256(pb.convert(d, pb.load_manifest(), False)))",
      root, fw]).toString().trim();
    assert.strictEqual(sha(out), py);
    assert.strictEqual(sha(await BB.convert(out, M, true)), M.stock_sha256);
  });
}

(async () => {
  let failed = 0;
  for (const [name, fn] of tests) {
    try { await fn(); console.log("ok   " + name); }
    catch (e) { failed++; console.log("FAIL " + name + "\n     " + (e && e.message)); }
  }
  if (!fw) console.log("skip the official file (set BLUEBOX_BIN)");
  console.log(failed ? failed + " failed" : "all passed");
  process.exit(failed ? 1 : 0);
})();
