// One tutor call through a partner's own plugin to a real listener, for tests/test_partner_tutor_end_to_end.py.
// Reads the call on stdin. Prints the host's answer, or the plugin's own refusal when nothing was sent.
import {readFileSync} from 'node:fs';

const c = JSON.parse(readFileSync(0, 'utf8'));
let answer = null;
const fetchImpl = async (url, options) => {
  const response = await fetch(url, options);
  if (String(url).includes('/tools/')) answer = await response.clone().json();
  return response;
};
const context = {sessionKey: c.session, agentId: c.agent, runId: c.run, toolCallId: c.call,
  fsPolicy: {workspaceOnly: true}, workspaceDir: '/ws/' + c.agent};
const common = {tutorEnabled: true, curatorEnabled: true, token: c.token, tokenFile: '/secure/token', agents: [c.agent], instance: c.instance, fetchImpl};
let tools, sealed;
if (c.seat === 'cos') {
  const {toolFactory, hook, endpointUrl} = await import('../docker/cos-agent-a/plugins/cos-bound/index.mjs');
  const {runSealer} = await import('../docker/cos-agent-a/plugins/cos-bound/shared.mjs');
  const sealer = runSealer(), endpoint = `http://127.0.0.1:${c.port}/internal/cos/v1`;
  tools = toolFactory({...common, endpoint, sealer})(context);
  sealed = hook({...common, sealer, url: endpointUrl(endpoint)})({toolName: c.tool, params: c.arguments}, context).params;
} else {
  const {toolFactory, runSealer} = await import('../services/mc_operations/plugins/minimoi-tools/index.mjs');
  const sealer = runSealer(), endpoint = `http://127.0.0.1:${c.port}/internal/mc/v1/tools`;
  tools = toolFactory({...common, endpoint, sealer, tools: [c.tool]})(context);
  sealed = sealer.seal(c.arguments, context);
}
const said = await tools.find(t => t.name === c.tool).execute(c.call, sealed);
process.stdout.write(JSON.stringify(answer ?? {data: {}, message: said.content[0].text, ...said.details, refused_by: 'plugin'}));
process.exit(0);
