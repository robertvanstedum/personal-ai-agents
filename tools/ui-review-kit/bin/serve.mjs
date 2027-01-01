#!/usr/bin/env node
// bin/serve.mjs - serve a package folder (at /pkg/) and the kit viewer (at /viewer/) on 127.0.0.1.
// Usage: node bin/serve.mjs <packageDir> [--port=N]      PORT env / kit.paths.json also work; default 8899. Ctrl+C stops it.
import path from 'node:path';
import fs from 'node:fs';
import { KIT_ROOT, parseArgs } from '../lib/kit.mjs';
import { resolvePort } from '../lib/env.mjs';
import { createServer, listen } from '../lib/static.mjs';

const { _: pos, flags } = parseArgs(process.argv.slice(2));
const pkgDir = path.resolve(pos[0] || '.');
if (!fs.existsSync(pkgDir) || !fs.statSync(pkgDir).isDirectory()) { console.error(`Not a directory: ${pkgDir}`); process.exit(2); }
try {
  const port = flags.port !== undefined ? Number(flags.port) : resolvePort(8899);
  const s = await listen(createServer({ '/pkg': pkgDir, '/viewer': path.join(KIT_ROOT, 'viewer') }), port);
  console.log(`Serving package ${pkgDir}`);
  console.log(`Review viewer : ${s.origin}/viewer/index.html?pkg=/pkg/`);
  console.log(`Package page  : ${s.origin}/pkg/`);
  console.log('Bound to 127.0.0.1 only. Ctrl+C to stop.');
} catch (e) { console.error(e.message); process.exit(2); }
