#!/usr/bin/env node
// bin/capture.mjs - save screens/<alt>-<state>-<width>[-kb].png for every matrix cell (prefix <page>- when a package has several pages).
// Usage: node bin/capture.mjs <packageDir> [--method=auto|playwright|chrome-cli] [--out=DIR] [--alt=ID] [--state=ID] [--width=N] [--page=ID]
// playwright: real CSS-pixel viewports (preferred). chrome-cli: fallback via Chrome CLI + viewer/frame.html (no Playwright needed).
// Writes <out>/manifest.json recording revision, source hash, method and PNG size per file. Exit 1 if any capture failed.
import fs from 'node:fs';
import path from 'node:path';
import { KIT_ROOT, KIT_VERSION, parseArgs, readJson, loadPackage, buildMatrix, cellUrl, sourceHash, readPngSize } from '../lib/kit.mjs';
import { resolvePlaywright, resolveChrome, MISSING_PLAYWRIGHT } from '../lib/env.mjs';
import { createServer, listen } from '../lib/static.mjs';
import { launchPlaywright, chromeCliShot } from '../lib/browser.mjs';

const die = (msg, code = 2) => { console.error(msg); process.exit(code); };
const { _: pos, flags } = parseArgs(process.argv.slice(2));
const pkgDir = path.resolve(pos[0] || '.');
const pkg = loadPackage(pkgDir);
if (pkg.error) die(pkg.error);
if (pkg.errors.length) die('review.config.json is invalid:\n  - ' + pkg.errors.join('\n  - '));
const config = pkg.config;
const rev = readJson(path.join(pkgDir, 'REVISION.json'));
if (!rev.ok || !rev.value.revision) die('REVISION.json is missing or has no "revision"');

let pw = null, chrome = null;
try { chrome = resolveChrome(); if ((flags.method || 'auto') !== 'chrome-cli') pw = resolvePlaywright([pkgDir]); } catch (e) { die(e.message); }
let method = flags.method || process.env.CAPTURE_METHOD || 'auto';
if (method === 'auto') method = pw ? 'playwright' : (chrome ? 'chrome-cli' : null);
if (!method) die(MISSING_PLAYWRIGHT + '\nNo Chrome found either: set CHROME_PATH.');
if (method === 'playwright' && !pw) die(MISSING_PLAYWRIGHT);
if (method === 'chrome-cli' && !chrome) die('chrome-cli capture needs Chrome: set CHROME_PATH=/path/to/Chrome');
if (method !== 'playwright' && method !== 'chrome-cli') die(`unknown --method=${method}`);

const cells = buildMatrix(config, { page: flags.page, alt: flags.alt, state: flags.state, width: flags.width });
if (!cells.length) die('The filter matched no matrix cells');
const outDir = path.resolve(flags.out || path.join(pkgDir, 'screens'));
fs.mkdirSync(outDir, { recursive: true });
const manifestFile = path.join(outDir, 'manifest.json');
const old = readJson(manifestFile);
const manifest = { generated_by: 'ui-review-kit/bin/capture.mjs', kit_version: KIT_VERSION, files: old.ok && old.value.files ? old.value.files : {} };
const hash = sourceHash(pkgDir);

const srv = await listen(createServer({ '/pkg': pkgDir, '/viewer': path.join(KIT_ROOT, 'viewer') }), 0);
const browser = method === 'playwright' ? await launchPlaywright(pw, chrome) : null;
let failed = 0;
console.log(`capture: ${cells.length} screenshots via ${method}${method === 'playwright' ? ` (playwright ${pw.version})` : ''} -> ${outDir}`);
for (const cell of cells) {
  const out = path.join(outDir, cell.file);
  try {
    if (method === 'playwright') {
      const ctx = await browser.newContext({ viewport: { width: cell.width, height: cell.height }, deviceScaleFactor: 1 });
      const page = await ctx.newPage();
      await page.goto(`${srv.origin}/pkg/${cellUrl(cell)}`, { waitUntil: 'load', timeout: 20000 });
      await page.evaluate(() => document.fonts && document.fonts.ready).catch(() => {});
      await page.waitForTimeout(150);
      await page.screenshot({ path: out, fullPage: config.capture.full_page && !cell.kb, animations: 'disabled', caret: 'hide' });
      await ctx.close();
    } else await chromeCliShot({ chrome, origin: srv.origin, pageUrl: cellUrl(cell), out, width: cell.width, height: cell.height });
    const size = readPngSize(out);
    if (!size) throw new Error('output is not a valid PNG');
    manifest.files[cell.file] = { id: cell.id, revision: rev.value.revision, source_hash: hash, method: method === 'playwright' ? 'playwright' : 'chrome-cli-frame',
      cell_width: cell.width, cell_height: cell.height, png_width: size.width, png_height: size.height, bytes: size.bytes, captured_at: new Date().toISOString() };
    process.stdout.write('.');
  } catch (e) { failed++; console.log(`\nFAIL ${cell.file}: ${String(e.message).split('\n')[0]}`); }
}
process.stdout.write('\n');
if (browser) await browser.close();
await srv.close();
fs.writeFileSync(manifestFile, JSON.stringify(manifest, null, 2) + '\n');
console.log(`capture: ${cells.length - failed}/${cells.length} saved, manifest ${manifestFile} (revision ${rev.value.revision})`);
process.exit(failed ? 1 : 0);
