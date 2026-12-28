// Master Craftsman's model access and start-up config, used by start.sh before the gateway runs:
// - which models he may reach: the plan routes, the optional metered and failover tiers, and the dev-only gateway mode (a
//   virtual key is not a provider credential). overlay() builds that policy and validate() refuses any config outside it.
// - which plugins may load: pluginLists() merges the allow and deny lists, and validate() refuses a config in which the
//   Skill Workshop could change skills on its own.
// - which engine runs the programs of code mode: codeEngine(), asked by validate(), accepts the isolated one only.
// - the start-up helper retireSettings(), the only code here that writes his live config: it takes out settings his OpenClaw
//   no longer accepts, and changes nothing else in the file (specs/mm13-path2.md section 20).
const fs = require('node:fs');
const {isDeepStrictEqual} = require('node:util');
const ROUTE = 'minimoi-gateway-mc/minimoi-mc-agent';
// Pay-per-use Grok tiers a host may let an owner choose per conversation (MC_METERED_ROUTES). Off unless named. They are
// allowed, never a fallback, and they reach the gateway with MC's own capped key. They are the primary only where a host
// names one of them in MC_PRIMARY_ROUTE (primaryRef): a turn with a route still runs on that route.
const METERED_PROVIDER = 'minimoi-gateway';
const METERED = /^minimoi-gateway\/minimoi-xai-(?:strong|strong-deep|strong-light|mid|low)$/;
function meteredRoutes(env) {
  const refs = String(env.MC_METERED_ROUTES || '').split(',').map(s => s.trim()).filter(Boolean);
  if (!refs.length) return refs;
  if (new Set(refs).size !== refs.length || refs.some(r => !METERED.test(r))) throw Error('MC_METERED_ROUTES must name minimoi-xai tiers');
  if (!env.MC_PLAN_MODEL) throw Error('A metered route needs an explicit plan default');
  return refs;
}
// The runtime's default model: the plan, unless the host names one of its offered Grok tiers.
function primaryRef(env) {
  const chosen = String(env.MC_PRIMARY_ROUTE || '').trim();
  if (!chosen) return env.MC_PLAN_MODEL;
  if (!METERED.test(chosen) || !meteredRoutes(env).includes(chosen)) throw Error('MC_PRIMARY_ROUTE must be one of MC_METERED_ROUTES');
  return chosen;
}
// A plan route's declared API target (core/model_routes catalogue, failover), offered to the runtime only through this list.
// Allowed, never the primary and never a config fallback: MiniMoi decides a switch from the turn's signal and tool evidence,
// which OpenClaw's own fallback would not. Only MC's capped key serves it. No valid key: no target, so no switch; MC still starts.
const FAILOVER = /^minimoi-gateway\/minimoi-(?:openai|anthropic)-(?:strong|mid|low)$/;
const CAPPED_KEY = /^sk-[A-Za-z0-9_-]{16,256}$/;
function failoverRoutes(env) {
  const refs = String(env.MC_FAILOVER_ROUTES || '').split(',').map(s => s.trim()).filter(Boolean);
  if (!refs.length) return refs;
  if (new Set(refs).size !== refs.length || refs.some(r => !FAILOVER.test(r))) throw Error('MC_FAILOVER_ROUTES must name OpenAI or Anthropic API tiers');
  if (!env.MC_PLAN_MODEL) throw Error('A failover route needs an explicit plan default');
  return CAPPED_KEY.test(env.MC_MODEL_GATEWAY_KEY || '') ? refs : [];
}
// Every model MC reaches through the gateway (#553):
// - compat.supportsPromptCacheKey: OpenClaw sends its stable per-session prompt_cache_key, which an OpenAI-compatible proxy
//   must opt in to (OpenClaw docs, reference/prompt-caching); the gateway turns it into xAI's x-grok-conv-id
//   (services/model_gateway/cache_affinity.py), so a conversation's turns stay on a warm cache.
// No contextTokens cap: OpenClaw compacts from the model window (smaller of 75% and window minus a 20k reserve).
// Compaction is on again (openclaw.json, 15 Nov): with it off a long chat filled the window and locked MC out;
// overflow recovery at the declared 131k window still works.
const GATEWAY_MODEL = {input: ['text','image'], contextWindow: 131072, maxTokens: 8192, compat: {supportsPromptCacheKey: true}};
function meteredProvider(refs) {
  return {baseUrl: 'http://127.0.0.1:4000/v1', apiKey: '${MC_MODEL_GATEWAY_KEY}', api: 'openai-completions',
    models: refs.map(r => r.split('/')[1]).map(id => ({id, name: id, ...GATEWAY_MODEL}))};
}
function mode(env) {
  for (const name of ['ANTHROPIC_API_KEY','OPENAI_API_KEY','XAI_API_KEY','MC_ANTHROPIC_API_KEY']) {
    if (env[name]) throw Error('Raw provider credential is forbidden: ' + name);
  }
  const selected = env.MC_RUNTIME_MODEL_ACCESS || 'plan';
  if (selected === 'plan') {
    failoverRoutes(env);
    if (meteredRoutes(env).length) {
      if (!CAPPED_KEY.test(env.MC_MODEL_GATEWAY_KEY || '')) throw Error('Dedicated gateway credential missing or invalid');
    } else if (env.MC_MODEL_GATEWAY_KEY && !env.MC_FAILOVER_ROUTES) throw Error('Gateway credential requires explicit dev gateway mode');
  } else if (selected === 'gateway') {
    if (env.MC_METERED_ROUTES || env.MC_FAILOVER_ROUTES) throw Error('Metered routes belong to plan mode');
    if (env.MINIMOI_ENV !== 'dev') throw Error('Gateway mode is dev-only');
    if (!/^sk-[A-Za-z0-9_-]{16,256}$/.test(env.MC_MODEL_GATEWAY_KEY || '')) throw Error('Dedicated gateway credential missing or invalid');
  } else throw Error('Unknown MC model access mode');
  return selected;
}
// Every plan route a conversation may select, the default first. Each stays a subscription route: only these two
// provider families, no custom providers and no API-key profiles (validate below), and no fallbacks between them.
function planRoutes(env) {
  const ref = env.MC_PLAN_MODEL;
  const others = String(env.MC_PLAN_ROUTES || '').split(',').map(s => s.trim()).filter(Boolean);
  const refs = [ref, ...others.filter(r => r !== ref)];
  if (new Set(refs).size !== refs.length) throw Error('Duplicate plan route');
  for (const r of refs) if (!/^(openai|anthropic)\/[a-zA-Z0-9._-]+$/.test(r)) throw Error('Invalid plan model reference');
  return refs;
}
// Claude's own tools sit outside OpenClaw's tool policy. OpenClaw runs it with user settings and no way to change its
// arguments, so they are refused there, and only MC's governed tools (mcp__openclaw__*) reach it. Three layers, because a
// list of names goes stale:
// 1. A deny rule per capital letter. Claude's own tools are capitalised and MC's are not, so a tool a newer CLI adds is off
//    the list the model sees. Honoured by 2.1.309 and 2.1.317; 2.1.76 ignores these rules.
// 2. The names, for a CLI that ignores those rules. Names no CLI has are harmless.
// 3. A hook refusing any call that isn't mcp__openclaw__*, whatever the permission mode.
// mc_container_security_test.py check 8a reads the CLI's own tool list in the running container and fails on anything else.
const CLAUDE_DENY_BY_SHAPE = [...'ABCDEFGHIJKLMNOPQRSTUVWXYZ'].map(c => c + '*');
const CLAUDE_DENY = ['Agent','Artifact','ArtifactCheck','ArtifactComments','ArtifactData','AskUserQuestion','Bash','BashOutput','Brief','Config',
  'CronCreate','CronDelete','CronList','Edit','EnterPlanMode','EnterWorktree','ExitPlanMode','ExitWorktree','Glob','Grep','KillBash','KillShell','LS',
  'LSP','ListAgents','ListMcpResourcesTool','MCPSearch','Monitor','MultiEdit','NotebookEdit','NotebookRead','PowerShell','PushNotification','REPL',
  'Read','ReadMcpResourceTool','RemoteTrigger','ReportFindings','ScheduleWakeup','SendMessage','SendUserMessage','Skill','Sleep','SlashCommand',
  'StructuredOutput','SubscribePR','Task','TaskCreate','TaskGet','TaskList','TaskOutput','TaskStop','TaskUpdate','TeamCreate','TeamDelete','TodoRead',
  'TodoWrite','ToolSearch','WebBrowser','WebFetch','WebSearch','Workflow','Write'];
const CLAUDE_HOOKS = {PreToolUse: [{matcher: '^(?!mcp__openclaw__)', hooks: [{type: 'command',
  command: "echo 'Refused: this tool is outside MC governed tools. Use the mcp__openclaw__minimoi_ tools.' >&2; exit 2"}]}]};
function claudeSettings(env) {
  return mode(env) === 'plan' && env.MC_PLAN_MODEL && planRoutes(env).some(r => r.startsWith('anthropic/'))
    ? {permissions: {deny: [...CLAUDE_DENY_BY_SHAPE, ...CLAUDE_DENY]}, hooks: CLAUDE_HOOKS} : null;
}
function overlay(env) {
  if (mode(env) === 'plan') {
    if (!env.MC_PLAN_MODEL) return {}; // existing Claude-plan configuration
    const ref = env.MC_PLAN_MODEL;
    const refs = planRoutes(env);
    const profile = env.MC_PLAN_AUTH_PROFILE;
    if (refs.some(r => r.startsWith('openai/')) && (!profile || !profile.startsWith('openai:'))) throw Error('Explicit OpenAI OAuth profile required');
    const metered = [...meteredRoutes(env), ...failoverRoutes(env)];
    const model = {primary: primaryRef(env), fallbacks: []};
    const policy = {allow: [...refs, ...metered]};
    const models = Object.fromEntries([...refs.map(r => [r, {agentRuntime: {id: r.startsWith('openai/') ? 'openclaw' : 'claude-cli'}}]),
      ...metered.map(r => [r, {agentRuntime: {id: 'openclaw'}}])]);
    return {
      ...(metered.length ? {models: {providers: {[METERED_PROVIDER]: meteredProvider(metered)}}} : {}),
      ...(refs.some(r => r.startsWith('openai/')) ? {auth: {profiles: {[profile]: {provider: 'openai', mode: 'oauth'}}, order: {openai: [profile]}}} : {}),
      agents: {
        defaults: {model, modelPolicy: policy, utilityModel: '', decisionModel: '', models},
        entries: Object.fromEntries(['mc-agent','mc-chat'].map(id => [id, {model, modelPolicy: policy, utilityModel: '', decisionModel: '', models}]))
      }
    };
  }
  const model = {primary: ROUTE, fallbacks: []};
  const policy = {allow: [ROUTE]};
  return {
    models: {providers: {'minimoi-gateway-mc': {
      baseUrl: 'http://127.0.0.1:4000/v1', apiKey: '${MC_MODEL_GATEWAY_KEY}', api: 'openai-completions',
      models: [{id: 'minimoi-mc-agent', name: 'Master Craftsman gateway', ...GATEWAY_MODEL}]
    }}},
    agents: {defaults: {model, modelPolicy: policy, utilityModel: '', decisionModel: ''}, entries: Object.fromEntries(['mc-agent','mc-chat'].map(id => [id, {model, modelPolicy: policy, utilityModel: '', decisionModel: ''}]))}
  };
}
// The Skill Workshop is OpenClaw's bundled plugin that learns skills in the background after a turn. Its default, "auto", writes
// and archives them by itself. The owner's decision of 25 December: MC proposes, the owner decides. "propose" only saves
// drafts. WORKSHOP_MODE is the one mode MC may start in; openclaw.json sets the same word (a test holds the two together).
// Changing it is an owner's decision. "auto" also needs the gate in the minimoi-tools plugin lifted (WORKSHOP_ACTIONS there).
const WORKSHOP = 'skill-workshop';
const WORKSHOP_MODE = 'propose';
const denied = plugins => Array.isArray(plugins?.deny) && plugins.deny.includes(WORKSHOP);
function workshopApproved(config) {
  const entry = config.plugins?.entries?.[WORKSHOP];
  return denied(config.plugins) || entry?.enabled === false || entry?.config?.autonomous?.mode === WORKSHOP_MODE;
}
// OpenClaw 2026.12.16 obeys plugins.deny and plugins.entries for this plugin only when the file also carries its own marker,
// meta.migrations.skillWorkshopPlugin. Without it, it ignores both, deletes them when the gateway starts, and learns in "auto"
// (src/config/skill-workshop-plugin-migration.ts at v2026.12.16). It writes the marker itself on any `openclaw config` write,
// but only if the file held neither before that write, and it refuses to have the marker set by hand. So on a file without
// the marker the policy must arrive through `config patch`, never be there already. The three functions below hold that.
const workshopRecorded = config => config.meta?.migrations?.skillWorkshopPlugin === true;
// skill_library, the tool that publishes a skill at once, is a second thing OpenClaw does by itself: a file without its marker
// meta.migrations.skillLibraryToolSplit gets the tool added beside skill_workshop in every tool list that a write leaves as it
// was, or at the gateway's start (src/config/skill-library-tool-split-migration.ts, same tag). A list that same write changes
// is left alone. So skill_workshop, too, must arrive through the first patch. Both agents also deny the tool: a deny beats any
// allow. Staging showed it on a new volume on 25 December.
const LIBRARY_TOOL = 'skill_library';
const isLibraryTool = name => typeof name === 'string' && name.trim().toLowerCase() === LIBRARY_TOOL;
// The dotted places where the config lets some agent have skill_library, by name or by not denying it. Empty: nobody can.
function libraryOpenings(config) {
  const found = [], entries = config.agents?.entries || {};
  for (const id of new Set(['mc-agent', 'mc-chat', ...Object.keys(entries)])) {
    const deny = entries[id]?.tools?.deny;
    if (!Array.isArray(deny) || !deny.some(isLibraryTool)) found.push(`agents.entries.${id}.tools.deny (missing there)`);
  }
  const walk = (node, trail) => {
    if (!node || typeof node !== 'object') return;
    for (const [key, value] of Object.entries(node)) {
      if (['allow', 'alsoAllow', 'toolsAllow'].includes(key) && Array.isArray(value) && value.some(isLibraryTool)) found.push([...trail, key].join('.'));
      walk(value, [...trail, key]);
    }
  };
  for (const root of ['tools', 'agents', 'channels', 'gateway']) walk(config[root], [root]);
  return found;
}
// The config a new volume starts from: the image's, without the Skill Workshop's entry and without its tool in any agent's
// list. The first patch then adds both.
function firstConfig(image) {
  const {[WORKSHOP]: _patched, ...entries} = image.plugins.entries;
  const agents = Object.fromEntries(Object.entries(image.agents.entries).map(([id, agent]) => [id, agent.tools?.alsoAllow
    ? {...agent, tools: {...agent.tools, alsoAllow: agent.tools.alsoAllow.filter(t => t !== 'skill_workshop')}} : agent]));
  return {...image, agents: {...image.agents, entries: agents}, plugins: {...image.plugins, entries}};
}
// Before the merge: a file whose Skill Workshop policy OpenClaw would throw away. `config patch` refuses it as well.
function refuseUnrecordedWorkshop(live) {
  if (!workshopRecorded(live) && (denied(live.plugins) || live.plugins?.entries?.[WORKSHOP]))
    throw Error('OpenClaw would ignore the Skill Workshop policy in this file, because meta.migrations.skillWorkshopPlugin is not there: '
      + 'with the gateway stopped, take skill-workshop out of plugins.deny and plugins.entries; the start puts the policy in itself');
}
const GATE_PLUGIN = 'minimoi-tools';
/** Throws unless the plugin that refuses an unwatched review's program will load: propose mode without it has no such rule on a
 *  host without depth proof (specs/mm13-path2.md section 23). It judges the file, not whether the plugin starts. */
function reviewGate(plugins) {
  const off = [
    [plugins?.enabled === false, 'plugins.enabled'], [Array.isArray(plugins?.deny) && plugins.deny.includes(GATE_PLUGIN), 'plugins.deny'],
    [!Array.isArray(plugins?.allow) || !plugins.allow.includes(GATE_PLUGIN), 'plugins.allow'],
    [plugins?.entries?.[GATE_PLUGIN]?.enabled !== true, `plugins.entries.${GATE_PLUGIN}.enabled`],
  ].filter(([wrong]) => wrong).map(([, name]) => name);
  if (off.length) throw Error(`Skill Workshop would run without the plugin that holds its reviews, ${GATE_PLUGIN}: see ${off.join(', ')}`);
}
// After the patch, on the installed file: what the Skill Workshop will do, for the log. Throws if OpenClaw would not obey it.
function workshopState(config) {
  if (!workshopRecorded(config)) throw Error('Skill Workshop policy is not recorded by OpenClaw: meta.migrations.skillWorkshopPlugin is missing, so it would learn on its own');
  if (config.meta.migrations.skillLibraryToolSplit !== true) throw Error('meta.migrations.skillLibraryToolSplit is missing, so OpenClaw would add skill_library to the tool lists itself');
  if (!workshopApproved(config)) throw Error('Skill Workshop is not in its approved mode');
  // The second barrier behind the plugin's gate: without a list of its own, an agent loads every skill it finds, also one nobody shipped.
  for (const [id, agent] of Object.entries(config.agents?.entries || {}))
    if (!Array.isArray(agent?.skills)) throw Error(`agents.entries.${id}.skills is not a list, so this agent would load every skill it finds`);
  if (denied(config.plugins)) return 'denied on this host (plugins.deny); no drafts';
  if (config.plugins.entries[WORKSHOP].enabled === false) return 'disabled; no drafts';
  reviewGate(config.plugins);
  return 'mode ' + WORKSHOP_MODE;
}
// Code mode: on some models OpenClaw lets the model write a small program that calls the tools (specs/mm13-path2.md section 20).
// CODE_ENGINE is the only engine such a program may run on here: OpenClaw's isolated one. Its default, `node`, is by its own
// documentation not a security boundary. If the engine cannot load, OpenClaw fails the run and never falls back to the other
// (src/agents/code-mode-executor.ts, v2026.12.16), so the setting is all there is to check. MC and CoS have the same words here.
const CODE_ENGINE = 'quickjs';
/** The engine's name, for the log. Throws, with the names of the settings and never a value, if any agent's code mode could run on
 *  another engine: nothing set counts as another, and an agent's own setting beats the general one. It does not ask whether code mode is on. */
function codeEngine(config) {
  const own = Object.entries(config.agents?.entries || {}).filter(([, agent]) => {
    const setting = agent?.tools?.codeMode;
    return setting && typeof setting === 'object' && Object.hasOwn(setting, 'executor') && setting.executor !== CODE_ENGINE;
  }).map(([id]) => `agents.entries.${id}.tools.codeMode.executor`);
  const wrong = [...(config.tools?.codeMode?.executor === CODE_ENGINE ? [] : ['tools.codeMode.executor']), ...own];
  if (wrong.length) throw Error('Code mode could run on an engine that is not isolated: must be ' + CODE_ENGINE + ': ' + wrong.join(', '));
  return CODE_ENGINE;
}
// The two plugin lists of the merged config, from the image's policy and the live config. Both are unions, so what a sign-in
// allowed and what someone denied by hand stay: a host's deny beats the image's allow. What the image denies is taken out of
// allow. It does not check that list; start.sh does. No deny anywhere: no deny key, so an unchanged config stays unchanged.
function pluginLists(image, live) {
  const union = key => [...new Set([...(image.plugins?.[key] || []), ...(live.plugins?.[key] || [])])];
  const imageDenies = image.plugins?.deny || [], deny = union('deny');
  return {allow: union('allow').filter(p => !imageDenies.includes(p)), ...(deny.length ? {deny} : {})};
}
// Throws, with names and never values, on a config outside MC's policy. The checks on skills and on code mode's engine come first
// because they hold in every mode, the legacy plan included, where the model checks return early.
function validate(config, env) {
  if (!workshopApproved(config)) throw Error('Skill Workshop could change skills on its own: plugins.entries.skill-workshop.config.autonomous.mode must be '
    + WORKSHOP_MODE + ', or plugins.deny must name skill-workshop');
  const openings = libraryOpenings(config);
  if (openings.length) throw Error('An agent could publish skills with skill_library: every agent must deny it and no list may allow it; see ' + openings.join(', '));
  codeEngine(config);
  if (mode(env) === 'plan') {
    if (!env.MC_PLAN_MODEL) return; // preserve legacy plan behavior until explicitly selected
    const wanted = overlay(env);
    if (!isDeepStrictEqual(config.models?.providers || {}, wanted.models?.providers || {})) throw Error('Remove custom API providers before selecting a plan');
    for (const p of Object.values(config.auth?.profiles || {})) if (p.mode === 'api_key') throw Error('API-key auth profile forbidden');
    if (config.agents?.defaults?.imageModel?.primary || (config.agents?.defaults?.imageModel?.fallbacks || []).length) throw Error('Separate image model forbidden in explicit plan mode');
    for (const a of [config.agents?.defaults, ...Object.values(config.agents?.entries || {})]) {
      if (a?.model?.primary !== primaryRef(env) || (a.model.fallbacks || []).length ||
          !isDeepStrictEqual(a.modelPolicy?.allow, wanted.agents.defaults.modelPolicy.allow) || a.utilityModel || a.decisionModel)
        throw Error('Unexpected plan model route or fallback');
    }
    if (Object.keys(config.agents?.entries || {}).sort().join(',') !== 'mc-agent,mc-chat') throw Error('Unexpected MC agent entry');
    for (const [ref, runtime] of Object.entries(wanted.agents.defaults.models)) {
      for (const a of [config.agents.defaults, ...Object.values(config.agents.entries)]) {
        if (!isDeepStrictEqual(a.models?.[ref], runtime)) throw Error('Unexpected subscription runtime');
      }
    }
    const chat = config.agents.entries['mc-chat'].tools || {};
    if (!(chat.deny || []).includes('group:runtime') || chat.fs?.workspaceOnly !== true) throw Error('The conversation lane must have no shell and workspace-only files');
    if (planRoutes(env).some(r => r.startsWith('openai/'))) {
      if (!isDeepStrictEqual(config.auth?.order?.openai, [env.MC_PLAN_AUTH_PROFILE]) ||
          !isDeepStrictEqual(config.auth?.profiles?.[env.MC_PLAN_AUTH_PROFILE], {provider:'openai',mode:'oauth'}))
        throw Error('OpenAI must use only the selected subscription profile');
    }
    return;
  }
  const p = config.models?.providers || {};
  if (Object.keys(p).length !== 1 || !isDeepStrictEqual(p['minimoi-gateway-mc'], overlay(env).models.providers['minimoi-gateway-mc'])) throw Error('Unexpected MC gateway provider configuration');
  const entries = config.agents?.entries || {};
  if (Object.keys(entries).sort().join(',') !== 'mc-agent,mc-chat') throw Error('Unexpected MC agent entry');
  for (const a of [config.agents?.defaults, ...Object.values(entries)]) {
    if (a?.model?.primary !== ROUTE || (a.model.fallbacks || []).length || JSON.stringify(a.modelPolicy?.allow) !== JSON.stringify([ROUTE]) || a.utilityModel || a.decisionModel) throw Error('Unexpected MC model route or fallback');
  }
  for (const p of Object.values(config.auth?.profiles || {})) if (p.mode === 'api_key') throw Error('API-key auth profile forbidden');
}
// Turning Grok off: a live config keeps what an earlier start patched in, and a plan start refuses any API provider. This
// takes it out of `live` and returns the patch that removes it (null deletes a key). Nothing to remove: null, no patch.
function retire(live, env) {
  if (mode(env) !== 'plan' || !env.MC_PLAN_MODEL || meteredRoutes(env).length || failoverRoutes(env).length) return null;
  if (!live.models?.providers?.[METERED_PROVIDER]) return null;
  delete live.models.providers[METERED_PROVIDER];
  const patch = {models: {providers: {[METERED_PROVIDER]: null}}, agents: {defaults: {models: {}}, entries: {}}};
  const stale = (a, into) => {
    for (const ref of Object.keys(a?.models || {})) if (ref.startsWith(METERED_PROVIDER + '/')) { delete a.models[ref]; into[ref] = null; }
  };
  stale(live.agents?.defaults, patch.agents.defaults.models);
  for (const [name, a] of Object.entries(live.agents?.entries || {})) stale(a, (patch.agents.entries[name] = {models: {}}).models);
  return patch;
}
// Settings an earlier image put in the live config and this image's OpenClaw (the Dockerfile's pin) rejects as unrecognized
// (specs/mm13-path2.md section 20). One of them is enough for `openclaw config patch`, `config unset` and `config validate`
// to refuse the whole file, so MC cannot start. '*' stands for every key at that level. Add a path here in the same change
// that drops it from openclaw.json; a path the image still sets must never be listed. If OpenClaw moved the setting, put its
// meaning in the new place in that same change: skills.workshop is now the plugin policy above. The list lives in this
// file, not a module of its own, because every way MC's files reach a host already carries this one.
const RETIRED_SETTINGS = [
  ['agents', 'defaults', 'compaction', 'mode'],
  ['agents', 'entries', '*', 'heartbeat'],
  ['skills', 'workshop']
];
// Takes the listed settings out of `config` in place and returns their dotted names, never their values. Everything else
// stays, the emptied parent included. Nothing listed is there: an empty list.
function removeRetired(config, paths = RETIRED_SETTINGS) {
  const removed = [];
  const isObj = v => v && typeof v === 'object' && !Array.isArray(v);
  const walk = (node, [key, ...rest], trail) => {
    if (!isObj(node)) return;
    for (const k of key === '*' ? Object.keys(node) : [key]) {
      if (!Object.hasOwn(node, k)) continue;
      if (rest.length) walk(node[k], rest, [...trail, k]);
      else { delete node[k]; removed.push([...trail, k].join('.')); }
    }
  };
  for (const path of paths) walk(config, path, []);
  return removed;
}
// The JSON `text` without the listed settings: their members are cut out, every other character stays as it was written.
// Not JSON.stringify of the parsed config, which rewrites what it cannot hold: 9007199254740993 comes back as ...992, 1e400
// as null, -0 as 0, and of a repeated key only the last is left. `text` must already have passed JSON.parse; this checks nothing.
function cutRetired(text, paths = RETIRED_SETTINGS) {
  let at = 0;
  const take = re => { re.lastIndex = at; const [found] = re.exec(text); at = re.lastIndex; return found; };
  const value = wanted => {
    if (text[at] === '"') return take(/"[^"\\]*(?:\\.[^"\\]*)*"/y);
    if (text[at] !== '{' && text[at] !== '[') return take(/[^\s,\]}]+/y);
    const isObject = text[at] === '{';
    let out = text[at++] + take(/\s*/y), gap = '', kept = 0;
    while (text[at] !== '}' && text[at] !== ']') {
      const from = at;
      let rest = [];
      if (isObject) {
        const key = JSON.parse(value([]));       // decoded: a key may be written with escapes
        rest = wanted.filter(p => p[0] === '*' || p[0] === key).map(p => p.slice(1));
        take(/\s*:\s*/y);
      }
      const member = text.slice(from, at) + value(rest);
      if (!rest.some(p => !p.length)) out += (kept++ ? gap : '') + member;
      gap = take(/\s*,?\s*/y);                  // the comma before the next member, or the space before the closing bracket
    }
    return out + gap + text[at++];
  };
  return take(/\s*/y) + value(paths) + text.slice(at);
}
// The same on the live file. Only for a stopped gateway: a running one takes an outside write for an accident and puts its
// own copy back. The file is replaced whole (temporary file beside it, then rename), with its owner and mode kept, and is
// not written at all when nothing is there to remove, whatever else it holds. Throws, with the file as it was, if it is not a
// JSON object, would have to be rewritten but is not valid UTF-8 (decoding replaces the bad bytes, so they would be lost),
// or cannot be replaced. The parser's own message is withheld: it quotes the file, which may hold credentials.
function retireSettings(file) {
  let bytes, text, config;
  try { bytes = fs.readFileSync(file); text = bytes.toString('utf8'); config = JSON.parse(text); } catch (e) {
    throw Error(e instanceof SyntaxError ? 'the live config is not valid JSON' : 'the live config cannot be read (' + e.code + ')');
  }
  if (!config || typeof config !== 'object' || Array.isArray(config)) throw Error('the live config is not a JSON object');
  const removed = removeRetired(config);
  if (!removed.length) return removed;
  if (!Buffer.from(text, 'utf8').equals(bytes)) throw Error('the live config is not valid UTF-8, so it cannot be rewritten without loss');
  const rewritten = cutRetired(text);
  let same = false;                              // two independent removals must agree before anything is written
  try { same = isDeepStrictEqual(JSON.parse(rewritten), config); } catch { /* refused below, without the parser's message */ }
  if (!same) throw Error('the retired settings could not be cut out of the live config cleanly');
  const {uid, gid, mode: bits} = fs.statSync(file);
  const tmp = `${file}.retire.${process.pid}`;
  fs.rmSync(tmp, {force: true});                 // a start killed here leaves one, and a container's process ids repeat
  try {
    const fd = fs.openSync(tmp, 'wx', 0o600);
    try {
      fs.writeFileSync(fd, rewritten);
      fs.fchownSync(fd, uid, gid);
      fs.fchmodSync(fd, bits & 0o7777);
      fs.fsyncSync(fd);
    } finally { fs.closeSync(fd); }
    fs.renameSync(tmp, file);
  } catch (e) {
    fs.rmSync(tmp, {force: true});
    throw Error('the live config cannot be replaced (' + e.code + ')');
  }
  return removed;
}
module.exports = {WORKSHOP_MODE, CODE_ENGINE, codeEngine, firstConfig, refuseUnrecordedWorkshop, workshopState, pluginLists, RETIRED_SETTINGS, removeRetired, retireSettings, mode, overlay, validate, planRoutes, meteredRoutes, primaryRef, failoverRoutes, retire, claudeSettings, ROUTE};
if (require.main === module) {
  try { mode(process.env); } catch (e) { console.error(e.message); process.exit(78); }
}
