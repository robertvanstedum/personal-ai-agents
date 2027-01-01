#!/usr/bin/env node
// bin/check.mjs - automated checks over the alt x state x width matrix + the package's interactions; writes results.json.
// Usage: node bin/check.mjs <packageDir> [--alt=ID] [--state=ID] [--width=N] [--page=ID]   (filters make a PARTIAL run; validate will reject it)
// Needs Playwright (see README: PLAYWRIGHT_MODULE). Exit 1 if any check failed, 2 on setup errors.
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import assert from 'node:assert/strict';
import { pathToFileURL } from 'node:url';
import { KIT_ROOT, KIT_VERSION, NOT_COVERED, parseArgs, readJson, loadPackage, buildMatrix, cellUrl, cellFailures, sourceHash, expectedInteractions } from '../lib/kit.mjs';
import { resolvePlaywright, resolveChrome, MISSING_PLAYWRIGHT } from '../lib/env.mjs';
import { createServer, listen } from '../lib/static.mjs';
import { launchPlaywright } from '../lib/browser.mjs';
import { probe } from '../lib/probes.mjs';

const die = (msg, code = 2) => { console.error(msg); process.exit(code); };
const { _: pos, flags } = parseArgs(process.argv.slice(2));
const pkgDir = path.resolve(pos[0] || '.');
const pkg = loadPackage(pkgDir);
if (pkg.error) die(pkg.error);
if (pkg.errors.length) die('review.config.json is invalid:\n  - ' + pkg.errors.join('\n  - '));
const config = pkg.config;
const rev = readJson(path.join(pkgDir, 'REVISION.json'));
if (!rev.ok || !rev.value.revision) die('REVISION.json is missing or has no "revision"');

let pw, chrome;
try { pw = resolvePlaywright([pkgDir]); chrome = resolveChrome(); } catch (e) { die(e.message); }
if (!pw) die(MISSING_PLAYWRIGHT + '\nTried: ' + (resolvePlaywright.tried || []).join('; '));

const filter = { page: flags.page, alt: flags.alt, state: flags.state, width: flags.width };
const cells = buildMatrix(config, filter);
if (!cells.length) die('The filter matched no matrix cells');
const filtered = Object.values(filter).some(Boolean);

const srv = await listen(createServer({ '/pkg': pkgDir, '/viewer': path.join(KIT_ROOT, 'viewer') }), 0);
const browser = await launchPlaywright(pw, chrome);
const origin = srv.origin;
const results = { cells: [], interactions: [] };

async function newPage(width, height) {
  const ctx = await browser.newContext({ viewport: { width, height }, deviceScaleFactor: 1 });
  const page = await ctx.newPage();
  const log = { pageErrors: [], failedRequests: [] };
  page.on('pageerror', (e) => log.pageErrors.push(String(e.message || e)));
  page.on('console', (m) => { if (m.type() === 'error' && !/Failed to load resource/.test(m.text())) log.pageErrors.push('console.error: ' + m.text()); });
  page.on('response', (r) => { if (r.status() >= 400 && !r.url().endsWith('/favicon.ico')) log.failedRequests.push(`${r.status()} ${r.url().replace(origin, '')}`); });
  page.on('requestfailed', (r) => log.failedRequests.push(`failed ${r.url().replace(origin, '')}`));
  page.setDefaultTimeout(8000);
  return { ctx, page, log };
}
const settle = async (page) => { await page.evaluate(() => document.fonts && document.fonts.ready).catch(() => {}); await page.waitForTimeout(150); };

async function runCell(cell) {
  const { ctx, page, log } = await newPage(cell.width, cell.height);
  const out = { page: cell.page, alt: cell.alt, state: cell.state, width: cell.width, height: cell.height, kb: cell.kb, id: cell.id,
    url: cellUrl(cell), screenshot: 'screens/' + cell.file };
  try {
    const resp = await page.goto(`${origin}/pkg/${out.url}`, { waitUntil: 'load', timeout: 20000 });
    out.httpStatus = resp ? resp.status() : null;
    out.loaded = !!resp && resp.ok();
    await settle(page);
    const layout = await page.evaluate(probe, { mode: 'layout', minTouch: cell.width <= 768 ? config.checks.min_touch_target_px : 0,
      longText: config.checks.long_text_state === cell.state });
    Object.assign(out, layout);
    if (cell.width > 768 || config.checks.min_touch_target_px === 0) out.smallTouchTargets = [];
    if (config.checks.tab_order_probe) out.tabProbe = await tabProbe(page);
    if (cell.kb) { const r = await page.evaluate(probe, { mode: 'input' }); out.inputVisible = r.found ? r.visible : null; out.inputProbe = r; }
  } catch (e) { out.loaded = false; log.pageErrors.push('check error: ' + String(e.message).split('\n')[0]); }
  out.pageErrors = log.pageErrors; out.failedRequests = log.failedRequests;
  out.failures = cellFailures(out, config); out.pass = out.failures.length === 0;
  await ctx.close();
  return out;
}

/** Press Tab through the page; every visible tabbable control must get focus and focus must never stick. */
async function tabProbe(page) {
  await page.evaluate(() => { if (document.activeElement && document.activeElement !== document.body) document.activeElement.blur(); window.scrollTo(0, 0); });
  const expected = await page.evaluate(probe, { mode: 'expected' });
  const visited = new Set(), order = [];
  let last = null, trapped = false;
  for (let i = 0; i < expected.length + 3; i++) {
    await page.keyboard.press('Tab');
    const a = await page.evaluate(probe, { mode: 'active' });
    if (a.key) {
      if (a.key === last && expected.length > 1 && visited.size < expected.length) { trapped = true; break; }
      visited.add(a.key); if (order.length < 40) order.push(a.selector);
    }
    last = a.key;
  }
  const unreachable = expected.filter((e) => !visited.has(e.key)).map((e) => e.selector);
  return { expected: expected.length, visitedCount: visited.size, reachable: unreachable.length === 0, unreachable, trapped, order };
}

const t0 = Date.now();
for (const cell of cells) {
  const r = await runCell(cell);
  results.cells.push(r);
  process.stdout.write(r.pass ? '.' : `\nFAIL ${cell.id}: ${r.failures.join('; ')}\n`);
}
process.stdout.write('\n');

// ---- package interactions ----
let interactionsError = null;
if (config.interactions) {
  const file = path.join(pkgDir, config.interactions);
  try {
    if (!fs.existsSync(file)) throw new Error(`${config.interactions} not found`);
    const mod = await import(pathToFileURL(file).href + '?v=' + Date.now());
    const list = mod.default;
    if (!Array.isArray(list) || !list.length) throw new Error('interactions file must default-export a non-empty array of {name, run}');
    for (const it of list) {
      if (typeof it?.name !== 'string' || typeof it.run !== 'function') throw new Error('each interaction needs a string name and a run(page, ctx) function');
    }
    const exp = expectedInteractions(list, config);
    if (exp.dupes.length) throw new Error('duplicate interaction name/alt/width: ' + exp.dupes[0] + ' (interaction names must be unique)');
    for (const item of exp.expected) {
      const it = list.find((x) => x.name === item.name), alt = { id: item.alt }, width = item.width;
      if (filtered && ((filter.alt && filter.alt !== alt.id) || (filter.width && +filter.width !== width))) continue;
      const state = item.state;
      const height = config.heights[width] ?? (width < 700 ? 780 : 900);
      const { ctx, page, log } = await newPage(width, height);
      const entry = config.pages[0].url || config.entry;
      const url = (st = state, extra = '') => `${origin}/pkg/${entry}${entry.includes('?') ? '&' : '?'}alt=${encodeURIComponent(alt.id)}&state=${encodeURIComponent(st)}&bare=1${extra}`;
      const rec = { id: item.id, name: it.name, alt: alt.id, state, width, pass: false, error: null };
      try {
        await page.goto(url(), { waitUntil: 'load' }); await settle(page);
        await Promise.race([it.run(page, { assert, alt: alt.id, state, width, config, origin, url, goto: async (st) => { await page.goto(url(st), { waitUntil: 'load' }); await settle(page); } }),
          new Promise((_, rej) => setTimeout(() => rej(new Error('interaction timed out after 30s')), 30000))]);
        if (log.pageErrors.length) throw new Error('page error during interaction: ' + log.pageErrors[0]);
        rec.pass = true;
      } catch (e) { rec.error = String(e.message || e).split('\n')[0]; }
      results.interactions.push(rec);
      console.log(`${rec.pass ? 'ok  ' : 'FAIL'} interaction "${rec.name}" alt=${rec.alt} w=${rec.width}${rec.error ? ': ' + rec.error : ''}`);
      await ctx.close();
    }
  } catch (e) {
    interactionsError = String(e.message || e);
    results.interactions.push({ name: '(interactions file)', pass: false, error: interactionsError });
    console.log('FAIL interactions: ' + interactionsError);
  }
}

const chromeVersion = browser.version();
await browser.close(); await srv.close();

const cellsPass = results.cells.filter((c) => c.pass).length, intPass = results.interactions.filter((i) => i.pass).length;
const out = {
  generated_by: 'ui-review-kit/bin/check.mjs',
  kit: { name: 'ui-review-kit', version: KIT_VERSION },
  package: path.basename(pkgDir),
  revision: rev.value.revision,
  source_hash: sourceHash(pkgDir),
  generated_at: new Date().toISOString(),
  environment: { node: process.version, playwright: pw.version, playwright_source: pw.source, chromium: chromeVersion,
    chrome_path: chrome?.path || '(playwright default)', platform: `${os.platform()} ${os.release()}`, duration_s: Math.round((Date.now() - t0) / 100) / 10 },
  matrix: { filtered, pages: config.pages.map((p) => p.id), alternatives: config.alternatives.map((a) => a.id), states: config.states.map((s) => s.id),
    widths: config.widths, keyboard_simulation: config.keyboard.enabled ? config.keyboard : false, cell_count: cells.length, cell_ids: cells.map((c) => c.id) },
  checks_config: config.checks,
  summary: { cells: results.cells.length, cells_passed: cellsPass, cells_failed: results.cells.length - cellsPass,
    interactions: results.interactions.length, interactions_passed: intPass, interactions_failed: results.interactions.length - intPass },
  cells: results.cells,
  interactions: results.interactions,
  not_covered: NOT_COVERED,
};
fs.writeFileSync(path.join(pkgDir, 'results.json'), JSON.stringify(out, null, 2) + '\n');
const s = out.summary;
console.log(`check: ${s.cells_passed}/${s.cells} cells passed, ${s.interactions_passed}/${s.interactions} interactions passed -> results.json (revision ${out.revision}${filtered ? ', PARTIAL: filtered run' : ''})`);
process.exit(s.cells_failed || s.interactions_failed ? 1 : 0);
