#!/usr/bin/env node
/* CoS on a subscription, only where a host asks for it: COS_RUNTIME_MODEL_ACCESS=plan. Every other host keeps the pinned
 * gateway config unchanged. In plan mode the model allowlist holds subscription models, there are no config fallbacks,
 * and the gateway provider is gone, unless a host names one of the two exceptions below. CoS's web search keeps its own key, a separate service.
 * The one exception is a host's explicit COS_METERED_ROUTES: Grok tiers an owner may choose per conversation, pay per use.
 * They are allowed, never a fallback, in either mode, and only with the capped-key proof below: a Grok
 * turn never spends on the master key. Without the proof the route isn't there, and CoS still starts. In plan mode a host
 * may name one of them as the runtime's default with COS_PRIMARY_ROUTE; a turn with a route still runs on that route.
 * COS_FAILOVER_ROUTES names a route's declared API target (core/model_routes catalogue, failover). Allowed
 * in plan mode only and never a config fallback: MiniMoi decides a switch from the turn's signal and tool evidence. It needs
 * proof CoS holds its own capped key, never the master key: the key file, or COS_GATEWAY_KEY_CAPPED=1 where a host passes
 * its own key by environment. A key file holding the master key isn't proof. Without that proof there is no target, so no
 * switch; CoS still starts.
 * It also holds what CoS may do on her own (specs/mm13-path2.md section 21): `background` refuses a start in which she could
 * change a skill, or spend a model turn on a schedule, by herself, or run a program of the model's on an engine that is not isolated. `keep-deny` carries a host's "no" to the Skill Workshop
 * over the file the start replaces. Both live here because every way CoS's files reach a host already carries this file. */
'use strict';
const fs = require('node:fs');
const PRIMARY = /^openai\/[a-zA-Z0-9._-]+$/;
const REF = /^(?:openai|anthropic)\/[a-zA-Z0-9._-]+$/;   // Claude (#962) only beside the default, and only through its own CLI
const isClaude = ref => ref.startsWith('anthropic/');
const METERED = /^minimoi-gateway\/minimoi-xai-(?:strong|strong-deep|strong-light|mid|low)$/;
const GATEWAY = 'minimoi-gateway';
const CLAUDE_KEYS = ['ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'CLAUDE_CODE_OAUTH_TOKEN'];

function meteredRoutes(env) {
  const refs = String(env.COS_METERED_ROUTES || '').split(',').map(s => s.trim()).filter(Boolean);
  if (new Set(refs).size !== refs.length || refs.some(r => !METERED.test(r))) throw Error('COS_METERED_ROUTES must name minimoi-xai tiers');
  return refs;
}

const FAILOVER = /^minimoi-gateway\/minimoi-(?:openai|anthropic)-(?:strong|mid|low)$/;
// This runs before apply-config.sh swaps the key file into MINIMOI_MODEL_GATEWAY_KEY, so that variable still holds the
// master key here, and a key file equal to it is not a capped key.
function cappedKey(env) {
  if (env.COS_GATEWAY_KEY_CAPPED === '1') return true;
  try {
    const key = fs.readFileSync(env.COS_GATEWAY_KEY_FILE || '/run/cos-key/key', 'utf8').split('\n')[0].trim();
    return /^sk-[A-Za-z0-9_-]{16,200}$/.test(key) && key !== env.MINIMOI_MODEL_GATEWAY_KEY;
  } catch { return false; }
}
function offeredRoutes(env) {
  const refs = meteredRoutes(env);
  return refs.length && cappedKey(env) ? refs : [];
}
function failoverRoutes(env) {
  const refs = String(env.COS_FAILOVER_ROUTES || '').split(',').map(s => s.trim()).filter(Boolean);
  if (new Set(refs).size !== refs.length || refs.some(r => !FAILOVER.test(r))) throw Error('COS_FAILOVER_ROUTES must name OpenAI or Anthropic API tiers');
  return cappedKey(env) ? refs : [];
}

function meteredModels(refs) {
  return refs.map(r => r.split('/')[1]).map(id => ({id, name: id, input: ['text', 'image'], contextWindow: 131072, maxTokens: 8192,
    compat: {supportsPromptCacheKey: true}}));   // OpenClaw sends its session cache key; the gateway keeps xAI warm (#553)
}

function gatewayProvider(refs) {
  return {baseUrl: 'http://model-gateway:4000/v1', apiKey: '${MINIMOI_MODEL_GATEWAY_KEY}', api: 'openai-completions', models: meteredModels(refs)};
}

// A gateway host keeps its pinned role as every agent's primary; the tiers are only added to what may be asked for.
function offerOnGateway(config, refs) {
  const out = JSON.parse(JSON.stringify(config));
  out.models.providers[GATEWAY].models.push(...meteredModels(refs));
  for (const a of [out.agents.defaults, ...Object.values(out.agents.entries)]) {
    if ((a.model.fallbacks || []).length) throw Error('Unexpected model fallback');
    a.modelPolicy.allow.push(...refs);
  }
  return out;
}

function routes(env) {
  const primary = env.COS_PLAN_MODEL;
  const refs = [primary, ...String(env.COS_PLAN_ROUTES || '').split(',').map(s => s.trim()).filter(Boolean)];
  const unique = [...new Set(refs)];
  if (!PRIMARY.test(String(primary)) || unique.some(r => !REF.test(String(r)))) throw Error('COS plan routes must be subscription models, the default one of OpenAI\'s');
  // Claude Code would use a key before the plan's sign-in, and spend on it without a word.
  if (unique.some(isClaude) && CLAUDE_KEYS.some(k => env[k])) throw Error('No Anthropic key may sit beside the Claude plan');
  return unique;
}

function primaryRef(env, offered) {
  const chosen = String(env.COS_PRIMARY_ROUTE || '').trim();
  if (!chosen) return routes(env)[0];
  if (!METERED.test(chosen) || !meteredRoutes(env).includes(chosen)) throw Error('COS_PRIMARY_ROUTE must be one of COS_METERED_ROUTES');
  return offered.includes(chosen) ? chosen : routes(env)[0];        // no capped-key proof: the route isn't there
}

function apply(config, env) {
  const offered = offeredRoutes(env);
  if ((env.COS_RUNTIME_MODEL_ACCESS || 'gateway') === 'gateway') return offered.length ? offerOnGateway(config, offered) : config;
  if (env.COS_RUNTIME_MODEL_ACCESS !== 'plan') throw Error('Unknown COS model access');
  const metered = [...offered, ...failoverRoutes(env)];
  const profile = env.COS_PLAN_AUTH_PROFILE;
  if (!profile || !profile.startsWith('openai:')) throw Error('Explicit OpenAI OAuth profile required');
  const refs = routes(env), model = {primary: primaryRef(env, offered), fallbacks: []}, modelPolicy = {allow: [...refs, ...metered]};
  const models = Object.fromEntries([...refs, ...metered].map(r => [r, {agentRuntime: {id: isClaude(r) ? 'claude-cli' : 'openclaw'}}]));
  const out = JSON.parse(JSON.stringify(config));
  delete out.models;
  if (metered.length) out.models = {providers: {[GATEWAY]: gatewayProvider(metered)}};
  out.auth = {profiles: {[profile]: {provider: 'openai', mode: 'oauth'}}, order: {openai: [profile]}};
  Object.assign(out.agents.defaults, {model, modelPolicy, models, thinkingDefault: 'high'});
  for (const entry of Object.values(out.agents.entries)) Object.assign(entry, {model, modelPolicy, models});
  validate(out, env);
  return out;
}

function validate(config, env) {
  const metered = [...offeredRoutes(env), ...failoverRoutes(env)], refs = routes(env), allow = [...refs, ...metered];
  const providers = config.models?.providers || {};
  if (JSON.stringify(providers) !== JSON.stringify(metered.length ? {[GATEWAY]: gatewayProvider(metered)} : {})) throw Error('No API provider may remain in plan mode');
  for (const a of [config.agents.defaults, ...Object.values(config.agents.entries)]) {
    if (a.model?.primary !== primaryRef(env, offeredRoutes(env)) || (a.model.fallbacks || []).length || JSON.stringify(a.modelPolicy?.allow) !== JSON.stringify(allow))
      throw Error('Unexpected plan model route or fallback');
  }
  for (const [ref, m] of Object.entries(config.agents.defaults.models || {})) if (isClaude(ref) && m.agentRuntime?.id !== 'claude-cli') throw Error('Claude may only run through its own CLI');
  for (const p of Object.values(config.auth?.profiles || {})) if (p.mode !== 'oauth') throw Error('Only a signed-in plan profile is allowed');
}

/** Claude's own tools are refused for CoS exactly as for MC: MC's list and hook, from MC's own file, which this image carries.
 *  Null where no Claude route is named. apply-config.sh writes it beside the sign-in. */
function claudeSettings(env, mc = process.env.COS_MC_MODEL_ACCESS || '/opt/minimoi/cos-agent-a/mc-model-access.cjs') {
  const ref = env.COS_RUNTIME_MODEL_ACCESS === 'plan' && routes(env).find(isClaude);
  if (!ref) return null;
  const s = require(mc).claudeSettings({MC_RUNTIME_MODEL_ACCESS: 'plan', MC_PLAN_MODEL: ref});
  if (!s?.permissions?.deny?.length || !s.hooks?.PreToolUse?.length) throw Error("The block on Claude's own tools is missing");
  return JSON.parse(JSON.stringify(s).replaceAll('outside MC governed tools. Use the mcp__openclaw__minimoi_ tools.', 'outside CoS governed tools. Use the mcp__openclaw__ tools.'));
}

// OpenClaw's bundled plugin that looks back on a conversation and learns skills. Its default, "auto", writes and archives them by
// itself. The owner's decision of 25 December, for CoS as for MC: she proposes, he decides. "propose" only saves drafts.
// WORKSHOP_MODE is the one mode she may start in. It is MC's constant of the same name (docker/mc-agent-container/model-access.cjs):
// two images that share no file, so tests/cos/test_cos_skill_workshop.py holds the two words together.
const WORKSHOP = 'skill-workshop';
const WORKSHOP_MODE = 'propose';
const denied = config => Array.isArray(config.plugins?.deny) && config.plugins.deny.includes(WORKSHOP);
const GATE_PLUGIN = 'cos-bound';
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

/** What the Skill Workshop will do on this config, for the log. Throws, with names and never values, unless it can only propose or
 *  is off. It judges the file; it can't see what a running gateway changes later.
 *  OpenClaw 2026.12.16 obeys the policy, a deny included, only in a file that carries its marker skillWorkshopPlugin; from one
 *  without it, it deletes the policy when the gateway starts and learns in "auto" (src/config/skill-workshop-plugin-migration.ts).
 *  Without the marker skillLibraryToolSplit it gives every agent that has skill_workshop a second tool, skill_library, which
 *  publishes skills at once (src/config/skill-library-tool-split-migration.ts). */
function workshopState(config) {
  const marks = config.meta?.migrations || {}, entry = config.plugins?.entries?.[WORKSHOP];
  for (const mark of ['skillWorkshopPlugin', 'skillLibraryToolSplit'])
    if (marks[mark] !== true) throw Error('OpenClaw would not keep the Skill Workshop policy: meta.migrations.' + mark + ' is missing');
  // The second barrier behind the plugin's gate: without a list of its own, an agent loads every skill it finds, also one nobody shipped.
  for (const [id, agent] of Object.entries(config.agents?.entries || {}))
    if (!Array.isArray(agent?.skills)) throw Error(`agents.entries.${id}.skills is not a list, so this agent would load every skill it finds`);
  if (denied(config)) return 'denied on this host (plugins.deny); no drafts';
  if (entry?.enabled === false) return 'disabled; no drafts';
  if (entry?.config?.autonomous?.mode !== WORKSHOP_MODE)
    throw Error('Skill Workshop could change skills on its own: plugins.entries.skill-workshop.config.autonomous.mode must be ' + WORKSHOP_MODE);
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

/** Throws if this config could start a model turn on a schedule. In OpenClaw 2026.12.16 a heartbeat is an
 *  ordinary scheduled job, and a `heartbeat` setting is only read to make one. So none may be there, and cron.enabled false keeps
 *  every job from running. */
function scheduleOff(config) {
  const agents = config.agents || {};
  for (const [name, agent] of [['defaults', agents.defaults], ...Object.entries(agents.entries || {})])
    if (agent && Object.hasOwn(agent, 'heartbeat')) throw Error('heartbeat is set for ' + name + ': this OpenClaw would make a scheduled job of it');
  if (config.cron?.enabled !== false) throw Error('cron.enabled must be false: scheduled jobs would run model turns');
  if (config.plugins?.entries?.['memory-core']?.config?.dreaming?.enabled !== false) throw Error('memory-core dreaming must be disabled');
}

/** The names of the enabled jobs in OpenClaw's state database, read only. No database yet, or none of its job table: no jobs. */
function enabledJobs(file) {
  if (!fs.existsSync(file)) return [];
  const {DatabaseSync} = require('node:sqlite');
  const db = new DatabaseSync(file, {readOnly: true});
  try {
    if (!db.prepare("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'cron_jobs'").get()) return [];
    return db.prepare('SELECT name FROM cron_jobs WHERE enabled <> 0 ORDER BY name').all().map(row => row.name);
  } finally { db.close(); }
}

/** The image's config with the live file's deny of the Skill Workshop, if it has one: the start replaces the whole file, and an
 *  operator's "no" on one host must outlive that, as it does for MC. Nothing else of the live file is taken over. */
function keepDeny(image, live) {
  if (!denied(live) || denied(image)) return image;
  return {...image, plugins: {...image.plugins, deny: [...(image.plugins.deny || []), WORKSHOP]}};
}

function readConfig(file) {
  try { return JSON.parse(fs.readFileSync(file, 'utf8')); }
  catch { throw Error('not valid JSON: ' + file); }       // never the parser's words: they can quote the file
}
function writeConfig(file, config) {
  const tmp = `${file}.plan.${process.pid}`;
  fs.writeFileSync(tmp, JSON.stringify(config, null, 2) + '\n', {mode: 0o600});
  fs.renameSync(tmp, file);
}
const COMMANDS = {
  // background <config> <state database>: refuse, or say what the Skill Workshop will do and which engine runs code mode
  background([file, database]) {
    const config = readConfig(file), workshop = workshopState(config);
    scheduleOff(config);
    const engine = codeEngine(config);
    let jobs;
    try { jobs = enabledJobs(database); } catch (e) { throw Error('the scheduled jobs could not be read (' + (e.code || e.name) + ')'); }
    if (jobs.length) throw Error('scheduled jobs are enabled: ' + jobs.join(', '));
    console.log('Skill Workshop: ' + workshop + '; no heartbeat, no scheduled jobs; code mode engine ' + engine);
  },
  // claude-settings <file>: the block on Claude's own tools, where a host names a Claude route; otherwise nothing
  'claude-settings'([file]) {
    const s = claudeSettings(process.env);
    if (!s) return;
    fs.writeFileSync(file, JSON.stringify(s, null, 2) + '\n', {mode: 0o600});
    console.error('cos-agent-a: Claude on the plan is offered; its own tools are refused');
  },
  // keep-deny <live config> <the image's copy that will replace it>
  'keep-deny'([live, copy]) {
    const image = readConfig(copy), out = keepDeny(image, readConfig(live));
    if (out !== image) writeConfig(copy, out);
  },
};

if (require.main === module) {
  const [verb, ...rest] = process.argv.slice(2);
  if (Object.hasOwn(COMMANDS, verb)) {
    try { COMMANDS[verb](rest); } catch (e) { console.error('cos-agent-a: ' + e.message); process.exit(1); }
  } else writeConfig(verb, apply(JSON.parse(fs.readFileSync(verb, 'utf8')), process.env));
}
module.exports = {claudeSettings, WORKSHOP_MODE, CODE_ENGINE, codeEngine, workshopState, scheduleOff, enabledJobs, keepDeny, apply, validate, routes, meteredRoutes, offeredRoutes, failoverRoutes};
