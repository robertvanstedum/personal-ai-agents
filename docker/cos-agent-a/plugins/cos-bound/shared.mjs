/** Shared with MC's minimoi-tools plugin, copied verbatim (tests/cos/test_cos_bound_plugin.py fails if they drift).
 * The run sealer, the refusal line, the rule for background reviews, the skills-folder rule, the credential reader and the bounded JSON reader. */
import {openSync, closeSync, fstatSync, readSync, lstatSync, constants} from 'node:fs';
import {createHash, createHmac, randomBytes, timingSafeEqual} from 'node:crypto';
import {createRequire} from 'node:module';
import {homedir} from 'node:os';
import {posix} from 'node:path';
import {fileURLToPath} from 'node:url';

const MAX_BYTES = 65536;
const MAX_ARGUMENT_BYTES = 128 * 1024;

export const SEAL = '__minimoi_run';
export const RUN_ID = /^chatcmpl_[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
// The host's id for one call. Code mode (the ChatGPT route) nests a call as tool_search_code:<parent>:<tool>:<n>, which can
// pass 128. Same characters; the whole id binds the seal and the replay record. The listener keeps its own limit.
export const CALL_ID = /^[A-Za-z0-9_.:-]{1,256}$/;
const BACKEND_CALL_ID = /^[A-Za-z0-9_.:-]{1,128}$/;
/** The id the listener records: the host's own when it fits, else its digest. Same id, same value. */
export function backendCallId(toolCallId) {
  return BACKEND_CALL_ID.test(toolCallId) ? toolCallId : 'sha256:' + createHash('sha256').update(toolCallId).digest('hex');
}

// Every action of OpenClaw 2026.12.16's two skill tools. The action comes from the model, so only a word on this list is logged.
const SKILL_ACTIONS = new Set(['list', 'view', 'create', 'patch', 'write_file', 'remove_file', 'archive', 'restore', 'draft', 'discard',
  'read', 'update', 'share', 'unshare', 'transfer', 'activate', 'remove', 'rollback']);
/** One log line for each tool call a before_tool_call rule refuses: the tool, the action if it is a skill tool, the rule, and
 *  whether the run is named as a Skill Workshop review (specs/mm13-path2.md section 20). Names only: never an argument, a text, an
 *  id or a session key; a word that is no known action is logged as "other". code_mode tells the exec that runs the model's
 *  own code, inside which the other tools are called, from the shell. Never throws. */
export function refusalLog(plugin, write = line => console.warn(line)) {
  return (rule, event, ctx) => {
    try {
      const tool = event?.toolName, run = ctx?.runId ?? event?.runId;
      const line = {tool: typeof tool === 'string' && /^[A-Za-z0-9_.:-]{1,80}$/.test(tool) ? tool : 'unnamed'};
      if (tool === 'skill_workshop' || tool === 'skill_library') {
        const action = event.params?.action;
        line.action = action === undefined ? 'none' : SKILL_ACTIONS.has(action) ? action : 'other';
      }
      if (event?.toolKind === 'code_mode_exec') line.code_mode = true;
      write(`${plugin}: tool call refused ${JSON.stringify({...line, rule, review: typeof run === 'string' && run.startsWith('skill-workshop-review:')})}`);
    } catch { /* a report never changes the refusal */ }
  };
}

// The rules that hold with depth proof off too come from the file that has the depth-proof rules (each Dockerfile names it).
const PROOF_RULES = '../../../../core/model_routes/runtime_proof.cjs';
export const proofRules = () => createRequire(import.meta.url)(process.env.MINIMOI_RUNTIME_PROOF_MODULE || PROOF_RULES);
/** A before_tool_call handler that asks the rule for background reviews first, then `rest`. For hosts without depth proof, where
 *  nothing else stops an unwatched review from running a program (specs/mm13-path2.md section 23). No setting turns it off. If the
 *  rule cannot be loaded, every call of a review is refused; other calls are not touched. */
export function reviewFirst(rest, report, load = proofRules) {
  let rule;
  try { rule = load().reviewCall; } catch { /* refused below */ }
  if (typeof rule !== 'function') rule = (event, ctx) =>
    [ctx?.runId, event?.runId, ctx?.sessionKey, event?.sessionKey].some(id => typeof id === 'string' && id.includes('skill-workshop-review'))
      ? {rule: 'review_rule_missing', blockReason: 'The rule for background reviews could not be loaded, so this review may call nothing'} : undefined;
  return (event, ctx) => {
    const refusal = rule(event, ctx);
    if (!refusal) return rest(event, ctx);
    report(refusal.rule, event, ctx);
    return {block: true, blockReason: refusal.blockReason};
  };
}

// Skill folders (specs/mm13-path2.md section 20). The names OpenClaw 2026.12.16 loads skills from, wherever its loader puts them:
// a workspace's skills and .agents/skills, the state folder's skills and plugin-skills, an agent's workshop-skills, and the
// program's own skills and custodian-skills. Only below these homes, so that a code checkout elsewhere may have a folder called
// skills. /proc is one because it reaches every other folder under a second name.
const SKILL_FOLDERS = new Set(['skills', 'workshop-skills', 'plugin-skills', 'custodian-skills']);
const SKILL_HOMES = [process.env.OPENCLAW_STATE_DIR, `${homedir()}/.openclaw`, `${homedir()}/.agents`, '/home/node', '/app', '/proc']
  .filter(p => typeof p === 'string' && p.startsWith('/')).map(p => posix.join(p, '/')).filter(p => p !== '/');
const PATCH_TARGET = /^\*\*\* (?:Add File|Update File|Delete File|Move to): (.*)$/s;           // s: a line may hold other line-break characters
// Reads a path the way OpenClaw's file tools do (@ prefix, file:// address, ~, then a normalization without looking at the disk).
// The hook is not told the working folder, so a relative path counts as inside a home.
const inSkillFolder = raw => {
  let p = raw.startsWith('@') ? raw.slice(1) : raw;
  if (/^file:\/\//i.test(p)) try { p = fileURLToPath(p); } catch { /* no valid address: OpenClaw takes it as a relative path */ }
  if (p === '~' || p.startsWith('~/')) p = homedir() + p.slice(1);
  p = posix.normalize(p);
  return p.split('/').some(part => SKILL_FOLDERS.has(part.toLowerCase())) && (!p.startsWith('/') || SKILL_HOMES.some(home => p.startsWith(home)));
};
/** True if this call is write, edit or apply_patch and one of its targets is a skills folder or lies in one. Every target of a
 *  patch counts: added, changed, deleted, moved to. When in doubt it says true. It does not see a shell's writes, and it does not
 *  follow symbolic links: neither file tool can make one, and who has a shell needs none. Never throws. */
export function writesSkillFolder(event) {
  const tool = typeof event?.toolName === 'string' ? event.toolName.trim().toLowerCase().replaceAll('-', '_') : '';
  const params = event?.params ?? {};
  const targets = [];
  if (tool === 'write' || tool === 'edit') targets.push(params.path, params.file_path, params.filePath);
  else if (tool === 'apply_patch') {
    // OpenClaw trims a header line before it reads it, so an indented one counts here too.
    for (const line of (typeof params.input === 'string' ? params.input : '').split(/\r?\n/)) targets.push(line.trim().match(PATCH_TARGET)?.[1]);
    if (Array.isArray(event.derivedPaths)) targets.push(...event.derivedPaths);   // OpenClaw's own reading, with the working folder
  }
  return targets.some(target => typeof target === 'string' && inSkillFolder(target));
}

export function runSealer(key = randomBytes(32)) {
  if (!Buffer.isBuffer(key) || key.length < 32) throw new Error('MiniMoi run seal key invalid');
  const mac = (run, call, agent, session) =>
    createHmac('sha256', key).update(JSON.stringify(['minimoi-run/1', run, call, agent, session])).digest('base64url');
  return Object.freeze({
    /** Hook side: params with this call's seal (any seal the model supplied is replaced), or null when the
     *  host did not supply a complete identity. */
    seal(params, {runId, toolCallId, agentId, sessionKey}) {
      if (typeof runId !== 'string' || !RUN_ID.test(runId) || typeof toolCallId !== 'string' || !CALL_ID.test(toolCallId)
          || typeof agentId !== 'string' || typeof sessionKey !== 'string' || !sessionKey) return null;
      const base = params && typeof params === 'object' && !Array.isArray(params) ? params : {};
      const {[SEAL]: _dropped, ...rest} = base;
      return {...rest, [SEAL]: {run: runId, call: toolCallId, mac: mac(runId, toolCallId, agentId, sessionKey)}};
    },
    /** Execute side: {run, args} with the seal removed, or null unless the seal was made by this process for
     *  exactly this call, agent and session. */
    open(args, {toolCallId, agentId, sessionKey}) {
      if (!args || typeof args !== 'object' || Array.isArray(args) || !Object.hasOwn(args, SEAL)) return null;
      const {[SEAL]: s, ...rest} = args;
      if (!s || typeof s !== 'object' || Array.isArray(s) || Object.keys(s).sort().join() !== 'call,mac,run') return null;
      if (typeof s.run !== 'string' || !RUN_ID.test(s.run) || s.call !== toolCallId || typeof s.mac !== 'string') return null;
      const want = Buffer.from(mac(s.run, s.call, agentId, sessionKey));
      const got = Buffer.from(s.mac);
      if (want.length !== got.length || !timingSafeEqual(want, got)) return null;
      return {run: s.run, args: rest};
    },
  });
}

export function tokenFromFile(path) {
  let fd;
  try {
    if (typeof path !== 'string' || !path.startsWith('/')) throw Error();
    // Owner-controlled configuration outside the model's workspace. Refuse symlinked ancestors and file.
    const parts = path.split('/');
    if (parts.some((part, i) => i > 0 && (!part || part === '.' || part === '..'))) throw Error();
    for (let i = 2; i < parts.length; i++) {
      const parent = lstatSync(parts.slice(0, i).join('/'));
      if (!parent.isDirectory() || parent.isSymbolicLink()) throw Error();
    }
    fd = openSync(path, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
    const stat = fstatSync(fd);
    if (!stat.isFile() || stat.uid !== process.getuid() || stat.nlink !== 1 || (stat.mode & 0o077) !== 0
        || stat.size < 32 || stat.size > 257) throw Error();
    const bytes = Buffer.alloc(258);
    const length = readSync(fd, bytes, 0, bytes.length, 0);
    const token = bytes.subarray(0, length).toString('utf8').replace(/\n$/, '');
    if (!/^[A-Za-z0-9_-]{32,256}$/.test(token)) throw Error();
    return token;
  } catch { throw new Error('MiniMoi tool credential unavailable'); }
  finally { if (fd !== undefined) closeSync(fd); }
}

export async function boundedJson(response) {
  if (!/^application\/json(?:;|$)/i.test(response.headers.get('content-type') || '') || !response.body) {
    await response.body?.cancel().catch(() => {});
    return null;
  }
  const reader = response.body.getReader();
  const chunks = []; let size = 0;
  try {
    while (true) {
      const {done, value} = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > MAX_BYTES) return null;
      chunks.push(value);
    }
    return JSON.parse(new TextDecoder('utf-8', {fatal: true}).decode(Buffer.concat(chunks)));
  } catch { return null; }
  finally { await reader.cancel().catch(() => {}); reader.releaseLock(); }
}

// The seal stays beside the arguments, never in them: a strict provider schema refuses an extra field. Mirrors MC's
// minimoi-tools runBoundSealer (ed57791b), for tools named cos_*.
export function runBoundSealer({key = randomBytes(32), entries = new Map(), now = Date.now,
                                ttlMs = 300000, maxEntries = 4096, onRefuse = () => {}} = {}) {
  const crypto = runSealer(key);
  // A refusal says which branch refused and the shape of the identity. Never arguments, a body, or an id's value.
  const refuse = (reason, ctx) => {
    try {
      onRefuse({reason, tool: ctx?.toolName, agent: ctx?.agentId, nested: String(ctx?.toolCallId).startsWith('tool_search_code:'),
                callLength: typeof ctx?.toolCallId === 'string' ? ctx.toolCallId.length : null,
                runShapeOk: typeof ctx?.runId === 'string' && RUN_ID.test(ctx.runId), sessionKnown: Boolean(ctx?.sessionKey),
                entries: entries.size, maxEntries});
    } catch { /* a report never changes the refusal */ }
    return null;
  };
  const identityProblem = ctx => {
    if (typeof ctx.runId !== 'string' || !RUN_ID.test(ctx.runId)) return 'run_id_invalid';
    if (typeof ctx.toolCallId !== 'string') return 'call_id_missing';
    if (!CALL_ID.test(ctx.toolCallId)) return 'call_id_invalid';
    if (typeof ctx.agentId !== 'string') return 'agent_missing';
    if (typeof ctx.sessionKey !== 'string' || !ctx.sessionKey) return 'session_missing';
    return null;
  };
  const identity = ctx => JSON.stringify([ctx.agentId, ctx.sessionKey, ctx.toolName, ctx.toolCallId]);
  function canonical(value) {
    if (value === null || typeof value === 'boolean' || typeof value === 'string') return value;
    if (typeof value === 'number' && Number.isFinite(value)) return value;
    if (Array.isArray(value)) return value.map(canonical);
    if (value && Object.getPrototypeOf(value) === Object.prototype)
      return Object.fromEntries(Object.keys(value).sort().map(k => [k, canonical(value[k])]));
    throw Error('Not JSON');
  }
  function argumentsDigest(args) {
    if (!args || Object.getPrototypeOf(args) !== Object.prototype) throw Error('Not arguments');
    const serialized = JSON.stringify(canonical(args));
    if (Buffer.byteLength(serialized) > MAX_ARGUMENT_BYTES) throw Error('Arguments too large');
    return createHash('sha256').update(serialized).digest('hex');
  }
  const retire = row => { row.state = 'retired'; delete row.sealed; };
  return Object.freeze({
    seal(params, ctx) {
      if (!ctx || typeof ctx.toolName !== 'string' || !/^cos_[a-z][a-z0-9_]*$/.test(ctx.toolName)) return refuse('tool_name_invalid', ctx);
      try {
        if (!params || Object.getPrototypeOf(params) !== Object.prototype) return refuse('arguments_not_plain', ctx);
        const {[SEAL]: ignored, ...args} = params;
        const problem = identityProblem(ctx);
        if (problem) return refuse(problem, ctx);
        let digest;
        try { digest = argumentsDigest(args); } catch { return refuse('arguments_not_canonical', ctx); }
        const sealed = crypto.seal(structuredClone(args), ctx);
        if (!sealed) return refuse('seal_failed', ctx);
        const id = identity(ctx), existing = entries.get(id), at = now();
        if (existing) {
          if (existing.state === 'pending' && existing.expires > at && existing.run === ctx.runId && existing.digest === digest)
            return structuredClone(args);
          const reason = existing.state !== 'pending' ? 'call_already_used' : existing.expires <= at ? 'call_expired'
            : existing.run !== ctx.runId ? 'call_other_run' : 'call_arguments_changed';
          retire(existing); return refuse(reason, ctx);
        }
        // Release expired payloads but retain their identities as replay tombstones.
        for (const row of entries.values()) if (row.state === 'pending' && row.expires <= at) retire(row);
        if (entries.size >= maxEntries) return refuse('registry_full', ctx);
        entries.set(id, {state: 'pending', run: ctx.runId, digest, sealed, expires: at + ttlMs});
        return structuredClone(args);
      } catch { return refuse('seal_exception', ctx); }
    },
    open(args, ctx) {
      if (!ctx) return null;
      const row = entries.get(identity(ctx));
      if (!row || row.state !== 'pending') return null;
      const sealed = row.sealed;
      retire(row); // One-shot, synchronously before execute can perform any async operation.
      try {
        if (row.expires <= now() || Object.hasOwn(args, SEAL) || argumentsDigest(args) !== row.digest) return null;
        return crypto.open(sealed, ctx);
      } catch { return null; }
    },
  });
}
