// Synthetic session latency with a loopback-only provider and no external network.
import assert from 'node:assert/strict';
import {createServer} from 'node:http';
import {spawn} from 'node:child_process';
import {mkdtempSync, mkdirSync, writeFileSync, readFileSync, existsSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join, dirname} from 'node:path';
const [entry, modulePath] = process.argv.slice(2);
assert.equal(JSON.parse(readFileSync(join(dirname(entry), 'package.json'))).version, '2026.12.16');
const root = mkdtempSync(join(tmpdir(), 'depth-pinned-'));
const trace = join(root, 'proof.jsonl');
const listen = server => new Promise(r => server.listen(0, '127.0.0.1', () => r(server.address().port)));
let arrival; const requests = [];
let toolId = 0;
const provider = createServer(async (req, res) => {
  arrival=Date.now();let raw = ''; for await (const part of req) raw += part;
  const body = JSON.parse(raw); requests.push(body);
  const messages = body.messages || [];
  const at = messages.findLastIndex(m => m.role === 'user');
  const wantsTool = JSON.stringify(messages[at]?.content).includes('USE_FIXTURE')
    && !messages.slice(at + 1).some(m => m.role === 'tool');
  const delta = wantsTool ? {tool_calls: [{index: 0, id: 'fixture_' + ++toolId, type: 'function',
    function: {name: 'tool_call', arguments: JSON.stringify({id: 'depth_fixture', args: {}})}}]} : {content: 'Fixture answer'};
  res.writeHead(200, {'content-type': 'text/event-stream'});
  const send = (d, finish) => res.write('data: ' + JSON.stringify({id: 'provider-fixture', object: 'chat.completion.chunk',
    created: 1, model: 'fixture', choices: [{index: 0, delta: d, finish_reason: finish}]}) + '\n\n');
  send(delta, null); send({}, wantsTool ? 'tool_calls' : 'stop'); res.end('data: [DONE]\n\n');
});
const providerPort = await listen(provider);
const spare = createServer(); const port = await listen(spare); await new Promise(r => spare.close(r));
const config = {gateway: {mode: 'local', port, bind: 'loopback', auth: {mode: 'token', token: 'synthetic-depth-gateway-token'},
  http: {endpoints: {chatCompletions: {enabled: true}}}}, update: {checkOnStart: false},
  models: {catalogRefresh:{enabled:false},mode: 'replace', providers: {fixture: {baseUrl: `http://127.0.0.1:${providerPort}/v1`, apiKey: 'synthetic',
    api: 'openai-completions', models: [{id: 'fixture', name: 'Fixture', input: ['text'], contextWindow: 131072, maxTokens: 1024}]}}},
  agents: {defaults: {model: {primary: 'fixture/fixture'}}, entries: {main: {name: 'fixture', default: true,
    workspace: join(root, 'workspace'), model: {primary: 'fixture/fixture', fallbacks: []}}}}};
const configPath = join(root, 'openclaw.json'); writeFileSync(configPath, JSON.stringify(config));
const hook=join(root,'worker-clock.cjs');
writeFileSync(hook, `
const threads=require('node:worker_threads');
if (threads.isMainThread) {
  const send=(name,state)=>console.log('TIMING',Date.now(),name,state);
  threads.Worker=class extends threads.Worker {
    constructor(file,options) {
      super(file,options);
      const name=String(file).split('/').at(-1).slice(0,65).replace(/[^a-zA-Z0-9_.-]/g,'');
      send(name,'start');
      this.once('online',()=>send(name,'online'));
      this.once('exit',()=>send(name,'exit'));
    }
  };
  require('node:module').syncBuiltinESMExports();
}
`);
const origin=Date.now();const child = spawn(process.execPath, [entry, 'gateway', 'run', '--port', String(port), '--bind', 'loopback'],
  {cwd: root, env: {NODE_OPTIONS: '--require='+hook, HOME: join(root, 'home'), PATH: `${dirname(process.execPath)}:/usr/bin:/bin`,
    OPENCLAW_CONFIG_PATH: configPath, OPENCLAW_STATE_DIR: join(root, 'state'),
    OPENCLAW_NO_AUTO_UPDATE: '1', OPENCLAW_DISABLE_BONJOUR: '1'}, stdio: ['ignore', 'pipe', 'pipe']});
let logs = ''; child.stdout.on('data', d => logs += d); child.stderr.on('data', d => logs += d);
try {
  const deadline = Date.now() + 180000;
  for (;;) {
    try {if ((await fetch(`http://127.0.0.1:${port}/readyz`)).ok) break;} catch {}
    if (child.exitCode !== null || Date.now() > deadline) throw Error('gateway failed: ' + logs.slice(-4000));
    await new Promise(r => setTimeout(r, 500));
  }
  const ready=Date.now();console.log('READY',ready-origin);
  for (const [i, delay] of [0, 1000, 85000, 1000, 315000, 1000].entries()) {
    await new Promise(resolve=>setTimeout(resolve,delay));
    const start=Date.now(), count=requests.length;
    const res=await fetch('http://127.0.0.1:'+port+'/v1/chat/completions',{method:'POST',
      headers:{authorization:'Bearer synthetic-depth-gateway-token','content-type':'application/json'},
      body:JSON.stringify({model:'openclaw/main',user:'synthetic-'+i,messages:[{role:'user',content:'PLAIN'}]})});
    const body=await res.text();
    assert.equal(res.status,200,body.slice(0,400));
    assert.equal(requests.length,count+1,logs.slice(-1500));
    assert.ok(body.includes('Fixture answer'),body.slice(0,400));
    console.log(JSON.stringify({session:i,delay,started:start-ready,beforeProvider:arrival-start,elapsed:Date.now()-start}));
  }
} finally {
  for(const match of logs.matchAll(/TIMING (\d+) ([a-zA-Z0-9_.-]+) (start|online|exit)/g))console.log('THREAD',Number(match[1])-origin,match[2],match[3]);
  child.kill('SIGTERM');
  const timer = setTimeout(() => child.kill('SIGKILL'), 10000); timer.unref();
  await new Promise(r => child.exitCode !== null ? r() : child.once('exit', r));
  clearTimeout(timer); provider.close();
}
