#!/usr/bin/env node
// test/viewer-proof.mjs - proves a person can use the viewer on this machine, and leaves pictures of it (SPEC.md, case V).
// Starts the real bin/serve.mjs on a package, then clicks through design, state and width as a reviewer would.
// Guarantees on exit 0: the preview really changed each time, results.json was made by this kit version, and the server
// did not answer on any non-loopback address. It does not judge how the page looks.
// Usage: node test/viewer-proof.mjs <packageDir> <outDir>     Run bin/run.mjs on the package first.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { spawn } from 'node:child_process';
import { KIT_ROOT, KIT_VERSION, readJson } from '../lib/kit.mjs';
import { resolvePlaywright, resolveChrome, MISSING_PLAYWRIGHT } from '../lib/env.mjs';
import { launchPlaywright } from '../lib/browser.mjs';

const [pkgArg, outArg] = process.argv.slice(2);
if (!pkgArg || !outArg) { console.error('usage: node test/viewer-proof.mjs <packageDir> <outDir>'); process.exit(2); }
const pkg = path.resolve(pkgArg), out = path.resolve(outArg);
const config = readJson(path.join(pkg, 'review.config.json')), results = readJson(path.join(pkg, 'results.json'));
assert.ok(config.ok, 'review.config.json is readable');
assert.ok(results.ok, 'results.json is readable: run bin/run.mjs first');
assert.equal(results.value.kit.version, KIT_VERSION, 'results.json was made by this kit version');
const alts = config.value.alternatives, states = config.value.states;
assert.ok(alts.length > 1 && states.length > 1, 'the package needs two designs and two states to show a change');
const pw = resolvePlaywright([pkg]);
if (!pw) { console.error(MISSING_PLAYWRIGHT); process.exit(2); }
fs.mkdirSync(out, { recursive: true });

const server = spawn(process.execPath, [path.join(KIT_ROOT, 'bin/serve.mjs'), pkg, '--port=0'], { stdio: ['ignore', 'pipe', 'inherit'] });
let browser;
try {
  let text = ''; server.stdout.on('data', (d) => (text += d));
  for (let i = 0; i < 100 && !/Package page/.test(text); i++) await new Promise((r) => setTimeout(r, 100));
  const url = text.match(/http:\/\/127\.0\.0\.1:(\d+)\/viewer\/\S+/);
  assert.ok(url, `serve.mjs printed no loopback viewer address: ${text}`);

  const others = Object.values(os.networkInterfaces()).flat().filter((a) => a.family === 'IPv4' && !a.internal).map((a) => a.address);
  for (const address of others) {
    const answered = await fetch(`http://${address}:${url[1]}/viewer/index.html`, { signal: AbortSignal.timeout(3000) }).then(() => true, () => false);
    assert.equal(answered, false, 'the server answered on a non-loopback address');
  }
  // Without another address the claim was not tested, and the log must not read as if it was.
  console.log(others.length ? `loopback only: refused on ${others.length} other address(es)` : 'loopback only: NOT TESTED, this machine has no other address');

  browser = await launchPlaywright(pw, resolveChrome());
  const page = await browser.newPage({ viewport: { width: 1900, height: 1100 } });
  const errors = []; page.on('pageerror', (e) => errors.push(String(e)));
  await page.goto(url[0]);
  const steps = [
    { name: 'phone', alt: alts[0].id, state: states[0].id, width: 390 },
    { name: 'phone-other-design', alt: alts[1].id, state: states[0].id, width: 390 },
    { name: 'desktop', alt: alts[1].id, state: states[0].id, width: 1440 },
    { name: 'desktop-other-state', alt: alts[1].id, state: states.at(-1).id, width: 1440 },
  ];
  for (const step of steps) {
    for (const [group, value] of [['#gAlt', step.alt], ['#gState', step.state], ['#gWidth', step.width]]) await page.locator(`${group} button[data-v="${value}"]`).click();
    // Wait on the framed document itself: the pressed button alone would pass even if the preview never reloaded.
    await page.waitForFunction((s) => { const w = document.querySelector('#f').contentWindow, q = new URLSearchParams(w.location.search);
      return w.document.readyState === 'complete' && q.get('alt') === s.alt && q.get('state') === s.state && w.innerWidth === s.width; }, step, { timeout: 10000 });
    await page.screenshot({ path: path.join(out, `viewer-${step.name}-${step.width}.png`) });
    console.log(`viewer: design ${step.alt}, state ${step.state}, width ${step.width}`);
  }
  assert.deepEqual(errors, [], 'the viewer raised page errors');
  console.log(`viewer proof passed: kit ${KIT_VERSION}, pictures in ${out}`);
} finally { await browser?.close(); server.kill(); }
