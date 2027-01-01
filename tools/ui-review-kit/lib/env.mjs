// lib/env.mjs - resolve Chrome, Playwright and PORT without tying the kit to one agent's runtime.
// Order for every setting: environment variable -> kit.paths.json -> require('playwright') / PATH -> common fallbacks.
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { createRequire } from 'node:module';
import { KIT_ROOT, readJson } from './kit.mjs';

let pathsFile; // cached {file, values}
export function loadPathsFile() {
  if (pathsFile) return pathsFile;
  const candidates = [process.env.KIT_PATHS, path.join(process.cwd(), 'kit.paths.json'), path.join(KIT_ROOT, 'kit.paths.json')].filter(Boolean);
  for (const f of candidates) {
    if (!fs.existsSync(f)) continue;
    const j = readJson(f);
    if (j.ok) return (pathsFile = { file: f, values: j.value });
    throw new Error(`Cannot parse ${f}: ${j.error}`);
  }
  return (pathsFile = { file: null, values: {} });
}

/** Env var, then kit.paths.json. Returns {value, source} or null. */
export function setting(name) {
  if (process.env[name]) return { value: process.env[name], source: `env ${name}` };
  const p = loadPathsFile();
  if (p.values[name] !== undefined && p.values[name] !== '') return { value: p.values[name], source: `${p.file} ${name}` };
  return null;
}

export function resolvePort(fallback = 8899) {
  const s = setting('PORT');
  const n = s ? Number(s.value) : fallback;
  if (!Number.isInteger(n) || n < 0 || n > 65535) throw new Error(`PORT must be 0..65535 (got ${s?.value}, from ${s?.source})`);
  return n;
}

const CHROME_FALLBACKS = [
  '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  '/Applications/Chromium.app/Contents/MacOS/Chromium',
  '/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge',
  '/usr/bin/google-chrome', '/usr/bin/google-chrome-stable', '/usr/bin/chromium', '/usr/bin/chromium-browser',
];

/** Returns {path, source} or null. An explicitly configured path that does not exist is an error, not a silent fallback. */
export function resolveChrome() {
  const s = setting('CHROME_PATH');
  if (s) {
    if (!fs.existsSync(s.value)) throw new Error(`CHROME_PATH points to a missing file: ${s.value} (from ${s.source})`);
    return { path: s.value, source: s.source };
  }
  for (const dir of (process.env.PATH || '').split(path.delimiter)) {
    for (const n of ['google-chrome', 'chromium', 'chrome']) { const p = path.join(dir, n); if (dir && fs.existsSync(p)) return { path: p, source: 'PATH' }; }
  }
  for (const p of CHROME_FALLBACKS) if (fs.existsSync(p)) return { path: p, source: 'common location' };
  return null;
}

function packageRootOf(file) {
  let d = fs.statSync(file).isDirectory() ? file : path.dirname(file);
  for (let i = 0; i < 8; i++, d = path.dirname(d)) {
    const j = readJson(path.join(d, 'package.json'));
    if (j.ok && /^playwright(-core)?$/.test(j.value.name)) return { dir: d, version: j.value.version };
  }
  return { dir: null, version: 'unknown' };
}

/** Returns {module, version, dir, source} or null; `tried` is attached via resolvePlaywrightOrExplain. */
export function resolvePlaywright(extraBases = []) {
  const tried = [];
  const req = createRequire(import.meta.url);
  const attempt = (spec, source) => {
    tried.push(`${spec} (${source})`);
    try {
      const mod = req(spec);
      if (!mod?.chromium) return null;
      const where = path.isAbsolute(spec) ? spec : req.resolve(spec);
      const root = packageRootOf(where);
      return { module: mod, version: root.version, dir: root.dir, source };
    } catch { return null; }
  };
  const s = setting('PLAYWRIGHT_MODULE');
  if (s) {
    const r = attempt(path.resolve(s.value), s.source);
    if (!r) throw new Error(`PLAYWRIGHT_MODULE does not load as a Playwright module: ${s.value} (from ${s.source})`);
    return r;
  }
  for (const base of [KIT_ROOT, process.cwd(), ...extraBases]) {
    for (const name of ['playwright', 'playwright-core']) {
      try {
        const spec = createRequire(path.join(base, 'noop.js')).resolve(name);
        const r = attempt(spec, `require('${name}') from ${base}`);
        if (r) return r;
      } catch { tried.push(`${name} from ${base}: not resolvable`); }
    }
  }
  const fallbacks = [
    path.join(os.homedir(), '.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright'), // an agent runtime: one candidate among several
    '/opt/homebrew/lib/node_modules/playwright', '/usr/local/lib/node_modules/playwright', '/usr/lib/node_modules/playwright',
  ];
  for (const f of fallbacks) { if (fs.existsSync(f)) { const r = attempt(f, 'common location'); if (r) return r; } }
  resolvePlaywright.tried = tried;
  return null;
}

export const MISSING_PLAYWRIGHT = 'Playwright module not found. Set PLAYWRIGHT_MODULE=/abs/path/to/node_modules/playwright ' +
  '(or put "PLAYWRIGHT_MODULE" in kit.paths.json, or install playwright where require("playwright") resolves). ' +
  'Capture can still run without it via the Chrome CLI fallback if CHROME_PATH is set; check.mjs cannot.';
