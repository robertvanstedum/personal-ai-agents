#!/usr/bin/env node
// bin/run.mjs - convenience: check, then capture, then validate, in one command (the non-interactive part of the workflow).
// Usage: node bin/run.mjs <packageDir> [--strict-gates]      Exit code is validate's. Use bin/serve.mjs separately to look at the viewer.
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { parseArgs } from '../lib/kit.mjs';

const here = path.dirname(fileURLToPath(import.meta.url));
const { _: pos, flags } = parseArgs(process.argv.slice(2));
const pkg = path.resolve(pos[0] || '.');
const step = (name, extra = []) => { console.log(`\n--- ${name} ---`); return spawnSync(process.execPath, [path.join(here, `${name}.mjs`), pkg, ...extra], { stdio: 'inherit' }).status; };
step('check');     // failures are recorded in results.json; keep going so screenshots exist for inspection
step('capture');
process.exit(step('validate', flags['strict-gates'] ? ['--strict-gates'] : []));
