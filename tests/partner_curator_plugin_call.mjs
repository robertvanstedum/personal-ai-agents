// One call through Chief of Staff's plugin as OpenClaw loads it: its own registration, its hook, its tool, over HTTP.
// Reads the call on stdin, prints the tool's answer. For tests/test_partner_curator_save.py and tests/cos/test_business_mail.py.
import {readFileSync} from 'node:fs';
import {randomBytes} from 'node:crypto';

const c = JSON.parse(readFileSync(0, 'utf8'));
// Her runtime is one long-lived process, known to the scheduler by one id. Each test call here is the same runtime.
globalThis[Symbol.for('cos-bound/process-state/v1')] = Object.freeze({instance: c.instance, sealKey: randomBytes(32)});
const {default: plugin} = await import('../docker/cos-agent-a/plugins/cos-bound/index.mjs');
let factory, names, hook;
plugin.register({pluginConfig: c.config, logger: console, on: (event, run) => { if (event === 'before_tool_call') hook = run; },
  registerTool: (f, options) => { factory = f; names = options.names; }});
const ctx = {sessionKey: c.session, agentId: c.agent, runId: c.run, toolCallId: c.call, fsPolicy: {workspaceOnly: true}, workspaceDir: '/ws'};
const wanted = c.tool ?? 'cos_curator';
const tool = factory(ctx).find(t => t.name === wanted);
let out = {offered: Boolean(tool) && names.includes(wanted)};
if (tool && c.arguments) {
  const gate = await hook({toolName: wanted, params: c.arguments}, ctx);
  out = gate?.block ? {...out, blocked: gate.blockReason} : {...out, ...(await tool.execute(c.call, gate.params)).details};
}
process.stdout.write(JSON.stringify(out));
process.exit(0);
