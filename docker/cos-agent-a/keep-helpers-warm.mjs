// Build step: keep OpenClaw's helper threads alive between turns.
//
// OpenClaw 2026.9.6 stops two helpers about a minute after a turn, and the next turn waits 4 to 5 seconds while they
// start again. Both times are constants in its code, with no setting:
//   - Its cloud worker housekeeping runs every minute and closes the session transcript helper each time. CoS uses no
//     cloud workers, so once a day is enough.
//   - The agent database helper closes after a minute idle. 30 minutes is what OpenClaw gives its other database handles.
//
// The image pins OpenClaw by digest. Each line must be in exactly one top-level file of the name given, once, or the build
// stops. It does not look for copies elsewhere: after an OpenClaw update, measure again before changing or removing this.
import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";

export const CHANGES = [
  { file: /^server-worker-placement-startup-.*\.mjs$/, from: "const WORKER_PLACEMENT_RECONCILE_INTERVAL_MS = 6e4;",
    to: "const WORKER_PLACEMENT_RECONCILE_INTERVAL_MS = 864e5;" },
  { file: /^openclaw-agent-execution-.*\.mjs$/, from: "const IDLE_EXECUTION_MS = 6e4;", to: "const IDLE_EXECUTION_MS = 18e5;" },
];

export function apply(dist) {
  const names = fs.readdirSync(dist);
  // Check everything before writing anything.
  const planned = CHANGES.map(({ file, from, to }) => {
    const found = names.filter((name) => file.test(name)).map((name) => path.join(dist, name))
      .map((full) => ({ full, text: fs.readFileSync(full, "utf8") })).filter(({ text }) => text.includes(from));
    if (found.length !== 1 || found[0].text.split(from).length !== 2)
      throw new Error(`keep-helpers-warm: expected exactly one "${from}" in ${file}; OpenClaw has changed`);
    return { full: found[0].full, text: found[0].text.replace(from, to), to };
  });
  for (const { full, text } of planned) fs.writeFileSync(full, text);
  return planned.map(({ full, to }) => `${path.basename(full)}: ${to}`);
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href)
  for (const line of apply(process.argv[2] ?? "/app/dist")) console.log(`keep-helpers-warm: ${line}`);
