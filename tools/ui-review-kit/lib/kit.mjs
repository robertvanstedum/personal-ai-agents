// lib/kit.mjs - shared helpers: config validation, state/viewport matrix, hashing, check rules.
// Used by bin/check.mjs, bin/capture.mjs and bin/validate.mjs so all three agree on the matrix.
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import { fileURLToPath } from 'node:url';

export const KIT_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
export const KIT_VERSION = JSON.parse(fs.readFileSync(path.join(KIT_ROOT, 'package.json'), 'utf8')).version;

export const REQUIRED_WIDTHS = [320, 390, 768, 900, 1440];
export const DEFAULT_HEIGHTS = { 320: 640, 390: 780, 768: 900, 900: 900, 1280: 800, 1440: 900 };
export const ID_RE = /^[a-z0-9][a-z0-9_-]*$/i;

/** What automation in this kit can NOT establish. Written verbatim into results.json. */
export const NOT_COVERED = [
  'Real touch input and real-device behaviour (headless Chromium with a resized viewport only)',
  'Safari / iOS / Firefox rendering and mobile browser chrome (address bar, safe areas)',
  'Screen reader behaviour; accessible-name check is a DOM heuristic, not an assistive-technology test',
  'Colour contrast and focus-indicator visibility judgement',
  'Visual quality, hierarchy, spacing and taste (needs the human visual review)',
  'Persistence, backend, authentication and delivery behaviour (static pages only)',
  'The real on-screen keyboard (only a shorter viewport is simulated)',
];

export const REQUIRED_FILES = ['review.config.json', 'REVISION.json', 'DESIGN.md', 'FEEDBACK_LEDGER.json',
  'results.json', 'LIMITATIONS.md', 'HANDOFF.md'];

export function readJson(file) {
  try { return { ok: true, value: JSON.parse(fs.readFileSync(file, 'utf8')) }; }
  catch (e) { return { ok: false, error: e.code === 'ENOENT' ? 'file not found' : e.message }; }
}

/** Minimal flag parser: positional args, `--flag`, `--key=value`. */
export function parseArgs(argv) {
  const out = { _: [], flags: {} };
  for (const a of argv) {
    if (a.startsWith('--')) { const [k, ...v] = a.slice(2).split('='); out.flags[k] = v.length ? v.join('=') : true; }
    else out._.push(a);
  }
  return out;
}

const isStr = (v) => typeof v === 'string' && v.trim() !== '';
const isObj = (v) => v && typeof v === 'object' && !Array.isArray(v);

/** Validate + normalise review.config.json. Returns {errors, config}. */
/** -1, 0, 1 for dotted numeric versions like 0.2.0. */
export function cmpVersion(a, b) {
  const x = String(a).split('.').map(Number), y = String(b).split('.').map(Number);
  for (let i = 0; i < 3; i += 1) { const d = (x[i] || 0) - (y[i] || 0); if (d) return d < 0 ? -1 : 1; }
  return 0;
}

export function validateConfig(raw) {
  const errors = [];
  if (!isObj(raw)) return { errors: ['review.config.json must be a JSON object'], config: null };
  const c = { raw };
  if (!isStr(raw.title)) errors.push('title is required (non-empty string)');
  if (raw.kit_min_version !== undefined) {
    if (!isStr(raw.kit_min_version) || !/^\d+\.\d+\.\d+$/.test(raw.kit_min_version)) errors.push('kit_min_version must look like 0.2.0');
    else if (cmpVersion(KIT_VERSION, raw.kit_min_version) < 0) errors.push(`this package needs ui-review-kit ${raw.kit_min_version} or newer; this kit is ${KIT_VERSION}. Update the kit from its canonical location (see README, Where this lives)`);
  }
  c.title = raw.title;
  c.entry = raw.entry ?? 'index.html';
  if (!isStr(c.entry) || c.entry.startsWith('/') || c.entry.includes('..')) errors.push('entry must be a relative path inside the package');

  c.pages = raw.pages ?? [{ id: 'main', label: 'Main' }];
  if (!Array.isArray(c.pages) || !c.pages.length) errors.push('pages must be a non-empty array');
  else c.pages.forEach((p, i) => {
    if (!isObj(p) || !ID_RE.test(p.id || '')) errors.push(`pages[${i}].id missing or invalid`);
    else if (p.url !== undefined && (!isStr(p.url) || p.url.startsWith('/') || p.url.includes('..'))) errors.push(`pages[${i}].url must be a relative path`);
  });
  const dup = (arr, what) => { const s = new Set(); for (const x of arr || []) { if (s.has(x?.id)) errors.push(`duplicate ${what} id '${x.id}'`); s.add(x?.id); } };
  dup(c.pages, 'page');

  c.alternatives = raw.alternatives;
  if (!Array.isArray(c.alternatives) || !c.alternatives.length) errors.push('alternatives must be a non-empty array of {id,label}');
  else c.alternatives.forEach((a, i) => { if (!isObj(a) || !ID_RE.test(a.id || '') || !isStr(a.label)) errors.push(`alternatives[${i}] needs id and label`); });
  dup(c.alternatives, 'alternative');

  c.states = raw.states;
  if (!Array.isArray(c.states) || !c.states.length) errors.push('states must be a non-empty array of {id,label}');
  else c.states.forEach((s, i) => {
    if (!isObj(s) || !ID_RE.test(s.id || '') || !isStr(s.label)) errors.push(`states[${i}] needs id and label`);
    else if (s.applies_to !== undefined) {
      const known = new Set((c.alternatives || []).map((a) => a?.id));
      if (!Array.isArray(s.applies_to) || !s.applies_to.length || s.applies_to.some((x) => !known.has(x))) errors.push(`states[${i}].applies_to must list known alternative ids`);
    }
  });
  dup(c.states, 'state');

  c.required_states = raw.required_states;
  const stateIds = new Set((Array.isArray(c.states) ? c.states : []).map((s) => s?.id));
  if (!Array.isArray(c.required_states) || !c.required_states.length) errors.push('required_states must be a non-empty array of state ids');
  else for (const id of c.required_states) if (!stateIds.has(id)) errors.push(`required state '${id}' is not defined in states`);

  c.widths = raw.widths ?? [...REQUIRED_WIDTHS];
  if (!Array.isArray(c.widths) || c.widths.some((w) => !Number.isInteger(w) || w < 200 || w > 4000)) errors.push('widths must be an array of integers (200..4000)');
  else {
    const missing = REQUIRED_WIDTHS.filter((w) => !c.widths.includes(w));
    if (missing.length) errors.push(`widths lacks mandatory baseline width(s): ${missing.join(', ')} (baseline is ${REQUIRED_WIDTHS.join('/')})`);
  }
  c.heights = isObj(raw.heights) ? raw.heights : {};

  const k = raw.keyboard_simulation ?? {};
  c.keyboard = { enabled: !!k.enabled, shrink_px: k.shrink_px ?? 300, applies_to_states: k.applies_to_states ?? [], widths: k.widths ?? [320, 390], not_applicable: k.not_applicable ?? [] };
  if (!Array.isArray(c.keyboard.not_applicable)) errors.push('keyboard_simulation.not_applicable must be an array of {state, reason}');
  else c.keyboard.not_applicable.forEach((n, i) => {
    if (!isObj(n) || !stateIds.has(n.state) || !isStr(n.reason)) errors.push(`keyboard_simulation.not_applicable[${i}] needs a defined state id and a non-empty reason`);
  });
  if (c.keyboard.enabled) {
    if (!Number.isInteger(c.keyboard.shrink_px) || c.keyboard.shrink_px < 50) errors.push('keyboard_simulation.shrink_px must be an integer >= 50');
    if (!Array.isArray(c.keyboard.applies_to_states) || !c.keyboard.applies_to_states.length) errors.push('keyboard_simulation.applies_to_states must list state ids when enabled');
    else for (const id of c.keyboard.applies_to_states) if (!stateIds.has(id)) errors.push(`keyboard_simulation state '${id}' is not defined in states`);
  }

  c.interactions = raw.interactions ?? null;
  if (c.interactions !== null && (!isStr(c.interactions) || !c.interactions.endsWith('.mjs') || c.interactions.includes('..') || c.interactions.startsWith('/'))) errors.push("interactions must be a relative '*.mjs' file name or omitted");

  const ch = raw.checks ?? {};
  c.checks = { min_touch_target_px: ch.min_touch_target_px ?? 44, require_accessible_names: ch.require_accessible_names ?? true,
    tab_order_probe: ch.tab_order_probe ?? true, long_text_state: ch.long_text_state ?? null };
  if (!Number.isInteger(c.checks.min_touch_target_px) || c.checks.min_touch_target_px < 0) errors.push('checks.min_touch_target_px must be a non-negative integer');
  if (c.checks.long_text_state !== null && !stateIds.has(c.checks.long_text_state)) errors.push(`checks.long_text_state '${c.checks.long_text_state}' is not a defined state`);
  c.capture = { full_page: raw.capture?.full_page ?? true };
  c.tokens = raw.tokens;
  return { errors, config: c, valid: errors.length === 0 };
}

/** Tokens provenance: source + (version or hash) + deliberate_departures array. */
export function validateTokens(tokens) {
  const e = [];
  if (!isObj(tokens)) return ['tokens provenance missing: review.config.json needs a "tokens" object'];
  if (!isStr(tokens.source)) e.push('tokens.source is required (where the shared tokens came from)');
  if (!isStr(tokens.version) && !isStr(tokens.hash)) e.push('tokens.version or tokens.hash is required');
  if (!Array.isArray(tokens.deliberate_departures)) e.push('tokens.deliberate_departures must be an array (use [] if none)');
  else tokens.deliberate_departures.forEach((d, i) => {
    if (!(isStr(d) || (isObj(d) && isStr(d.what) && isStr(d.reason)))) e.push(`tokens.deliberate_departures[${i}] must be a string or {what, reason}`);
  });
  return e;
}

export function heightFor(config, width) { return config.heights[width] ?? DEFAULT_HEIGHTS[width] ?? 900; }

/** All cells of the matrix. Filter keys: page, alt, state, width (numbers/strings). */
export function buildMatrix(config, filter = {}) {
  const cells = [];
  const prefix = config.pages.length > 1;
  for (const page of config.pages) for (const alt of config.alternatives) for (const state of config.states) {
    if (state.applies_to && !state.applies_to.includes(alt.id)) continue;
    for (const width of config.widths) {
      const variants = [false];
      const kbNA = config.keyboard.not_applicable.some((n) => n.state === state.id);
      if (config.keyboard.enabled && !kbNA && config.keyboard.applies_to_states.includes(state.id) && config.keyboard.widths.includes(width)) variants.push(true);
      for (const kb of variants) {
        const cell = { page: page.id, alt: alt.id, state: state.id, width, kb, height: heightFor(config, width) - (kb ? config.keyboard.shrink_px : 0),
          entry: page.url || config.entry };
        cell.id = `${page.id}|${alt.id}|${state.id}|${width}${kb ? '|kb' : ''}`;
        cell.file = `${prefix ? page.id + '-' : ''}${alt.id}-${state.id}-${width}${kb ? '-kb' : ''}.png`;
        cells.push(cell);
      }
    }
  }
  return cells.filter((c) => (!filter.page || c.page === filter.page) && (!filter.alt || c.alt === filter.alt)
    && (!filter.state || c.state === filter.state) && (!filter.width || c.width === +filter.width));
}

/** Entry URL (relative to package root) for a cell, loaded with ?alt=&state=&bare=1. */
export function cellUrl(cell) {
  const sep = cell.entry.includes('?') ? '&' : '?';
  return `${cell.entry}${sep}alt=${encodeURIComponent(cell.alt)}&state=${encodeURIComponent(cell.state)}&bare=1`;
}

/** The required automated checks, evaluated from recorded cell data (so hand-edited "pass" flags do not count). */
export function cellFailures(cell, config) {
  const f = [];
  const bool = (name) => { if (typeof cell[name] !== 'boolean') { f.push(`${name} is missing or not a boolean`); return false; } return true; };
  if (bool('loaded') && !cell.loaded) f.push('page did not load');
  if (!Array.isArray(cell.pageErrors)) f.push('pageErrors missing'); else if (cell.pageErrors.length) f.push(`${cell.pageErrors.length} page error(s): ${cell.pageErrors[0]}`);
  if (!Array.isArray(cell.failedRequests)) f.push('failedRequests missing'); else if (cell.failedRequests.length) f.push(`${cell.failedRequests.length} failed request(s): ${cell.failedRequests[0]}`);
  if (bool('noHorizontalOverflow') && !cell.noHorizontalOverflow) f.push('horizontal overflow');
  if (cell.width <= 768 && config.checks.min_touch_target_px > 0) {
    if (!Array.isArray(cell.smallTouchTargets)) f.push('smallTouchTargets missing');
    else if (cell.smallTouchTargets.length) f.push(`${cell.smallTouchTargets.length} touch target(s) under ${config.checks.min_touch_target_px}px (first: ${cell.smallTouchTargets[0].selector})`);
  }
  if (config.checks.require_accessible_names) {
    if (!Array.isArray(cell.missingAccessibleNames)) f.push('missingAccessibleNames missing');
    else if (cell.missingAccessibleNames.length) f.push(`${cell.missingAccessibleNames.length} control(s) without accessible name (first: ${cell.missingAccessibleNames[0].selector})`);
  }
  if (config.checks.tab_order_probe) {
    const t = cell.tabProbe;
    if (!t || typeof t !== 'object') f.push('tabProbe missing');
    else {
      if (typeof t.reachable !== 'boolean' || typeof t.trapped !== 'boolean') f.push('tabProbe.reachable/trapped missing or not boolean');
      else { if (!t.reachable) f.push(`keyboard: ${(t.unreachable || []).length} control(s) not reachable by Tab`); if (t.trapped) f.push('keyboard trap detected'); }
    }
  }
  if (cell.kb === true) {
    if (typeof cell.inputVisible !== 'boolean') f.push('keyboard-simulated cell has no typed inputVisible result (missing, or no text field to test: declare keyboard_simulation.not_applicable with a reason if intended)');
    else if (!cell.inputVisible) f.push('focused input not visible in the shortened (keyboard-simulated) viewport');
  }
  return f;
}

/** The recorded cell must be the expected matrix cell (page, alt, state, width, kb); the id string alone is not trusted. */
export function cellIdentityErrors(got, exp) {
  const bad = [];
  for (const k of ['page', 'alt', 'state', 'width', 'kb']) if (got[k] !== exp[k]) bad.push(`${k} is ${JSON.stringify(got[k])}, expected ${JSON.stringify(exp[k])}`);
  return bad;
}

/** Expected interaction results, recomputed from the package's interactions module and the config (default widths = all config widths). */
export function expectedInteractions(list, config) {
  const out = [], dupes = [], seen = new Set();
  for (const it of list) {
    const state = it.state || config.states.find((s) => s.id === 'default')?.id || config.states[0].id;
    for (const alt of config.alternatives) {
      if (it.alts && !it.alts.includes(alt.id)) continue;
      for (const width of (it.widths || config.widths)) {
        const id = `${it.name}|${alt.id}|${width}`;
        if (seen.has(id)) dupes.push(id); seen.add(id);
        out.push({ id, name: it.name, alt: alt.id, width, state });
      }
    }
  }
  return { expected: out, dupes };
}

const HASH_SKIP_FILES = new Set(['results.json', 'REVISION.json', 'FEEDBACK_LEDGER.json']);
/** Hash of the files that define what is rendered (not notes, ledger, results or screenshots). */
export function sourceHash(pkgDir) {
  const h = crypto.createHash('sha256');
  const walk = (dir, rel) => {
    for (const name of fs.readdirSync(dir).sort()) {
      if (name.startsWith('.') || name === 'node_modules' || (rel === '' && name === 'screens')) continue;
      const full = path.join(dir, name), r = rel ? `${rel}/${name}` : name;
      const st = fs.statSync(full);
      if (st.isDirectory()) walk(full, r);
      else if (!HASH_SKIP_FILES.has(r) && !name.endsWith('.md')) { h.update(r + '\0'); h.update(fs.readFileSync(full)); h.update('\0'); }
    }
  };
  walk(pkgDir, '');
  return h.digest('hex').slice(0, 16);
}

export function readPngSize(file) {
  const b = fs.readFileSync(file);
  if (b.length < 24 || b.readUInt32BE(0) !== 0x89504e47 || b.toString('ascii', 12, 16) !== 'IHDR') return null;
  return { width: b.readUInt32BE(16), height: b.readUInt32BE(20), bytes: b.length };
}

export function loadPackage(pkgDir) {
  const cfg = readJson(path.join(pkgDir, 'review.config.json'));
  if (!cfg.ok) return { error: `review.config.json: ${cfg.error}` };
  const v = validateConfig(cfg.value);
  return { raw: cfg.value, config: v.config, errors: v.errors };
}
