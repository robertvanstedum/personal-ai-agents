import {test} from 'node:test';
import {mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync} from 'node:fs';
import {tmpdir} from 'node:os';
import assert from 'node:assert/strict';
import plugin, {toolFactory, hook, endpointUrl, workshopGate} from '../../docker/cos-agent-a/plugins/cos-bound/index.mjs';
import {runSealer, reviewFirst, writesSkillFolder} from '../../docker/cos-agent-a/plugins/cos-bound/shared.mjs';

const TOKEN = 't'.repeat(40);
const RUN = 'chatcmpl_00000001-0000-0000-0000-000000000000';
const SESSION = 'agent:cos-agent-a:openai-user:cos-confer:' + '0'.repeat(32);
const ENDPOINT = 'http://cos-scheduler:8771/internal/cos/v1';

function fakeFetch(answer = {status: 'done', code: 'ok', message: 'Done.', data: {}}) {
  const calls = [];
  const f = async (url, options) => {
    calls.push({url, options, body: JSON.parse(options.body)});
    const payload = url.endsWith('/instance') ? {status: 'recorded'} : answer;
    return new Response(JSON.stringify(payload), {status: 200, headers: {'content-type': 'application/json'}});
  };
  f.calls = calls;
  return f;
}

function rig({tutorEnabled = false, outputEnabled = false, agent = 'cos-agent-a', accept = ['cos-agent-a'], ctx = {}} = {}) {
  const sealer = runSealer(Buffer.alloc(32, 7));
  const fetchImpl = fakeFetch();
  const create = toolFactory({tutorEnabled, outputEnabled, endpoint: ENDPOINT, token: TOKEN, tokenFile: '/run/secrets/cos-bound/token',
    agents: ['cos-agent-a', 'cos-meeting'], acceptCredentialReadableBy: accept, sealer, instance: 'a'.repeat(32), fetchImpl});
  const h = hook({sealer, agents: ['cos-agent-a', 'cos-meeting'], url: endpointUrl(ENDPOINT), token: TOKEN,
                  instance: 'a'.repeat(32), fetchImpl});
  const context = {sessionKey: SESSION.replace('cos-agent-a', agent), agentId: agent, ...ctx};
  return {tools: create(context), h, context, fetchImpl};
}

test('a sealed call reaches the listener with host identity only', async () => {
  const {tools, h, context, fetchImpl} = rig();
  const sealed = h({toolName: 'cos_actions', params: {operation: 'open', title: 'Deck'}},
                   {...context, runId: RUN, toolCallId: 'call-1'});
  const out = await tools[0].execute('call-1', sealed.params);
  assert.equal(out.details.status, 'done');
  const sent = fetchImpl.calls.find(c => c.url.endsWith('/tools/cos_actions'));
  assert.deepEqual(sent.body, {arguments: {operation: 'open', title: 'Deck'}});
  assert.equal(sent.options.headers['X-CoS-Run'], RUN);
  assert.equal(sent.options.headers['X-CoS-Tool-Call'], 'call-1');
  assert.equal(sent.options.headers['X-CoS-Session'], SESSION);
});

test('an unsealed, forged or replayed-for-another-call seal sends nothing', async () => {
  const {tools, h, context, fetchImpl} = rig();
  assert.equal((await tools[0].execute('call-1', {operation: 'list'})).details.code, 'run_identity_missing');
  const forged = {operation: 'list', __minimoi_run: {run: RUN, call: 'call-1', mac: 'x'.repeat(43)}};
  assert.equal((await tools[0].execute('call-1', forged)).details.code, 'run_identity_missing');
  const sealed = h({toolName: 'cos_actions', params: {operation: 'list'}}, {...context, runId: RUN, toolCallId: 'call-1'});
  assert.equal((await tools[0].execute('call-2', sealed.params)).details.code, 'run_identity_missing');
  assert.equal(fetchImpl.calls.filter(c => c.url.includes('/tools/')).length, 0);
});

test('the hook blocks cos_actions without a complete identity or for another agent', () => {
  const {h, context} = rig();
  assert.equal(h({toolName: 'cos_actions', params: {}}, {...context, toolCallId: 'c'}).block, true);
  assert.equal(h({toolName: 'cos_actions', params: {}}, {...context, agentId: 'mc-chat', runId: RUN, toolCallId: 'c'}).block, true);
});

test('native write and exec are logged and not blocked', async () => {
  const {h, context, fetchImpl} = rig();
  assert.equal(h({toolName: 'exec', params: {command: 'python3 make_deck.py'}}, {...context, runId: RUN, toolCallId: 'n1'}), undefined);
  assert.equal(h({toolName: 'write', params: {path: '/minimoi/outbox/deck.pptx'}}, {...context, runId: RUN, toolCallId: 'n2'}), undefined);
  assert.equal(h({toolName: 'read', params: {path: '/x'}}, {...context, runId: RUN, toolCallId: 'n3'}), undefined);
  await new Promise(r => setTimeout(r, 10));
  const logged = fetchImpl.calls.filter(c => c.url.endsWith('/native')).map(c => c.body);
  assert.deepEqual(logged, [{tool: 'exec', target: 'python3 make_deck.py'}, {tool: 'write', target: '/minimoi/outbox/deck.pptx'}]);
});

test('a failing native log never blocks the call', () => {
  const sealer = runSealer(Buffer.alloc(32, 7));
  const h = hook({sealer, agents: ['cos-agent-a'], url: endpointUrl(ENDPOINT), token: TOKEN,
                  fetchImpl: async () => { throw new Error('down'); }});
  assert.equal(h({toolName: 'exec', params: {command: 'ls'}}, {agentId: 'cos-agent-a', sessionKey: SESSION, runId: RUN, toolCallId: 'n'}), undefined);
});

test('cos-meeting gets tools only when workspace-only with the credential outside the workspace', () => {
  assert.equal(rig({agent: 'cos-meeting', accept: []}).tools, null);
  assert.equal(rig({agent: 'cos-meeting', accept: [], ctx: {fsPolicy: {workspaceOnly: true}, workspaceDir: '/run/secrets'}}).tools, null);
  assert.equal(rig({agent: 'cos-meeting', accept: [], ctx: {fsPolicy: {workspaceOnly: true}, workspaceDir: '/home/node/cos-meeting'}}).tools.length, 3);   // cos_actions, cos_tasks, cos_vault
  assert.equal(rig({agent: 'cos-agent-a', accept: []}).tools, null);    // owner exposure must be accepted explicitly
});

test('endpoint is internal only', () => {
  assert.throws(() => endpointUrl('https://evil.example/internal/cos/v1'));
  assert.throws(() => endpointUrl('http://cos-scheduler:8771/internal/cos-actions/v1'));
  assert.ok(endpointUrl('http://127.0.0.1:8771/internal/cos/v1'));
});

test('the instance is announced at registration, retried, and stops on a refusal (review M3)', async () => {
  const {default: plugin} = await import('../../docker/cos-agent-a/plugins/cos-bound/index.mjs');
  const {announcer} = await import('../../docker/cos-agent-a/plugins/cos-bound/index.mjs');
  const statuses = [503, 200];
  const calls = [];
  const fetchImpl = async (url) => { calls.push(url); return new Response('{}', {status: statuses.shift() ?? 200}); };
  const timers = [];
  const a = announcer({url: endpointUrl(ENDPOINT), token: TOKEN, instance: 'c'.repeat(32), fetchImpl,
                       schedule: (fn) => { timers.push(fn); return null; }});
  a.start(); a.start();                         // started once
  await new Promise(r => setTimeout(r, 5));
  assert.equal(calls.length, 1);
  timers.shift()();                             // the retry
  await new Promise(r => setTimeout(r, 5));
  assert.equal(calls.length, 2);
  assert.equal(await a(), true);                // recorded: later calls reuse it
  assert.equal(calls.length, 2);
  const retries = [];
  let refusals = 0;
  const refused = announcer({url: endpointUrl(ENDPOINT), token: TOKEN, instance: 'd'.repeat(32),
                             fetchImpl: async () => { refusals++; return new Response('{}', {status: 409}); },
                             schedule: (fn) => { retries.push(fn); return null; }});
  refused.start();
  await new Promise(r => setTimeout(r, 5));
  assert.equal(refusals, 1);
  assert.equal(retries.length, 0);              // a 4xx refusal is terminal: no retry is scheduled
  assert.ok(plugin.register);
});

test('meeting entries: cos-meeting may use only bound actions and search; cos-closed nothing (review S2/S3)', () => {
  const {h, context} = rig({agent: 'cos-meeting', accept: []});
  const ctx = {...context, runId: RUN, toolCallId: 'm1'};
  assert.equal(h({toolName: 'browser', params: {}}, ctx).block, true);
  assert.equal(h({toolName: 'exec', params: {command: 'ls'}}, ctx).block, true);
  assert.equal(h({toolName: 'web_search', params: {q: 'x'}}, ctx), undefined);
  assert.ok(h({toolName: 'cos_actions', params: {operation: 'list'}}, ctx).params);
  const closed = {sessionKey: SESSION.replace('cos-agent-a', 'cos-closed'), agentId: 'cos-closed', runId: RUN, toolCallId: 'c1'};
  assert.equal(h({toolName: 'web_search', params: {}}, closed).block, true);
  assert.equal(h({toolName: 'cos_actions', params: {}}, closed).block, true);
  const owner = {...context, agentId: 'cos-agent-a', runId: RUN, toolCallId: 'o1'};
  assert.equal(h({toolName: 'browser', params: {}}, owner), undefined);          // owner keeps its tools (Q1)
});

// The ChatGPT route: arguments stay clean under a strict schema, and code mode's long nested ids still bind.
import {servedHook, traceIdOf} from '../../docker/cos-agent-a/plugins/cos-bound/index.mjs';
import {runBoundSealer, backendCallId, SEAL} from '../../docker/cos-agent-a/plugins/cos-bound/shared.mjs';

const NESTED = 'tool_search_code:' + 'c'.repeat(37) + '_' + 'f'.repeat(53) + ':cos_github_issues:1234567890123';
const CTX = {runId: RUN, toolCallId: NESTED, agentId: 'cos-agent-a', sessionKey: SESSION, toolName: 'cos_actions'};

test('a bound seal adds nothing to the arguments, opens once, and refuses a replay or changed arguments', () => {
  assert.ok(NESTED.length > 128);
  const sealer = runBoundSealer(), args = {action: 'note'};
  const clean = sealer.seal(args, CTX);
  assert.deepEqual(clean, args);
  assert.ok(!Object.hasOwn(clean, SEAL));
  assert.equal(sealer.open(args, CTX).run, RUN);
  assert.equal(sealer.open(args, CTX), null);
  assert.equal(sealer.seal(args, CTX), null);
  const other = runBoundSealer();
  other.seal(args, CTX);
  assert.equal(other.open({action: 'changed'}, CTX), null);
});

test('a refused seal names its reason and shows no arguments or id', () => {
  const seen = [], sealer = runBoundSealer({onRefuse: d => seen.push(d)});
  assert.equal(sealer.seal({a: 'SECRET'}, {...CTX, toolCallId: 'bad|id'}), null);
  assert.equal(seen[0].reason, 'call_id_invalid');
  assert.ok(!JSON.stringify(seen).includes('SECRET') && !JSON.stringify(seen).includes(RUN));
});

test('the listener gets a stable id within its own limit', () => {
  assert.match(backendCallId(NESTED), /^sha256:[0-9a-f]{64}$/);
  assert.equal(backendCallId(NESTED), backendCallId(NESTED));
  assert.equal(backendCallId('call_1'), 'call_1');
});

test('the served report names the completed call of this exact run, taking the agent from the session key', () => {
  const calls = [];
  const fetchImpl = async (url, options) => { calls.push({url: String(url), options}); return {body: null}; };
  const report = servedHook({agents: ['cos-agent-a'], url: new URL(ENDPOINT), token: TOKEN, fetchImpl});
  const ctx = {sessionKey: SESSION, runId: RUN};                        // the runtime's real context: no agentId
  const event = {outcome: 'completed', provider: 'openai', model: 'gpt-6-astra', api: 'openai-chatgpt-responses', callId: 'x', transport: 'ws'};
  report(event, ctx);
  assert.equal(calls.length, 1);
  assert.ok(calls[0].url.endsWith('/served'));
  assert.deepEqual(JSON.parse(calls[0].options.body), {provider: 'openai', model: 'gpt-6-astra', api: 'openai-chatgpt-responses'});
  assert.equal(calls[0].options.headers['X-CoS-Agent'], 'cos-agent-a');
  assert.equal(calls[0].options.headers['X-CoS-Run'], RUN);
  report({...event, outcome: 'error'}, ctx);
  report({...event, model: 'bad model'}, ctx);
  report(event, {...ctx, runId: 'nope'});
  report(event, {...ctx, sessionKey: 'agent:someone-else:openai-user:x'});
  report(event, {runId: RUN});
  assert.equal(calls.length, 1);
});

test('a tool answer gives its data in details too, because code mode reads only those', async () => {
  const data = {task_id: 'TK-1', state: 'completed'};
  const f = fakeFetch({status: 'done', code: 'ok', message: 'Read.', data});
  const sealer = runSealer();
  const created = toolFactory({endpoint: ENDPOINT, token: TOKEN, tokenFile: '/private/token', agents: ['cos-agent-a'], acceptCredentialReadableBy: ['cos-agent-a'],
    sealer, instance: 'a'.repeat(32), fetchImpl: f});
  const tools = created({sessionKey: SESSION, agentId: 'cos-agent-a', workspaceDir: '/ws'});
  const params = sealer.seal({operation: 'status', task_id: 'TK-1'}, {runId: RUN, toolCallId: 'call-1', agentId: 'cos-agent-a', sessionKey: SESSION});
  const out = await tools.find(t => t.name === 'cos_tasks').execute('call-1', params);
  assert.deepEqual(out.details, {message: 'Read.', status: 'done', code: 'ok', data});
  assert.ok(out.content[0].text.includes('completed'));
});

test('a refusal reaches details with its explanation, only the listener words and not the JSON', async () => {
  const f = fakeFetch({status: 'refused', code: 'task_not_found', message: 'No such task. Nothing changed.', data: {}});
  const sealer = runSealer();
  const created = toolFactory({endpoint: ENDPOINT, token: TOKEN, tokenFile: '/private/token', agents: ['cos-agent-a'], acceptCredentialReadableBy: ['cos-agent-a'],
    sealer, instance: 'a'.repeat(32), fetchImpl: f});
  const tool = created({sessionKey: SESSION, agentId: 'cos-agent-a', workspaceDir: '/ws'}).find(t => t.name === 'cos_tasks');
  const params = sealer.seal({operation: 'status', task_id: 'TK-1'}, {runId: RUN, toolCallId: 'call-1', agentId: 'cos-agent-a', sessionKey: SESSION});
  const out = await tool.execute('call-1', params);
  assert.deepEqual(out.details, {message: 'No such task. Nothing changed.', status: 'refused', code: 'task_not_found', data: {}});
  const own = await tool.execute('call-2', {operation: 'status'});                 // never sealed: the plugin refuses it itself
  assert.equal(own.details.code, 'run_identity_missing');
  assert.match(own.details.message, /nothing was sent/);
});

test('an answer failing the existing checks is still unknown and adds none of its words', async () => {
  const f = fakeFetch({status: 'done', code: 'x', message: 'SERVER WORDS', data: {}, extra: 1});
  const sealer = runSealer();
  const created = toolFactory({endpoint: ENDPOINT, token: TOKEN, tokenFile: '/private/token', agents: ['cos-agent-a'], acceptCredentialReadableBy: ['cos-agent-a'],
    sealer, instance: 'a'.repeat(32), fetchImpl: f});
  const tool = created({sessionKey: SESSION, agentId: 'cos-agent-a', workspaceDir: '/ws'}).find(t => t.name === 'cos_tasks');
  const params = sealer.seal({operation: 'status', task_id: 'TK-1'}, {runId: RUN, toolCallId: 'call-3', agentId: 'cos-agent-a', sessionKey: SESSION});
  const out = await tool.execute('call-3', params);
  assert.equal(out.details.status, 'unknown');
  assert.ok(!JSON.stringify(out).includes('SERVER WORDS'));
});

test('skills: the conversation agent may list, view and draft; a change, a publish or a discard is refused, and meetings get nothing', () => {
  const {h, context} = rig();
  const call = (params, toolName = 'skill_workshop', agentId = 'cos-agent-a') => h({toolName, params}, {...context, agentId, runId: 'review-1', toolCallId: 'c'});
  for (const action of ['list', 'view', 'draft']) assert.equal(call({action, name: 'x'}), undefined);
  for (const action of ['create', 'patch', 'write_file', 'remove_file', 'archive', 'restore', 'discard', 'Draft', 'new', undefined]) {
    assert.equal(call({action, name: 'x'}).block, true);
    assert.match(call({action, name: 'x'}).blockReason, /action=draft/);
  }
  assert.equal(call(undefined).block, true);
  for (const action of ['list', 'create', 'draft']) assert.equal(call({action}, 'skill_library').block, true);
  for (const agentId of ['cos-meeting', 'cos-closed']) assert.equal(call({action: 'draft', name: 'x'}, 'skill_workshop', agentId).block, true);
  assert.equal(workshopGate({toolName: 'read', params: {action: 'create'}}), undefined);
});

test('the skill gate is there without the credential, and with this plugin switched off', () => {
  for (const pluginConfig of [{enabled: false}, {enabled: true, endpoint: ENDPOINT, tokenFile: '/nonexistent/token'}]) {
    const hooks = [];
    plugin.register({pluginConfig, on: (name, handler) => hooks.push([name, handler]), registerTool: () => assert.fail('registered'), logger: {warn: () => {}}});
    assert.deepEqual(hooks.map(([name]) => name), ['before_tool_call']);
    const gate = (toolName, params, ctx = {agentId: 'cos-agent-a', sessionKey: SESSION, runId: RUN}) => hooks[0][1]({toolName, params}, ctx);
    assert.equal(gate('skill_workshop', {action: 'create'}).block, true);
    assert.equal(gate('write', {path: 'skills/x/SKILL.md'}).block, true);
    for (const [name, params] of [['skill_workshop', {action: 'draft'}], ['exec', {command: 'ls'}]]) assert.equal(gate(name, params), undefined);
    for (const name of ['exec', 'wait', 'read']) assert.match(gate(name, {}, reviewOf('cos-agent-a')).blockReason, /background review/);     // a review is held here too
    assert.equal(gate('skill_workshop', {action: 'draft'}, reviewOf('cos-agent-a')), undefined);
  }
});

// specs/mm13-path2.md section 21: the plugin as it registers itself, with the depth-proof rules her image shares with MC's.
const PRIVATE = 'PRIVATE-WORDS';
const reviewOf = agentId => ({agentId, runId: 'skill-workshop-review:55555555-3333-4333-8333-333333333333', toolCallId: 'r1',
  // The digest is written out (sha256 of the run's name, first 16 digits), so the test does not repeat the module's own sum.
  sessionKey: `agent:${agentId}:internal-session-effects:skill-workshop-review_55555555-3333-4333-8333-33-63c4de9a480fba0c`});
/** Runs fn and gives back what it wrote with console.warn. */
function warned(fn) {
  const lines = [], real = console.warn;
  console.warn = (...a) => lines.push(a.join(' '));
  try { fn(); } finally { console.warn = real; }
  return lines;
}
test('a refusal is one line with names only: tool, skill action, rule, review; never an argument, an id or a session', () => {
  const h = hook({sealer: runSealer(Buffer.alloc(32, 7)), agents: ['cos-agent-a', 'cos-meeting'], url: endpointUrl(ENDPOINT), token: TOKEN, fetchImpl: fakeFetch()});
  const ctx = {agentId: 'cos-agent-a', sessionKey: SESSION, runId: RUN, toolCallId: 'call-secret'};
  const params = {action: 'create', name: PRIVATE, content: PRIVATE, command: PRIVATE};
  const cases = [
    [{toolName: 'skill_workshop', params}, ctx, '{"tool":"skill_workshop","action":"create","rule":"skill_gate","review":false}'],
    [{toolName: 'skill_workshop', params}, {...ctx, runId: 'skill-workshop-review:x'}, '{"tool":"skill_workshop","action":"create","rule":"skill_gate","review":true}'],
    [{toolName: 'skill_library', params: {action: 'share'}}, ctx, '{"tool":"skill_library","action":"share","rule":"skill_gate","review":false}'],
    [{toolName: 'skill_workshop', params: {action: PRIVATE}}, ctx, '{"tool":"skill_workshop","action":"other","rule":"skill_gate","review":false}'],
    [{toolName: 'skill_workshop'}, ctx, '{"tool":"skill_workshop","action":"none","rule":"skill_gate","review":false}'],
    [{toolName: 'exec', params}, {...ctx, agentId: 'cos-meeting'}, '{"tool":"exec","rule":"meeting_tools","review":false}'],
    [{toolName: 'cos_actions', params}, {...ctx, agentId: 'main'}, '{"tool":"cos_actions","rule":"agent_not_allowed","review":false}'],
    [{toolName: 'cos_actions', params}, {...ctx, runId: 'run-1'}, '{"tool":"cos_actions","rule":"turn_not_confirmed","review":false}'],
  ];
  for (const [event, c, line] of cases) assert.deepEqual(warned(() => assert.equal(h(event, c).block, true)), ['cos-bound: tool call refused ' + line]);
  assert.deepEqual(warned(() => { h({toolName: 'exec', params}, ctx); h({toolName: 'skill_workshop', params: {...params, action: 'draft'}}, ctx); }), []);
});

// The same cases in tests/mc_tools/test_minimoi_tools_plugin.mjs: the partners share one rule.
const W = '/home/node/.openclaw/workspace-x';
const patch = (...lines) => ({input: ['*** Begin Patch', ...lines, '*** End Patch'].join('\n')});
const INTO_SKILLS = [
  `${W}/skills/probe/SKILL.md`, 'skills/probe/SKILL.md', './skills/probe/SKILL.md', 'notes/../skills/x.md', `${W}//skills///x.md`, `${W}/notes/../skills/x`,
  '../workspace-x/skills/x', '@skills/x.md', `@${W}/skills/x.md`, '~/.openclaw/skills/x/SKILL.md', '~/.agents/skills/x/SKILL.md', `${W}/.agents/skills/x/SKILL.md`,
  `file://${W}/skills/x.md`, `FILE://${W}/%73kills/x.md`, `${W}/Skills/x.md`, `${W}/skills`, `${W}/skills/`, '/home/node/.openclaw/skills/x/SKILL.md',
  '/home/node/.openclaw/plugin-skills/x', '/home/node/.openclaw/agents/a/agent/workshop-skills/x/SKILL.md', '/home/node/.openclaw/agents/a/workshop-skills/.drafts/x/SKILL.md',
  '/app/skills/x/SKILL.md', '/proc/self/cwd/skills/x', '/proc/self/root/home/node/.openclaw/skills/x', 'skills/a\u2028b\rc.md'];
const ELSEWHERE = [`${W}/notes.md`, 'skills.md', 'notes/my-skills/x.md', 'skills/../notes.md', `${W}/skills/../notes.md`, '/minimoi/work/repo/skills/x.md', '/tmp/skills/x', '', undefined, 7];

test('a direct write, edit or patch into a skills folder is refused; elsewhere, and reading, is not', () => {
  for (const path of INTO_SKILLS) {
    for (const event of [{toolName: 'write', params: {path, content: 'x'}}, {toolName: 'edit', params: {path, edits: []}},
      {toolName: 'apply_patch', params: patch(`*** Add File: ${path}`, '+x')}, {toolName: 'apply_patch', params: patch(`*** Delete File: ${path}`)},
      {toolName: 'apply_patch', params: patch(`*** Update File: ${path}`, '@@', '-a', '+b')},
      {toolName: 'apply_patch', params: patch('*** Add File: notes.md', '+x', '*** Update File: a.md', `  *** Move to: ${path}  `, '@@', '-a', '+b')}])
      assert.equal(writesSkillFolder(event), true, `${event.toolName} ${path}`);
    for (const toolName of ['read', 'ls', 'exec', 'skills_read']) assert.equal(writesSkillFolder({toolName, params: {path, command: `ls ${path}`}}), false);
  }
  for (const path of ELSEWHERE) {
    assert.equal(writesSkillFolder({toolName: 'write', params: {path}}), false, String(path));
    assert.equal(writesSkillFolder({toolName: 'apply_patch', params: patch(`*** Add File: ${path}`, '+x')}), false, String(path));
  }
  // Text inside a file is no target; OpenClaw's own reading of the targets counts too; a broken call is left to the tool to refuse.
  assert.equal(writesSkillFolder({toolName: 'apply_patch', params: patch('*** Add File: notes.md', '+*** Add File: skills/x.md')}), false);
  assert.equal(writesSkillFolder({toolName: 'write', params: {path: 'notes.md', content: '*** Add File: skills/x.md'}}), false);
  assert.equal(writesSkillFolder({toolName: 'apply_patch', params: patch('*** Add File: x.md'), derivedPaths: [`${W}/skills/x.md`]}), true);
  assert.equal(writesSkillFolder({toolName: 'apply_patch', params: {input: patch('*** Add File: skills/x.md').input.replaceAll('\n', '\r\n')}}), true);
  for (const event of [undefined, {}, {toolName: 'write'}, {toolName: 'apply_patch', params: null}, {toolName: 'apply_patch', params: {input: 7}}]) assert.equal(writesSkillFolder(event), false);
});

test('the refusal of a skill file names the draft, also for a call inside code mode, logs no path, and is not reported as run', async () => {
  const {h, context, fetchImpl} = rig();
  for (const gate of [h, workshopGate]) for (const [toolName, params] of [
    ['write', {path: `skills/${PRIVATE}/SKILL.md`, content: PRIVATE}], ['edit', {path: `skills/${PRIVATE}/SKILL.md`, edits: []}],
    ['apply_patch', patch(`*** Add File: ${W}/skills/${PRIVATE}/SKILL.md`, `+${PRIVATE}`)]]) {
    let out;
    const ctx = {...context, agentId: 'cos-agent-a', runId: RUN, toolCallId: `tool_call:call_1:${toolName}:1`};     // OpenClaw's id for a call from exec's program
    assert.deepEqual(warned(() => { out = gate({toolName, params}, ctx); }),
      [`cos-bound: tool call refused {"tool":"${toolName}","rule":"skill_folder_write","review":false}`]);
    assert.equal(out.block, true);
    assert.match(out.blockReason, /skill_workshop with action=draft/);
  }
  await new Promise(r => setTimeout(r, 10));
  assert.equal(fetchImpl.calls.filter(c => c.url.endsWith('/native')).length, 0);
  assert.equal(h({toolName: 'apply_patch', params: patch('*** Add File: notes.md', '+x')}, {...context, runId: RUN, toolCallId: 'n'}), undefined);
});

test('with depth proof on, a review of her own conversations may list, view and save a draft, and nothing else gets through, a program on the isolated engine neither', async t => {
  const dir = mkdtempSync(realpathSync(tmpdir()) + '/cos-bound-'), saved = {proof: process.env.MINIMOI_DEPTH_PROOF, module: process.env.MINIMOI_RUNTIME_PROOF_MODULE, fetch: globalThis.fetch};
  t.after(() => {
    rmSync(dir, {recursive: true});
    globalThis.fetch = saved.fetch;
    for (const [name, value] of [['MINIMOI_DEPTH_PROOF', saved.proof], ['MINIMOI_RUNTIME_PROOF_MODULE', saved.module]]) {
      if (value === undefined) delete process.env[name]; else process.env[name] = value;
    }
  });
  writeFileSync(dir + '/token', TOKEN, {mode: 0o600});
  process.env.MINIMOI_DEPTH_PROOF = '1';
  delete process.env.MINIMOI_RUNTIME_PROOF_MODULE;                       // the repository's file, the one her Dockerfile copies
  globalThis.fetch = fakeFetch();
  const hooks = {}, config = {tools: {codeMode: {enabled: 'auto', executor: 'quickjs'}}};            // the engine her image names
  plugin.register({pluginConfig: {enabled: true, endpoint: ENDPOINT, tokenFile: dir + '/token'}, registerTool: () => {},
                   config, runtime: {config: {current: () => config}},
                   on: (name, handler) => { (hooks[name] ??= []).push(handler); }, logger: {warn: m => assert.fail(m)}});
  assert.equal(hooks.before_tool_call.length, 1);
  const call = (toolName, params, ctx = reviewOf('cos-agent-a')) => hooks.before_tool_call[0]({toolName, params}, ctx);
  for (const action of ['list', 'view', 'draft']) assert.equal(call('skill_workshop', {action, name: 'x'}), undefined);
  for (const action of ['create', 'patch', 'write_file', 'remove_file', 'archive', 'restore', 'discard', undefined]) assert.match(call('skill_workshop', {action}).blockReason, /action=draft/);
  for (const tool of ['skill_library', 'exec', 'wait', 'write', 'cos_actions', 'cos_send_telegram'])
    for (const action of ['list', 'view', 'draft']) assert.equal(call(tool, {action}).block, true);
  // Each refusal is one line that names what was refused, and on a GPT-6 model that is code mode's exec.
  const said = (event, ctx = reviewOf('cos-agent-a')) => warned(() => assert.equal(hooks.before_tool_call[0](event, ctx).block, true));
  assert.deepEqual(said({toolName: 'exec', toolKind: 'code_mode_exec', params: {code: PRIVATE, command: PRIVATE}}), ['cos-bound: tool call refused {"tool":"exec","code_mode":true,"rule":"proof_review","review":true}']);
  assert.deepEqual(said({toolName: 'wait', params: {runId: PRIVATE}}), ['cos-bound: tool call refused {"tool":"wait","rule":"proof_review","review":true}']);
  assert.deepEqual(said({toolName: 'skill_workshop', params: {action: 'patch', name: PRIVATE}}), ['cos-bound: tool call refused {"tool":"skill_workshop","action":"patch","rule":"proof_review","review":true}']);
  assert.deepEqual(said({toolName: 'skill_workshop', params: {action: 'list'}}, {...reviewOf('cos-agent-a'), sessionKey: SESSION}), ['cos-bound: tool call refused {"tool":"skill_workshop","action":"list","rule":"proof_untracked","review":true}']);
  for (const agentId of ['cos-meeting', 'cos-closed']) for (const action of ['list', 'view', 'draft'])
    assert.match(call('skill_workshop', {action}, reviewOf(agentId)).blockReason, /not available in this meeting/);
  // The session of her conversation, or another agent's review session, does not make a run a review.
  for (const sessionKey of [SESSION, reviewOf('mc-chat').sessionKey]) for (const action of ['list', 'view', 'draft'])
    assert.match(call('skill_workshop', {action}, {...reviewOf('cos-agent-a'), sessionKey}).blockReason, /tracking is unavailable/);
  // A normal turn is proved as before, and the skill gate still holds in it.
  const turn = {agentId: 'cos-agent-a', sessionKey: SESSION, runId: RUN, toolCallId: 'c1'};
  assert.match(call('skill_workshop', {action: 'draft'}, turn).blockReason, /tracking is unavailable/);
  hooks.model_call_started[0]({callId: 'm1'}, turn);
  assert.equal(call('skill_workshop', {action: 'draft'}, turn), undefined);
  assert.equal(call('skill_workshop', {action: 'create'}, turn).block, true);
  for (const ended of hooks.agent_end) await ended({success: true, messages: []}, reviewOf('cos-agent-a'));
  assert.deepEqual(globalThis.fetch.calls.filter(c => !c.url.endsWith('/instance')), []);             // a review reports nothing, so it proves nothing
  // What a review may not call, her ordinary turn does: code mode's exec and wait run.
  assert.equal(hooks.before_tool_call[0]({toolName: 'exec', toolKind: 'code_mode_exec', params: {code: 'x', command: 'x'}}, turn), undefined);
  assert.equal(call('wait', {runId: 'cm_1'}, turn), undefined);
});

/** The plugin as it registers itself, with these two settings; undefined means the setting is not there. */
function registered(t, {proof, module}) {
  const dir = mkdtempSync(realpathSync(tmpdir()) + '/cos-bound-'), names = ['MINIMOI_DEPTH_PROOF', 'MINIMOI_RUNTIME_PROOF_MODULE'];
  const saved = names.map(n => process.env[n]), realFetch = globalThis.fetch, hooks = {}, tools = [], said = [];
  const set = values => names.forEach((n, i) => { if (values[i] === undefined) delete process.env[n]; else process.env[n] = values[i]; });
  t.after(() => { rmSync(dir, {recursive: true}); globalThis.fetch = realFetch; });
  writeFileSync(dir + '/token', TOKEN, {mode: 0o600});
  globalThis.fetch = fakeFetch();
  set([proof, module]);
  try {
    plugin.register({pluginConfig: {enabled: true, endpoint: ENDPOINT, tokenFile: dir + '/token'}, registerTool: (...a) => tools.push(a),
                     on: (name, handler) => { (hooks[name] ??= []).push(handler); }, logger: {warn: m => said.push(m)}});
  } finally { set(saved); }
  const native = () => globalThis.fetch.calls.filter(c => c.url.endsWith('/native'));
  return {hooks, tools, said, native, ask: (event, ctx) => { assert.equal(hooks.before_tool_call.length, 1); return hooks.before_tool_call[0](event, ctx); }};
}
const PROGRAM = {toolName: 'exec', toolKind: 'code_mode_exec', params: {code: PRIVATE, command: PRIVATE}};
const TURN = {agentId: 'cos-agent-a', sessionKey: SESSION, runId: RUN, toolCallId: 'c1'};

test('with depth proof off, a review is refused its program and every other tool, may list, view and draft, and an ordinary turn is untouched', t => {
  for (const proof of [undefined, '0', '']) {                              // not set is the case of production
    const {hooks, tools, native, ask} = registered(t, {proof}), review = reviewOf('cos-agent-a');
    assert.deepEqual([Object.keys(hooks).sort(), tools.length], [['agent_end', 'before_tool_call', 'model_call_ended'], 1]);
    for (const action of ['list', 'view', 'draft']) {
      assert.equal(ask({toolName: 'skill_workshop', params: {action, name: 'x'}}, review), undefined);
      for (const agentId of ['cos-meeting', 'cos-closed']) assert.match(ask({toolName: 'skill_workshop', params: {action}}, reviewOf(agentId)).blockReason, /not available in this meeting/);
    }
    for (const action of ['create', 'patch', 'write_file', 'remove_file', 'archive', 'restore', 'discard', undefined])
      assert.match(ask({toolName: 'skill_workshop', params: {action}}, review).blockReason, /action=draft/);
    for (const toolName of ['exec', 'wait', 'read', 'write', 'edit', 'apply_patch', 'process', 'skill_library', 'cos_actions', 'cos_send_telegram', 'anything_new'])
      assert.match(ask({toolName, params: {action: 'draft'}}, review).blockReason, /background review/);
    assert.deepEqual(warned(() => ask(PROGRAM, review)), ['cos-bound: tool call refused {"tool":"exec","code_mode":true,"rule":"proof_review","review":true}']);
    // A run that only looks like a review is refused whole, also what a review may do.
    for (const wrong of [{sessionKey: SESSION}, {sessionKey: undefined}, {agentId: undefined}, {runId: RUN}, {runId: undefined}, {runId: 'skill-workshop-review:x'}])
      for (const event of [PROGRAM, {toolName: 'skill_workshop', params: {action: 'draft'}}]) assert.equal(ask(event, {...review, ...wrong}).block, true, JSON.stringify(wrong));
    assert.match(ask({...PROGRAM, runId: RUN}, review).blockReason, /conflicts/);
    assert.deepEqual(native(), []);
    // Her ordinary turn needs no proof here, and runs what it ran before.
    for (const event of [PROGRAM, {toolName: 'wait', params: {runId: 'cm_1'}}, {toolName: 'exec', params: {command: 'ls'}}, {toolName: 'read', params: {}}, {toolName: 'skill_workshop', params: {action: 'draft'}}])
      assert.equal(ask(event, TURN), undefined);
    assert.ok(ask({toolName: 'cos_actions', params: {operation: 'list'}}, {...TURN, toolCallId: 'c2' + proof}).params);
    assert.match(ask({toolName: 'skill_workshop', params: {action: 'create'}}, TURN).blockReason, /never changed directly/);
    assert.deepEqual(native().map(c => c.body.target), [PRIVATE, 'ls']);
  }
});

test('if the rule for reviews is not there, a review may call nothing, and an ordinary turn is untouched', t => {
  const {ask, tools} = registered(t, {module: '/nonexistent/runtime-proof.cjs'});
  assert.equal(tools.length, 1);
  for (const event of [PROGRAM, {toolName: 'skill_workshop', params: {action: 'draft'}}]) assert.match(ask(event, reviewOf('cos-agent-a')).blockReason, /could not be loaded/);
  assert.equal(ask(PROGRAM, TURN), undefined);
  const older = reviewFirst(() => undefined, () => {}, () => ({tracker: () => {}}));                  // a file from before the rule was shared
  assert.equal(older(PROGRAM, reviewOf('cos-agent-a')).block, true);
  assert.equal(older(PROGRAM, TURN), undefined);
  // With depth proof on and its rules gone, her tools are not offered, as before, but the gate is there.
  const gone = registered(t, {proof: '1', module: '/nonexistent/runtime-proof.cjs'});
  assert.deepEqual([gone.tools.length, gone.said.length, Object.keys(gone.hooks)], [0, 1, ['before_tool_call']]);
  assert.equal(gone.ask(PROGRAM, reviewOf('cos-agent-a')).block, true);
  assert.equal(gone.ask({toolName: 'skill_workshop', params: {action: 'create'}}, TURN).block, true);
});

test("the start of a review's program is not put in the record of shell calls, even without the rule for reviews; a turn's program is, as before", () => {
  const {h, fetchImpl, context} = rig(), review = {...context, ...reviewOf('cos-agent-a')};
  h(PROGRAM, review);
  assert.deepEqual(fetchImpl.calls, []);
  h({toolName: 'exec', params: {command: 'ls'}}, review);                  // the shell's exec is no program: the mark tells them apart
  h(PROGRAM, {...context, runId: RUN, toolCallId: 'n'});
  assert.deepEqual(fetchImpl.calls.map(c => [c.url.endsWith('/native'), c.body.target]), [[true, 'ls'], [true, PRIVATE]]);
});

test('the only hook that reads conversation content on every host is the one for the finished answer, and the settings grant it', () => {
  const source = readFileSync(new URL('../../docker/cos-agent-a/plugins/cos-bound/index.mjs', import.meta.url), 'utf8');
  const start = source.indexOf("if (process.env.MINIMOI_DEPTH_PROOF === '1') {"), end = source.indexOf("} else api.on('before_tool_call', reviewFirst(toolsHook, refused));");
  assert.ok(start > 0 && end > start);
  const hooks = text => [...text.matchAll(/api\.on\('([a-z_]+)'/g)].map(m => m[1]).sort();
  // Issue 1066: without it production recorded no answer at all, so a reply the runtime ended badly could not be saved.
  assert.deepEqual(hooks(source.slice(0, start) + source.slice(end)), ['agent_end', 'before_tool_call', 'model_call_ended']);
  assert.match(source.slice(end), /api\.on\('agent_end', answerHook\(/);
  assert.deepEqual(hooks(source.slice(start, end)), ['agent_end', 'before_tool_call', 'model_call_started']);          // the run proof
  const settings = JSON.parse(readFileSync(new URL('../../docker/cos-agent-a/openclaw.json', import.meta.url), 'utf8')).plugins.entries;
  assert.deepEqual(Object.keys(settings).filter(id => settings[id].hooks?.allowConversationAccess), ['cos-bound']);
});

// Dev, 11 Nov: CoS saved her narration between tool steps ("I'll review it first.") as part of her answer.
import {answerHook, finalText} from '../../docker/cos-agent-a/plugins/cos-bound/index.mjs';

test('the run answer is the last step that ended the run, text only', () => {
  const step = (stopReason, ...content) => ({role: 'assistant', stopReason, content});
  const messages = [{role: 'user', content: 'q'}, step('toolUse', {type: 'text', text: "I'll check first."}, {type: 'toolCall', id: 'c1'}),
                    {role: 'toolResult', content: []}, step('stop', {type: 'thinking', thinking: 'hidden'}, {type: 'text', text: 'The answer.'})];
  assert.equal(finalText(messages), 'The answer.');
  assert.equal(finalText(messages.slice(0, 2)), null);                       // ended on a tool call: nothing
  assert.equal(finalText([step('stop', {type: 'thinking', thinking: 'x'})]), null);
  assert.equal(finalText([step('aborted', {type: 'text', text: 'partial'})]), null);
  assert.equal(finalText(null), null);
});

test('the answer report goes for a successful run of an allowed agent only', () => {
  const calls = [];
  const fetchImpl = async (url, options) => { calls.push({url: String(url), options}); return {body: null}; };
  const report = answerHook({agents: ['cos-agent-a'], url: new URL(ENDPOINT), token: TOKEN, fetchImpl});
  const ctx = {sessionKey: SESSION, runId: RUN};
  const done = {success: true, messages: [{role: 'assistant', stopReason: 'stop', content: [{type: 'text', text: 'Final.'}]}]};
  report(done, ctx);
  assert.equal(calls.length, 1);
  assert.ok(calls[0].url.endsWith('/answer'));
  assert.deepEqual(JSON.parse(calls[0].options.body), {text: 'Final.'});
  assert.equal(calls[0].options.headers['X-CoS-Run'], RUN);
  report({...done, success: false}, ctx);
  report(done, {...ctx, sessionKey: 'agent:someone-else:openai-user:x'});
  report(done, {...ctx, runId: 'nope'});
  report({success: true, messages: []}, ctx);
  assert.equal(calls.length, 1);
});

// Production, 1 January 2027: a turn on Claude's plan kept its answer, and its record did not say who answered (#962).
test('a turn on Claude\'s own CLI also says who answered, before its answer; any other turn leaves that to model_call_ended', async () => {
  const calls = [];
  const fetchImpl = async (url, options) => { calls.push([String(url).split('/').pop(), JSON.parse(options.body)]); return {body: null}; };
  const report = answerHook({agents: ['cos-agent-a'], url: new URL(ENDPOINT), token: TOKEN, fetchImpl});
  const ctx = {sessionKey: SESSION, runId: RUN};
  const turn = more => ({success: true, messages: [{role: 'assistant', stopReason: 'stop', content: [{type: 'text', text: 'Final.'}], ...more}]});
  const settle = () => new Promise(resolve => setTimeout(resolve, 5));
  for (const provider of ['claude-cli', 'anthropic']) {
    report(turn({provider, model: 'claude-opus-5-5', api: 'responses'}), ctx); await settle();
    assert.deepEqual(calls.splice(0), [['served', {provider, model: 'claude-opus-5-5'}], ['answer', {text: 'Final.'}]]);
  }
  for (const other of [{provider: 'openai', model: 'gpt-6-astra'}, {provider: 'claude-cli'}, {provider: 'claude-cli', model: 'two words'}, {}]) {
    report(turn(other), ctx); await settle();
    assert.deepEqual(calls.splice(0), [['answer', {text: 'Final.'}]], JSON.stringify(other));
  }
});

test('a model report that fails does not cost the answer', async () => {
  const sent = [];
  const fetchImpl = async url => { sent.push(String(url).split('/').pop()); if (sent.length === 1) throw Error('down'); return {body: null}; };
  answerHook({agents: ['cos-agent-a'], url: new URL(ENDPOINT), token: TOKEN, fetchImpl})(
    {success: true, messages: [{role: 'assistant', provider: 'claude-cli', model: 'claude-opus-5-5', stopReason: 'stop', content: [{type: 'text', text: 'Final.'}]}]},
    {sessionKey: SESSION, runId: RUN});
  await new Promise(resolve => setTimeout(resolve, 5));
  assert.deepEqual(sent, ['served', 'answer']);
});


test('the served report carries the runtime trace id, the same id the gateway records for the call (#507)', () => {
  const calls = [];
  const fetchImpl = async (url, options) => { calls.push({url: String(url), options}); return {body: null}; };
  const report = servedHook({agents: ['cos-agent-a'], url: new URL(ENDPOINT), token: TOKEN, fetchImpl});
  const trace = {traceId: '4bf92f3577b34da6a3ce929d0e0e4736', spanId: '00f067aa0ba902b7'};
  const event = {outcome: 'completed', provider: 'minimoi-gateway', model: 'minimoi-cos-agent', api: 'openai-completions'};
  report(event, {sessionKey: SESSION, runId: RUN, trace});
  assert.equal(JSON.parse(calls[0].options.body).trace, '4bf92f3577b34da6a3ce929d0e0e4736');
  report(event, {sessionKey: SESSION, runId: RUN, trace: {traceId: 'not-hex'}});
  assert.ok(!('trace' in JSON.parse(calls[1].options.body)));
  assert.equal(traceIdOf('00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01'), '4bf92f3577b34da6a3ce929d0e0e4736');
  assert.equal(traceIdOf({traceId: '0'.repeat(32)}), undefined);
  assert.equal(traceIdOf(undefined), undefined);
});

test('repository save seals and sends a document above the former 64KiB limit', async () => {
  const {tools,h,context,fetchImpl}=rig();
  const args={operation:'repository_save',repository:'studio',path:'inbox/long.md',revision:'new',content:'x'.repeat(90000)};
  const sealed=h({toolName:'cos_tasks',params:args},{...context,runId:RUN,toolCallId:'large-save'});
  const out=await tools.find(t=>t.name==='cos_tasks').execute('large-save',sealed.params);
  assert.equal(out.details.status,'done');
  assert.equal(fetchImpl.calls.find(c=>c.url.endsWith('/tools/cos_tasks')).body.arguments.content.length,90000);
});

test('a lost outer repository save response preserves a route to recent attempts', async () => {
  const sealer=runSealer();
  const f=async(url)=>{if(url.endsWith('/instance'))return new Response(JSON.stringify({status:'recorded'}));throw Error('lost outer response');};
  const created=toolFactory({endpoint:ENDPOINT,token:TOKEN,tokenFile:'/private/token',agents:['cos-agent-a'],acceptCredentialReadableBy:['cos-agent-a'],sealer,instance:'a'.repeat(32),fetchImpl:f});
  const tool=created({sessionKey:SESSION,agentId:'cos-agent-a',workspaceDir:'/ws'}).find(t=>t.name==='cos_tasks');
  const args={operation:'repository_save',repository:'studio',path:'inbox/x.md',revision:'new',content:'Keep'};
  const sealed=sealer.seal(args,{runId:RUN,toolCallId:'lost-save',agentId:'cos-agent-a',sessionKey:SESSION});
  const out=await tool.execute('lost-save',sealed);
  assert.equal(out.details.status,'unknown');
  assert.deepEqual(out.details.data,{repository:'studio',recovery_operation:'repository_receipt'});
  assert.match(out.content[0].text,/no receipt_id/);
});

test('a lost formal initiative response recovers through the planning repository alias', async () => {
  const sealer=runSealer();
  const f=async(url)=>{if(url.endsWith('/instance'))return new Response(JSON.stringify({status:'recorded'}));throw Error('lost outer response');};
  const created=toolFactory({endpoint:ENDPOINT,token:TOKEN,tokenFile:'/private/token',agents:['cos-agent-a'],acceptCredentialReadableBy:['cos-agent-a'],sealer,instance:'a'.repeat(32),fetchImpl:f});
  const tool=created({sessionKey:SESSION,agentId:'cos-agent-a',workspaceDir:'/ws'}).find(t=>t.name==='cos_tasks');
  const args={operation:'planning_create',title:'Test initiative',content:'Keep'};
  const sealed=sealer.seal(args,{runId:RUN,toolCallId:'lost-save',agentId:'cos-agent-a',sessionKey:SESSION});
  const out=await tool.execute('lost-save',sealed);
  assert.equal(out.details.status,'unknown');
  assert.deepEqual(out.details.data,{repository:'planning',recovery_operation:'repository_receipt'});
  assert.match(out.content[0].text,/no receipt_id/);
});

test('#789: the owner turn is offered cos_send_telegram, sealed like every bound tool; a meeting is not', () => {
  const {tools, h, context} = rig();
  const spec = tools.find(t => t.name === 'cos_send_telegram');
  assert.ok(spec);
  assert.deepEqual(Object.keys(spec.parameters.properties).sort(), ['operation', 'text']);   // no recipient field exists
  assert.equal(spec.parameters.additionalProperties, false);
  assert.ok(h({toolName: 'cos_send_telegram', params: {operation: 'send', text: 'x'}}, {...context, runId: RUN, toolCallId: 't1'}).params);
  const meeting = rig({agent: 'cos-meeting', accept: []});
  assert.ok(!(meeting.tools || []).some(t => t.name === 'cos_send_telegram'));
  assert.equal(meeting.h({toolName: 'cos_send_telegram', params: {}}, {...meeting.context, runId: RUN, toolCallId: 'm2'}).block, true);
});

test('#841: the owner turn and the owner\'s own meeting are offered cos_vault, sealed like every bound tool; a closed room is not', () => {
  const {tools, h, context} = rig();
  const spec = tools.find(t => t.name === 'cos_vault');
  assert.deepEqual(Object.keys(spec.parameters.properties).sort(), ['operation', 'query']);   // no chat, date or private field
  assert.deepEqual([spec.parameters.additionalProperties, spec.parameters.properties.query.maxLength], [false, 200]);
  assert.match(spec.description, /in October 2026/);
  assert.ok(h({toolName: 'cos_vault', params: {operation: 'search', query: 'x'}}, {...context, runId: RUN, toolCallId: 'v1'}).params);
  const meeting = rig({agent: 'cos-meeting', accept: [], ctx: {fsPolicy: {workspaceOnly: true}, workspaceDir: '/home/node/cos-meeting'}});
  assert.ok(meeting.tools.some(t => t.name === 'cos_vault'));
  const call = {...meeting.context, runId: RUN, toolCallId: 'v2'};
  assert.ok(meeting.h({toolName: 'cos_vault', params: {operation: 'search', query: 'x'}}, call).params);
  assert.equal(meeting.h({toolName: 'cos_github_issues', params: {operation: 'latest'}}, call), undefined);
  for (const toolName of ['cos_board', 'cos_send_to_mc', 'cos_send_telegram', 'memory_search', 'read', 'web_fetch']) {
    assert.equal(meeting.h({toolName, params: {}}, call).block, true);
  }
  const closed = rig({agent: 'cos-closed', accept: []});
  assert.ok(!(closed.tools || []).length);
  for (const toolName of ['cos_vault', 'cos_github_issues']) {
    assert.equal(closed.h({toolName, params: {}}, {...closed.context, runId: RUN, toolCallId: 'v3'}).block, true);
  }
});

test('output requires explicit injection and a sealed call', async () => {
  assert.equal(rig().tools.some(t => t.name === 'cos_output'), false);
  const {tools, h, context, fetchImpl} = rig({outputEnabled:true});
  const tool = tools.find(t => t.name === 'cos_output');
  const params = {operation:'stage', name:'report.md', text:'typed'};
  assert.equal((await tool.execute('call-1', params)).details.status, 'refused');
  const sealed = h({toolName:'cos_output',params}, {...context,runId:RUN,toolCallId:'call-2'});
  await tool.execute('call-2',sealed.params);
  assert.ok(fetchImpl.calls.some(c => c.url.endsWith('/tools/cos_output')));
});

test('planning lookup is offered on owner agent and sealed', async () => {
  const {tools, h, context, fetchImpl} = rig();
  const tool = tools.find(t => t.name === 'cos_shared_lookup');
  assert.ok(tool);
  const params = {operation:'lookup', planning:'INIT-2026-0035', view:'working'};
  assert.equal((await tool.execute('call-1', params)).details.status, 'refused');
  const sealed = h({toolName:'cos_shared_lookup',params}, {...context,runId:RUN,toolCallId:'call-2'});
  await tool.execute('call-2', sealed.params);
  assert.ok(fetchImpl.calls.some(c => c.url.endsWith('/tools/cos_shared_lookup')));
  const meeting = rig({agent: 'cos-meeting', accept: [], ctx: {fsPolicy: {workspaceOnly: true}, workspaceDir: '/home/node/cos-meeting'}});
  assert.equal(meeting.tools.some(t => t.name === 'cos_shared_lookup'), false);
});

test('a save that adds a word reaches the listener, as Master Craftsman\'s does', async () => {
  // Seen on staging, 28 December: her model sent a correct word save and this plugin refused it before it left her
  // container, because the fields a save may carry did not name the three word fields.
  const trial = rig({tutorEnabled:true});
  const tool = trial.tools.find(t => t.name === 'cos_tutor');
  const params = {operation:'save', language:'german', turn_quotes:['when do you use Praxis versus Übung?'],
    word_quote:'Praxis', word_meaning:'real use, not a drill', word_example:'In der Theorie stimmt das, in der Praxis nicht.'};
  const sealed = trial.h({toolName:'cos_tutor', params}, {...trial.context, runId:RUN, toolCallId:'word-save'});
  const reply = await tool.execute('word-save', sealed.params);
  assert.equal(reply.details.status, 'done');
  assert.deepEqual(trial.fetchImpl.calls.filter(c => c.url.endsWith('/tools/cos_tutor')).map(c => c.body), [{arguments:params}]);
  const twoLines = {...params, word_meaning:'x'.repeat(201)};
  const sealed2 = trial.h({toolName:'cos_tutor', params:twoLines}, {...trial.context, runId:RUN, toolCallId:'word-long'});
  assert.equal((await tool.execute('word-long', sealed2.params)).details.status, 'refused');
});

test('INIT-0036 tutor calls need the owner seat, explicit enablement and exact quotes', async () => {
  const tutor = rig => rig.tools.find(t => t.name === 'cos_tutor');
  for (const tutorEnabled of [false,'true',1]) assert.equal(tutor(rig({tutorEnabled})), undefined);
  assert.equal(tutor(rig({tutorEnabled:true,agent:'cos-meeting',accept:['cos-meeting']})), undefined);
  const trial = rig({tutorEnabled:true});
  const word = {operation:'word',language:'portuguese',word_quote:'ação'};
  const save = {operation:'save',language:'german',turn_quotes:['Guten Tag'],reason_quote:'greeting'};
  for (const [i, params] of [{operation:'save',text:'extra'}, {operation:'delete'}, {operation:'open',language:'german',reference:{installation:'test',environment:'dev',domain:'german',kind:'exc',platform_id:'example'}}, save, {...save,turn_quotes:[7]}, word, {...word,word_quote:"a".repeat(301)}, {...word,id:7}].entries()) {
    const id = 'tutor-' + i;
    const sealed = trial.h({toolName:'cos_tutor', params}, {...trial.context, runId:RUN, toolCallId:id});
    const reply = await tutor(trial).execute(id, sealed.params);
    assert.equal(reply.details.status, [2,3,5].includes(i) ? 'done' : 'refused');
  }
  const sent = trial.fetchImpl.calls.filter(c => c.url.endsWith('/tools/cos_tutor'));
  assert.deepEqual(sent.map(c => c.body), [{arguments:{operation:'open',language:'german',reference:{installation:'test',environment:'dev',domain:'german',kind:'exc',platform_id:'example'}}},{arguments:save},{arguments:word}]);
});

test('with the settings of production, the finished answer of an ordinary turn is reported, and a review reports nothing', t => {
  const {hooks} = registered(t, {proof: undefined}), step = {role: 'assistant', stopReason: 'stop', content: [{type: 'text', text: 'The answer.'}]};
  for (const end of hooks.agent_end) { end({success: true, messages: [step]}, TURN); end({success: true, messages: [step]}, reviewOf('cos-agent-a')); }
  assert.deepEqual(globalThis.fetch.calls.filter(c => c.url.endsWith('/answer')).map(c => c.body), [{text: 'The answer.'}]);
});
