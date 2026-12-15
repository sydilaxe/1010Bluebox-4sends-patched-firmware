// The patcher page end to end in Chromium: choose the file, download, check what comes out.
//
//   BLUEBOX_BIN=/path/to/official/BLUEBOX.BIN node tests/test_page.cjs [screenshot.png]
//
// Needs Playwright with Chromium, and the official file (so it doesn't run in CI).
"use strict";
const fs = require("fs");
const os = require("os");
const path = require("path");
const assert = require("assert");
const crypto = require("crypto");
const { chromium } = require("playwright");

const fw = process.env.BLUEBOX_BIN;
if (!fw) { console.log("skip: set BLUEBOX_BIN"); process.exit(0); }
const root = path.join(__dirname, "..");
const M = JSON.parse(fs.readFileSync(path.join(root, "patches.json"), "utf8"));
const sha = (b) => crypto.createHash("sha256").update(b).digest("hex");

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ acceptDownloads: true });
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await page.goto("file://" + path.join(root, "patcher.html"));
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "bbpatch-"));

  async function run(file) {
    await page.setInputFiles("#file", file);
    await page.waitForSelector("#go:not([hidden])");
    const [dl] = await Promise.all([page.waitForEvent("download"), page.click("#go")]);
    const out = path.join(tmp, path.basename(file) + ".out");
    await dl.saveAs(out);
    return out;
  }

  const patched = await run(fw);
  const want = require("child_process").execFileSync("python3", ["-c",
    "import sys; sys.path.insert(0, sys.argv[1]); import patch_bluebox as pb; " +
    "print(pb.sha256(pb.convert(open(sys.argv[2], 'rb').read(), pb.load_manifest(), False)))", root, fw])
    .toString().trim();
  assert.strictEqual(sha(fs.readFileSync(patched)), want, "the page's patched file is the CLI's");
  assert.match(await page.textContent("#status"), new RegExp(M.shows.replace(".", "\\.")));

  const restored = await run(patched);
  assert.strictEqual(sha(fs.readFileSync(restored)), M.stock_sha256, "restore gives the official file");

  const bad = path.join(tmp, "other.bin");
  fs.writeFileSync(bad, Buffer.alloc(1024));
  await page.setInputFiles("#file", bad);
  await page.waitForFunction(() => document.querySelector("#status").className === "bad");
  assert(await page.isHidden("#go"), "nothing to download for a foreign file");

  if (process.argv[2]) {
    await page.setInputFiles("#file", fw);
    await page.waitForSelector("#go:not([hidden])");
    await page.screenshot({ path: process.argv[2], fullPage: true });
  }
  assert.deepStrictEqual(errors, []);
  await browser.close();
  console.log("ok   patch, restore and refusal in the page");
})().catch((e) => { console.error("FAIL " + e.message); process.exit(1); });
