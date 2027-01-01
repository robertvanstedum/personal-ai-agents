#!/usr/bin/env node
// test/selftest.mjs - proves the kit works and that the validator fails when it should.
// 1) copies TEMPLATE to a temp dir, runs check + capture + validate (must pass)
// 2) checks the Chrome-CLI fallback, the static server's safety, and the viewer (incl. the simulated comment flow)
// 3) breaks copies of the passing package in many ways and asserts validate exits non-zero with a specific message.
// Needs Playwright + Chrome resolvable (see README). Takes ~1-2 minutes. Usage: node test/selftest.mjs [--keep]
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { spawn, spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { KIT_ROOT, readPngSize, parseArgs, validateConfig, buildMatrix } from '../lib/kit.mjs';
import { resolvePlaywright, resolveChrome, MISSING_PLAYWRIGHT } from '../lib/env.mjs';
import { createServer, listen } from '../lib/static.mjs';
import { launchPlaywright } from '../lib/browser.mjs';
import { validateLedger } from '../lib/ledger.mjs';

const { flags } = parseArgs(process.argv.slice(2));
const TEMPLATE = path.join(KIT_ROOT, 'TEMPLATE');
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'uirk-selftest-'));
const node = process.execPath;
const run = (script, args, opts = {}) => {
  const r = spawnSync(node, [path.join(KIT_ROOT, 'bin', script), ...args], { encoding: 'utf8', timeout: 300000, ...opts });
  return { code: r.status, out: (r.stdout || '') + (r.stderr || '') };
};
let passed = 0; const failures = [];
const ok = (name, cond, detail = '') => { if (cond) { passed++; console.log(`  PASS  ${name}`); } else { failures.push(name); console.log(`  FAIL  ${name}${detail ? '\n        ' + String(detail).split('\n').slice(0, 12).join('\n        ') : ''}`); } };
const clone = (name) => { const d = path.join(tmp, name); fs.cpSync(good, d, { recursive: true }); return d; };
const edit = (d, f, fn) => { const p = path.join(d, f); fs.writeFileSync(p, fn(fs.readFileSync(p, 'utf8'))); };
const rj = (d, f) => JSON.parse(fs.readFileSync(path.join(d, f), 'utf8'));
const wj = (d, f, v) => fs.writeFileSync(path.join(d, f), JSON.stringify(v, null, 2));

let pw, chrome;
try { pw = resolvePlaywright(); chrome = resolveChrome(); } catch (e) { console.error(e.message); process.exit(2); }
if (!pw) { console.error(MISSING_PLAYWRIGHT); process.exit(2); }
console.log(`kit selftest: playwright ${pw.version} (${pw.source}), chrome ${chrome ? chrome.path : '(playwright default)'}, node ${process.version}\ntemp dir ${tmp}\n`);

// ---------- 1. happy path ----------
// The kit is published: a home-folder or drive path in it is a leak and breaks every other machine.
{ const leaks = []; const walk = (dir) => { for (const n of fs.readdirSync(dir)) { if (['node_modules', '.DS_Store', 'kit.paths.json'].includes(n)) continue; const p = path.join(dir, n);
    if (fs.statSync(p).isDirectory()) walk(p); else if (/\/(Users|home|Volumes)\/[\w.-]+/.test(fs.readFileSync(p, 'utf8'))) leaks.push(path.relative(KIT_ROOT, p)); } };
  walk(KIT_ROOT); ok('no kit file names a home folder or a mounted drive', leaks.length === 0, leaks.join('\n')); }
console.log('1. TEMPLATE -> check -> capture -> validate');
const good = path.join(tmp, 'good');
fs.cpSync(TEMPLATE, good, { recursive: true }); fs.rmSync(path.join(good, 'ADOPT.md'));
const before = run('validate.mjs', [good]);
ok('validate FAILS before check/capture (no evidence yet)', before.code === 1 && /required artifact missing: results\.json/.test(before.out), before.out);
const chk = run('check.mjs', [good]); ok('check exits 0 (all cells and interactions pass)', chk.code === 0, chk.out);
const cap = run('capture.mjs', [good]); ok('capture exits 0 (playwright)', cap.code === 0, cap.out);
const val = run('validate.mjs', [good]);
ok('validate exits 0', val.code === 0, val.out);
ok('validate says AUTOMATED: PASS', /AUTOMATED: PASS/.test(val.out), val.out);
ok('all three human gates are reported pending (never approved)', (val.out.match(/pending/g) || []).length >= 3 && !/recorded in ledger/.test(val.out), val.out);
const strict = run('validate.mjs', [good, '--strict-gates']); ok('--strict-gates exits 1 while gates are pending', strict.code === 1, strict.out);
const res = rj(good, 'results.json');
ok('results.json records revision, kit/node/playwright versions, not_covered, matrix', res.revision === 'r1' && res.kit.version && res.environment.node && res.environment.playwright && res.not_covered.length >= 5 && res.matrix.cell_count === res.cells.length, JSON.stringify(res.matrix).slice(0, 200));
const w390 = fs.readdirSync(path.join(good, 'screens')).filter((n) => /-390\.png$/.test(n)).map((n) => readPngSize(path.join(good, 'screens', n)).width);
ok('320/390 screenshots are real CSS-pixel widths (playwright viewport)', w390.length === 8 && w390.every((w) => w === 390) && readPngSize(path.join(good, 'screens', 'a-default-320.png')).width === 320, w390.join());
ok('keyboard-simulated screenshots exist and are shorter', ['a', 'b'].every((a) => fs.existsSync(path.join(good, 'screens', `${a}-default-390-kb.png`))) && readPngSize(path.join(good, 'screens', 'a-default-390-kb.png')).height === 480);

// ---------- 2. fallback, server, viewer ----------
console.log('\n2. Chrome-CLI fallback, server safety, viewer');
if (chrome) {
  const fb = path.join(tmp, 'fallback-shots');
  const r = run('capture.mjs', [good, '--method=chrome-cli', '--alt=a', '--state=error', '--width=320', `--out=${fb}`]);
  const f = path.join(fb, 'a-error-320.png'); const sz = fs.existsSync(f) ? readPngSize(f) : null;
  ok('chrome-cli fallback capture works without Playwright (framed 320px page)', r.code === 0 && sz && sz.width >= 320 && sz.height >= 600 && JSON.parse(fs.readFileSync(path.join(fb, 'manifest.json'))).files['a-error-320.png'].method === 'chrome-cli-frame', r.out);
} else console.log('  SKIP  chrome-cli fallback: no Chrome path found (set CHROME_PATH to test it)');

const sp = spawn(node, [path.join(KIT_ROOT, 'bin/serve.mjs'), good, '--port=0'], { stdio: ['ignore', 'pipe', 'pipe'] });
let serveOut = ''; sp.stdout.on('data', (d) => (serveOut += d));
for (let i = 0; i < 50 && !/Package page/.test(serveOut); i++) await new Promise((r) => setTimeout(r, 100));
const m = serveOut.match(/(http:\/\/127\.0\.0\.1:\d+)\/pkg\//);
ok('serve.mjs prints a 127.0.0.1 URL', !!m, serveOut);
if (m) {
  const o = m[1];
  const g = async (p) => fetch(o + p).then((r) => r.status).catch(() => 0);
  ok('server serves /pkg/index.html and /viewer/', (await g('/pkg/index.html')) === 200 && (await g('/viewer/index.html')) === 200);
  ok('server refuses path traversal', [403, 404].includes(await g('/pkg/%2e%2e/%2e%2e/etc/passwd')) && [403, 404].includes(await g('/pkg/..%2f..%2fpackage.json')));
}
sp.kill();

const server = await listen(createServer({ '/pkg': good, '/viewer': path.join(KIT_ROOT, 'viewer') }), 0);
const browser = await launchPlaywright(pw, chrome);
try {
  const page = await (await browser.newContext({ viewport: { width: 1400, height: 950 } })).newPage();
  const errs = []; page.on('pageerror', (e) => errs.push(String(e)));
  page.setDefaultTimeout(8000);
  await page.goto(`${server.origin}/viewer/index.html?pkg=/pkg/`);
  await page.waitForFunction(() => document.querySelector('#pRev')?.textContent.includes('r1'));
  ok('viewer header shows revision, editor, status from REVISION.json', /revision r1/.test(await page.locator('#pRev').innerText()) && /Your Agent Name/.test(await page.locator('#pEd').innerText()) && /in progress/.test(await page.locator('#pStatus').innerText()));
  ok('viewer shows last results.json outcome in header', /44\/44 cells/.test(await page.locator('#pRes').innerText()));
  await page.locator('#gWidth button[data-v="320"]').click();
  ok('width control sets the iframe to a real 320px layout', (await page.locator('#f').evaluate((f) => f.contentWindow.innerWidth)) === 320);
  await page.locator('#gState button', { hasText: 'Error' }).click();
  await page.waitForFunction(() => document.querySelector('#f').contentDocument.getElementById('error')?.hidden === false);
  ok('state control loads ?state=error&bare=1 (lab bar hidden)', await page.locator('#f').evaluate((f) => f.contentDocument.getElementById('labbar').hidden));
  await page.locator('#gState button', { hasText: 'Default' }).click();
  await page.locator('#kb').check();
  ok('keyboard toggle shortens the frame by 300px (simulated)', (await page.locator('#f').evaluate((f) => f.contentWindow.innerHeight)) === 340);
  await page.locator('#kb').uncheck();
  await page.locator('[data-tab=matrix]').click();
  ok('matrix tab shows results per cell, none failing', (await page.locator('#panel .c.ok').count()) >= 40 && (await page.locator('#panel .c.bad').count()) === 0);
  await page.locator('[data-tab=ledger]').click();
  ok('ledger tab lists FEEDBACK_LEDGER.json entries', /L-001/.test(await page.locator('#panel').innerText()));
  await page.locator('[data-tab=prov]').click();
  ok('provenance tab shows tokens source/version', /tokens\.css/.test(await page.locator('#panel').innerText()) && /template-0/.test(await page.locator('#panel').innerText()));
  await page.locator('[data-tab=review]').click();
  ok('simulation banner is visible', (await page.locator('.banner').first().innerText()).includes('Simulated: stored in this browser only. Not shared, not private storage.'));
  await page.locator('#cm').check();
  await page.locator('#who').fill('Owner'); await page.locator('#who').dispatchEvent('change');
  await page.frameLocator('#f').locator('#title').click();
  ok('comment mode: clicking an element in the iframe anchors a comment (selector, snippet)', /#title/.test(await page.locator('#panel .card').first().innerText()) && /Starter list/.test(await page.locator('#panel .card').first().innerText()));
  await page.locator('#newText').fill('Make this heading quieter');
  await page.locator('#addC').click();
  await page.locator('[data-rt]').first().fill('Will do in r2'); await page.locator('#who').fill('Claude'); await page.locator('[data-reply]').first().click();
  await page.locator('[data-res]').first().click();
  await page.locator('[data-dv]').first().selectOption('changed'); await page.locator('#who').fill('Owner'); await page.locator('[data-ds]').first().click();
  const card = await page.locator('#panel .card').first().innerText();
  ok('comment has attributed reply, resolved status and disposition with revision', /Owner/.test(card) && /Claude/.test(card) && /resolved/.test(card) && /changed @ r1/.test(card), card);
  await page.reload(); await page.waitForFunction(() => document.querySelector('#pRev')?.textContent.includes('r1'));
  ok('comments persist in localStorage across reload (browser only)', /Make this heading quieter/.test(await page.locator('#panel').innerText()));
  await page.locator('#exp').click();
  const exported = JSON.parse(await page.locator('textarea.out').inputValue());
  const types = exported.entries.map((e) => e.type + (e.simulated ? '*' : ''));
  ok('Export to ledger JSON: simulated comment/reply/decision entries appended to existing ledger', types.includes('comment*') && types.includes('reply*') && types.includes('decision*') && types.includes('note') && !types.includes('approval*') && !types.includes('approval'), types.join());
  ok('exported ledger passes the kit ledger validator', validateLedger(exported, { revision: 'r1', editor: 'Your Agent Name' }).errors.length === 0, JSON.stringify(validateLedger(exported, { revision: 'r1' }).errors));
  ok('viewer raised no page errors', errs.length === 0, errs.join('\n'));
} finally { await browser.close(); await server.close(); }

// ---------- 3. break it ----------
console.log('\n3. Deliberate breakage: validate must fail with a specific message');
const expectFail = (name, dir, re) => { const r = run('validate.mjs', [dir]); ok(`${name}`, r.code === 1 && re.test(r.out), `exit ${r.code}\n${r.out}`); };
let d = clone('b-screenshot'); fs.rmSync(path.join(d, 'screens/b-long-320.png'));
expectFail('deleted screenshot -> "missing screenshot screens/b-long-320.png"', d, /missing screenshot screens\/b-long-320\.png/);
d = clone('b-revision'); wj(d, 'REVISION.json', { ...rj(d, 'REVISION.json'), revision: 'r2' });
expectFail("changed revision -> \"results.json revision 'r1' != REVISION.json revision 'r2'\"", d, /results\.json revision 'r1' != REVISION\.json revision 'r2'/);
d = clone('b-width'); wj(d, 'review.config.json', { ...rj(d, 'review.config.json'), widths: [320, 390, 900, 1440] });
expectFail('removed required width 768 -> mandatory baseline width message', d, /lacks mandatory baseline width\(s\): 768/);
d = clone('b-approval-agent'); wj(d, 'FEEDBACK_LEDGER.json', { ...rj(d, 'FEEDBACK_LEDGER.json'), entries: [...rj(d, 'FEEDBACK_LEDGER.json').entries,
  { id: 'L-900', type: 'approval', by: 'Codex', at: '2026-10-07T12:00:00Z', revision: 'r1', scope: { screen: 'main', state: 'default', revision: 'r1' }, source: 'made up' }] });
expectFail('fake approval by a non-owner -> approval "by" != owner', d, /approval "by" is 'Codex' but the ledger owner is 'Owner'/);
d = clone('b-approval-nosource'); wj(d, 'FEEDBACK_LEDGER.json', { ...rj(d, 'FEEDBACK_LEDGER.json'), entries: [...rj(d, 'FEEDBACK_LEDGER.json').entries,
  { id: 'L-901', type: 'approval', by: 'Owner', at: '2026-10-07T12:00:00Z', revision: 'r1', scope: { screen: 'main', state: 'default', revision: 'r1' } }] });
expectFail('approval without source -> needs a "source"', d, /approval needs a "source"/);
d = clone('b-approval-noscope'); wj(d, 'FEEDBACK_LEDGER.json', { ...rj(d, 'FEEDBACK_LEDGER.json'), entries: [...rj(d, 'FEEDBACK_LEDGER.json').entries,
  { id: 'L-902', type: 'approval', by: 'Owner', at: '2026-10-07T12:00:00Z', revision: 'r1', source: 'chat' }] });
expectFail('approval without scope -> needs scope {screen, state, revision}', d, /approval needs scope \{screen, state, revision\}/);
d = clone('b-approval-sim'); wj(d, 'FEEDBACK_LEDGER.json', { ...rj(d, 'FEEDBACK_LEDGER.json'), entries: [...rj(d, 'FEEDBACK_LEDGER.json').entries,
  { id: 'L-903', type: 'approval', by: 'Owner', at: '2026-10-07T12:00:00Z', revision: 'r1', scope: { screen: 'main', state: 'default', revision: 'r1' }, source: 'viewer', simulated: true }] });
expectFail('simulated approval -> "an approval cannot be simulated"', d, /an approval cannot be simulated/);
d = clone('b-limits'); fs.writeFileSync(path.join(d, 'LIMITATIONS.md'), '  \n');
expectFail('empty LIMITATIONS.md -> required artifact empty', d, /required artifact empty: LIMITATIONS\.md/);
d = clone('b-handoff'); fs.rmSync(path.join(d, 'HANDOFF.md'));
expectFail('missing HANDOFF.md -> required artifact missing', d, /required artifact missing: HANDOFF\.md/);
d = clone('b-results'); fs.rmSync(path.join(d, 'results.json'));
expectFail('missing results.json -> required artifact missing', d, /required artifact missing: results\.json/);
d = clone('b-tokens'); { const c = rj(d, 'review.config.json'); delete c.tokens; wj(d, 'review.config.json', c); }
expectFail('tokens provenance removed -> "tokens provenance missing"', d, /tokens provenance missing/);
d = clone('b-ledger'); fs.writeFileSync(path.join(d, 'FEEDBACK_LEDGER.json'), '{ not json');
expectFail('corrupt FEEDBACK_LEDGER.json -> ledger failure', d, /FEEDBACK_LEDGER\.json:/);
d = clone('b-reqstate'); wj(d, 'review.config.json', { ...rj(d, 'review.config.json'), required_states: ['default', 'nope'] });
expectFail('required state not defined -> config failure', d, /required state 'nope' is not defined/);
d = clone('b-failedcell'); { const r = rj(d, 'results.json'); r.cells.find((c) => c.id === 'main|a|long|390').noHorizontalOverflow = false; wj(d, 'results.json', r); }
expectFail('a recorded failed required check -> "check failed for a / long / 390px: horizontal overflow"', d, /check failed for a \/ long \/ 390px: horizontal overflow/);
d = clone('b-missingcell'); { const r = rj(d, 'results.json'); r.cells = r.cells.filter((c) => c.id !== 'main|b|error|768'); wj(d, 'results.json', r); }
expectFail('required alt/state/width without a result -> "no check result for b / error / 768px"', d, /no check result for b \/ error \/ 768px/);
d = clone('b-stale'); edit(d, 'index.html', (s) => s.replace('Starter list', 'Starter list (edited after the checks)'));
expectFail('page edited after check/capture -> explicit STALE message pointing at bin/run.mjs', d, /evidence is STALE: results\.json was generated from different source files.*node bin\/run\.mjs/);
d = clone('b-handwritten'); { const r = rj(d, 'results.json'); delete r.generated_by; wj(d, 'results.json', r); }
expectFail('results.json not produced by check.mjs -> rejected', d, /was not generated by bin\/check\.mjs/);

console.log('\n   real defects are caught by check.mjs itself (filtered run, one alt/width)');
d = clone('b-badpage');
edit(d, 'index.html', (s) => s.replace('</style>', '#add{min-height:20px;min-width:20px;padding:0 4px}.item{min-width:700px}</style>'));
const bad = run('check.mjs', [d, '--alt=a', '--state=default', '--width=390']);
ok('check.mjs flags horizontal overflow and small touch targets at 390px', bad.code === 1 && /horizontal overflow/.test(bad.out) && /touch target\(s\) under 44px/.test(bad.out), bad.out);
d = clone('b-noname'); edit(d, 'index.html', (s) => s.replace('<button id="toggle" type="button"', '<button id="icon" type="button" style="font-size:0"').replace('aria-controls="details">Show details</button>', '></button><button id="toggle" type="button" aria-expanded="false" aria-controls="details">Show details</button>'));
const nn = run('check.mjs', [d, '--alt=a', '--state=default', '--width=1440']);
ok('check.mjs flags a control without an accessible name', nn.code === 1 && /without accessible name/.test(nn.out), nn.out);
d = clone('b-interaction'); edit(d, 'interactions.mjs', (s) => s.replace("ctx.assert.equal(await page.locator('[data-item]').count(), before + 1, 'item count should grow by one');", "ctx.assert.equal(await page.locator('[data-item]').count(), before + 5, 'item count should grow by five');"));
const ib = run('check.mjs', [d, '--alt=a', '--width=1440', '--state=default']);
const ir = rj(d, 'results.json');
ok('check.mjs reports a failing interaction with its message', ib.code === 1 && ir.interactions.some((i) => !i.pass && /grow by five/.test(i.error)), ib.out);
expectFail('failing interaction -> validate reports "interaction failed"', d, /interaction failed: "adding an item appends it to the list"/);


console.log('\n   P1: interaction evidence must match the independently recomputed expected matrix');
const nInt = res.interactions.length;
ok('template expects interactions at every config width (12 results: 2 alts x (5 + 1 widths))', nInt === 12, String(nInt));
d = clone('i-onlyone'); { const r = rj(d, 'results.json'); r.interactions = r.interactions.slice(0, 1); r.summary.interactions = 1; r.summary.interactions_passed = 1; r.summary.interactions_failed = 0; wj(d, 'results.json', r); }
expectFail(`deleted ${nInt - 1} of ${nInt} interaction results (summary rewritten to match) -> expected results missing`, d, new RegExp(`${nInt - 1} of ${nInt} expected interaction result\\(s\\) missing`));
d = clone('i-dup'); { const r = rj(d, 'results.json'); r.interactions.push({ ...r.interactions[0] }); r.summary.interactions += 1; r.summary.interactions_passed += 1; wj(d, 'results.json', r); }
expectFail('duplicated interaction result -> "duplicate interaction result"', d, /duplicate interaction result: adding an item/);
d = clone('i-bogus'); { const r = rj(d, 'results.json'); r.interactions.push({ name: 'bogus', alt: 'a', state: 'default', width: 390, pass: true, error: null }); r.summary.interactions += 1; r.summary.interactions_passed += 1; wj(d, 'results.json', r); }
expectFail('bogus interaction result -> "unexpected interaction result: bogus|a|390"', d, /unexpected interaction result: bogus\|a\|390/);
d = clone('i-summary'); { const r = rj(d, 'results.json'); r.summary.interactions_passed = 99; wj(d, 'results.json', r); }
expectFail('tampered summary -> "summary disagrees with the recorded results"', d, /summary\.interactions_passed is 99 but the entries give \d+: summary disagrees/);
d = clone('i-summary-cells'); { const r = rj(d, 'results.json'); r.summary.cells_failed = 0; r.summary.cells = 3; wj(d, 'results.json', r); }
expectFail('tampered cell summary -> "summary disagrees"', d, /summary\.cells is 3 but the entries give 44/);
d = clone('i-fail-flag'); { const r = rj(d, 'results.json'); r.interactions[0].pass = 'yes'; wj(d, 'results.json', r); }
expectFail('non-boolean interaction pass -> rejected', d, /has no boolean pass/);

console.log('\n   P1: keyboard and cell evidence is typed and checked against the expected matrix');
d = clone('k-novis'); { const r = rj(d, 'results.json'); delete r.cells.find((c) => c.id === 'main|a|default|390|kb').inputVisible; wj(d, 'results.json', r); }
expectFail('deleted inputVisible on a keyboard cell -> fails (no typed result)', d, /keyboard-simulated cell has no typed inputVisible result/);
d = clone('k-null'); { const r = rj(d, 'results.json'); r.cells.find((c) => c.id === 'main|b|default|320|kb').inputVisible = null; wj(d, 'results.json', r); }
expectFail('inputVisible null (no field tested) -> fails unless declared not applicable', d, /no typed inputVisible result.*not_applicable/);
d = clone('k-false'); { const r = rj(d, 'results.json'); r.cells.find((c) => c.id === 'main|a|default|320|kb').inputVisible = false; wj(d, 'results.json', r); }
expectFail('inputVisible false -> fails', d, /focused input not visible in the shortened/);
d = clone('k-deletecell'); { const r = rj(d, 'results.json'); r.cells = r.cells.filter((c) => c.id !== 'main|a|default|390|kb'); wj(d, 'results.json', r); }
expectFail('deleted keyboard cell result -> "no check result ... (keyboard-simulated)"', d, /no check result for a \/ default \/ 390px \(keyboard-simulated\)/);
d = clone('k-width'); { const r = rj(d, 'results.json'); r.cells.find((c) => c.id === 'main|a|long|320').width = 1440; wj(d, 'results.json', r); }
expectFail("a cell's width changed -> identity mismatch", d, /main\|a\|long\|320 does not describe that matrix cell \(identity mismatch: width is 1440, expected 320\)/);
d = clone('k-kbflag'); { const r = rj(d, 'results.json'); r.cells.find((c) => c.id === 'main|a|default|390|kb').kb = false; wj(d, 'results.json', r); }
expectFail("a keyboard cell recorded with kb=false -> identity mismatch", d, /identity mismatch: kb is false, expected true/);
d = clone('k-alt'); { const r = rj(d, 'results.json'); r.cells.find((c) => c.id === 'main|a|empty|768').alt = 'b'; wj(d, 'results.json', r); }
expectFail("a cell's alt changed -> identity mismatch", d, /identity mismatch: alt is "b", expected "a"/);
d = clone('k-undef'); { const r = rj(d, 'results.json'); delete r.cells.find((c) => c.id === 'main|b|error|900').loaded; wj(d, 'results.json', r); }
expectFail('property deleted (loaded) -> "loaded is missing or not a boolean"', d, /loaded is missing or not a boolean/);
d = clone('k-undef2'); { const r = rj(d, 'results.json'); delete r.cells.find((c) => c.id === 'main|b|error|900').noHorizontalOverflow; wj(d, 'results.json', r); }
expectFail('property deleted (noHorizontalOverflow) -> fails', d, /noHorizontalOverflow is missing or not a boolean/);
d = clone('k-string'); { const r = rj(d, 'results.json'); r.cells.find((c) => c.id === 'main|b|error|900').loaded = 'true'; wj(d, 'results.json', r); }
expectFail('string "true" instead of boolean -> fails', d, /loaded is missing or not a boolean/);
d = clone('k-dupcell'); { const r = rj(d, 'results.json'); r.cells.push({ ...r.cells[0] }); wj(d, 'results.json', r); }
expectFail('duplicate cell result -> "duplicate result"', d, /duplicate result for main\|a\|default\|320/);
d = clone('k-extracell'); { const r = rj(d, 'results.json'); r.cells.push({ ...r.cells[0], id: 'main|z|default|320', alt: 'z' }); wj(d, 'results.json', r); }
expectFail('result for a cell outside the matrix -> "unexpected result"', d, /unexpected result for a cell not in the matrix: main\|z\|default\|320/);
{ const raw = rj(good, 'review.config.json'); const na = { ...raw, keyboard_simulation: { ...raw.keyboard_simulation, not_applicable: [{ state: 'default', reason: 'screen has no composer' }] } };
  const v = validateConfig(na); const cellsNA = buildMatrix(v.config);
  ok('keyboard_simulation.not_applicable with a reason removes those keyboard cells from the matrix', v.errors.length === 0 && !cellsNA.some((c) => c.kb) && buildMatrix(validateConfig(raw).config).some((c) => c.kb));
  ok('a package that needs a newer kit is refused with a clear message', validateConfig({ ...raw, kit_min_version: '99.0.0' }).errors.some((e) => /needs ui-review-kit 99\.0\.0 or newer/.test(e)));
  ok('kit_min_version at or below this kit is accepted; a malformed one is an error', validateConfig({ ...raw, kit_min_version: '0.2.0' }).errors.length === 0 && validateConfig({ ...raw, kit_min_version: 'new' }).errors.some((e) => /kit_min_version must look like/.test(e)));
  ok('not_applicable without a reason is a config error', validateConfig({ ...raw, keyboard_simulation: { ...raw.keyboard_simulation, not_applicable: [{ state: 'default' }] } }).errors.some((e) => /not_applicable\[0\]/.test(e)));
  d = clone('k-na'); wj(d, 'review.config.json', na);
  const naOut = run('validate.mjs', [d]); ok('validate prints the declared not-applicable keyboard state with its reason', /keyboard simulation declared NOT APPLICABLE for state 'default': screen has no composer/.test(naOut.out), naOut.out); }

console.log('\n   P2: review outcomes (cleared / changes_requested / rejected) and blockers');
const withReviews = (name, entries) => { const dd = clone(name); const L = rj(dd, 'FEEDBACK_LEDGER.json'); L.entries.push(...entries); wj(dd, 'FEEDBACK_LEDGER.json', L); return dd; };
const rv = (id, gate, by, outcome, at, extra = {}) => ({ id, type: 'review', gate, by, at, revision: 'r1', outcome, source: 'SELFTEST FIXTURE (temp dir only)', ...extra });
d = withReviews('o-noOutcome', [{ ...rv('R-1', 'second_agent', 'Codex', 'cleared', '2026-10-07T12:00:00Z'), outcome: undefined }]);
expectFail('review without outcome -> ledger invalid', d, /review needs "outcome" cleared \| changes_requested \| rejected/);
d = withReviews('o-badOutcome', [rv('R-1', 'second_agent', 'Codex', 'approved', '2026-10-07T12:00:00Z')]);
expectFail('review with unknown outcome -> ledger invalid', d, /review needs "outcome"/);
for (const outcome of ['changes_requested', 'rejected']) {
  d = withReviews('o-' + outcome, [rv('R-2', 'second_agent', 'Codex', outcome, '2026-10-07T12:00:00Z', { blockers: ['P1 interaction evidence', 'P2 outcome missing'] })]);
  const o = run('validate.mjs', [d]), os = run('validate.mjs', [d, '--strict-gates']);
  ok(`${outcome} review: gate printed "CHANGES REQUESTED (blocking)" with blockers, not as recorded/cleared, even without --strict-gates (exit 0)`, o.code === 0 && /Second-agent review\s+CHANGES REQUESTED \(blocking\): \w+ by Codex.*blockers: P1 interaction evidence; P2 outcome missing/.test(o.out) && /\*\*\* 1 human gate\(s\) have CHANGES REQUESTED/.test(o.out) && !/Second-agent review\s+recorded/.test(o.out), o.out);
  ok(`${outcome} review: --strict-gates exits 1`, os.code === 1, os.out);
}
d = withReviews('o-then-cleared', [rv('R-3', 'second_agent', 'Codex', 'changes_requested', '2026-10-07T12:00:00Z', { blockers: ['x'] }), rv('R-4', 'second_agent', 'Codex', 'cleared', '2026-10-07T13:00:00Z')]);
{ const o = run('validate.mjs', [d]); ok('a later cleared review supersedes an earlier changes_requested one', /Second-agent review\s+recorded in ledger: review R-4 by Codex, outcome cleared/.test(o.out), o.out); }
d = withReviews('o-cleared-then-blocked', [rv('R-5', 'second_agent', 'Codex', 'cleared', '2026-10-07T12:00:00Z'), rv('R-6', 'second_agent', 'Codex', 'rejected', '2026-10-07T13:00:00Z', { blockers: ['late finding'] })]);
{ const o = run('validate.mjs', [d, '--strict-gates']); ok('a later rejected review overrides an earlier cleared one (latest decides)', o.code === 1 && /CHANGES REQUESTED \(blocking\): rejected by Codex/.test(o.out), o.out); }
d = withReviews('o-old-revision', [{ ...rv('R-7', 'device_accessibility', 'Codex', 'cleared', '2026-10-07T12:00:00Z'), revision: 'r0' }]);
{ const o = run('validate.mjs', [d]); ok('a cleared review of an older revision does not satisfy the gate', /Real-device \/ accessibility review\s+pending/.test(o.out), o.out); }
d = withReviews('o-editor-blocks', [rv('R-8', 'second_agent', 'Your Agent Name', 'changes_requested', '2026-10-07T12:00:00Z', { blockers: ['x'] })]);
{ const o = run('validate.mjs', [d]); ok('a review by the editor is ignored (neither clears nor blocks)', /Second-agent review\s+pending/.test(o.out), o.out); }
d = withReviews('o-owner-approval-only', [{ id: 'A-1', type: 'approval', by: 'Owner', at: '2026-10-07T12:00:00Z', revision: 'r1', scope: { screen: 'main', state: 'default', revision: 'r1' }, source: 'SELFTEST FIXTURE' }]);
{ const o = run('validate.mjs', [d]); ok('owner approval fills only the visual gate; review gates stay pending', /Visual review by Owner\s+recorded in ledger/.test(o.out) && /Second-agent review\s+pending/.test(o.out), o.out); }

console.log('\n   human gates: recorded only when a ledger entry with source exists');
d = clone('g-recorded');
{ const L = rj(d, 'FEEDBACK_LEDGER.json'); L.entries.push(
  { id: 'T-1', type: 'approval', by: 'Owner', at: '2026-10-07T12:00:00Z', revision: 'r1', scope: { screen: 'main', state: 'default', revision: 'r1' }, source: 'SELFTEST FIXTURE (temp dir only)' },
  { id: 'T-2', type: 'review', gate: 'second_agent', outcome: 'cleared', by: 'Codex', at: '2026-10-07T12:00:00Z', revision: 'r1', source: 'SELFTEST FIXTURE (temp dir only)' },
  { id: 'T-3', type: 'review', gate: 'device_accessibility', outcome: 'cleared', by: 'Owner', at: '2026-10-07T12:00:00Z', revision: 'r1', source: 'SELFTEST FIXTURE (temp dir only)' }); wj(d, 'FEEDBACK_LEDGER.json', L); }
const gr = run('validate.mjs', [d, '--strict-gates']);
ok('with owner approval, second-agent review and device review recorded (fixtures): gates show "recorded in ledger", strict exits 0', gr.code === 0 && (gr.out.match(/recorded in ledger/g) || []).length === 3 && !/ pending/.test(gr.out), gr.out);
d = clone('g-self-review'); { const L = rj(d, 'FEEDBACK_LEDGER.json'); L.entries.push({ id: 'T-4', type: 'review', gate: 'second_agent', outcome: 'cleared', by: 'Your Agent Name', at: '2026-10-07T12:00:00Z', revision: 'r1', source: 'x' }); wj(d, 'FEEDBACK_LEDGER.json', L); }
const sr = run('validate.mjs', [d]); ok('the editor reviewing their own work does not satisfy the second-agent gate', sr.code === 0 && /Second-agent review\s+pending/.test(sr.out), sr.out);

console.log(`\nselftest: ${passed} passed, ${failures.length} failed`);
if (failures.length) { console.log('FAILED: ' + failures.join(' | ')); } else if (!flags.keep) fs.rmSync(tmp, { recursive: true, force: true });
if (flags.keep || failures.length) console.log(`kept temp dir: ${tmp}`);
process.exit(failures.length ? 1 : 0);
