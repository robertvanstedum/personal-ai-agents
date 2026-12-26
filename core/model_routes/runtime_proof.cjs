/** Metadata-only terminal attestation. Never reads message content.
 * The host must grant agent_end conversation access to register this handler.
 * Tombstones live for the process lifetime: a terminal run can never use tools.
 *
 * agent_end fires once per ATTEMPT, not once per run (#606). After a rate limit or
 * other transient error OpenClaw ends the attempt with success=false, waits, and
 * retries the SAME runId. So an error end is provisional: tools are fenced, nothing
 * is published, and the next model call of that run reopens it. The receipt is
 * published only when the run is over: a successful end, or an error end that no
 * retry follows within settleMs. A receipt is always preceded by the permanent
 * tombstone, so no tool can ever run under a run whose receipt was published.
 */
const RUN = /^chatcmpl_[0-9a-f-]{36}$/;
const NATIVE_RUN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const KEY = Symbol.for('minimoi/depth-runtime-proof/v1');
globalThis[KEY] ??= new Map();
const crypto = require('node:crypto');
// OpenClaw's Skill Workshop looks back at a finished conversation in a background run of its own, which has no turn to prove
// (specs/mm13-path2.md section 20). OpenClaw 2026.12.16 names the run, and derives the session from the run's name.
// What it may do: look, and save a draft. OpenClaw tells it to list and view the skills it has before it drafts.
const REVIEW_ACTIONS = new Set(['list', 'view', 'draft']);
const REVIEW_RUN = /^skill-workshop-review:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const reviewSession = (agent, run) => `agent:${agent}:internal-session-effects:${run.replace(/[^a-zA-Z0-9._-]/g, '_').slice(0, 48)}-`
  + crypto.createHash('sha256').update(run).digest('hex').slice(0, 16);
// The one engine of OpenClaw's code mode that locks a program in (specs/mm13-path2.md section 20). The start of each partner refuses any other.
const ISOLATED = 'quickjs';
/** True if `config` runs this agent's code-mode programs on the isolated engine. Read as OpenClaw 2026.12.16 does
 *  (readCodeModeRawConfig): the agent's own setting beats the general one, and nothing set is the other engine. It judges the
 *  config it is given; OpenClaw tells a plugin the engine nowhere else. */
function isolatedEngine(config, agent) {
  return (config?.agents?.entries?.[agent]?.tools?.codeMode?.executor ?? config?.tools?.codeMode?.executor) === ISOLATED;
}
const SIGNERS = Symbol.for('minimoi/depth-runtime-signers/v1');
globalThis[SIGNERS] ??= new Map();
// Longer than any gap OpenClaw leaves between attempts (exponential backoff caps at
// 30 s; a provider Retry-After of 60 s was seen on Dev). Too short only fails closed.
const SETTLE_MS = 10 * 60 * 1000;
const TIMERS = {set: (fn, ms) => { const t = setTimeout(fn, ms); t.unref?.(); return t; }, clear: t => clearTimeout(t)};
function identity(instance) {
  if (!globalThis[SIGNERS].has(instance)) {
    const keys = crypto.generateKeyPairSync('ed25519');
    const publicKey = keys.publicKey.export({type: 'spki', format: 'der'}).toString('base64');
    globalThis[SIGNERS].set(instance, Object.freeze({publicKey, sign: receipt => {
      const fields = ['instance', 'run', 'session', 'agent', 'success', 'model_calls', 'tool_calls'];
      return crypto.sign(null, Buffer.from(JSON.stringify(fields.map(k => receipt[k]))), keys.privateKey).toString('base64');
    }}));
  }
  return globalThis[SIGNERS].get(instance);
}

/** onRefuse(rule, event, ctx) is told of every tool call beforeTool refuses, with the name of the rule. The plugin that asked
 *  writes the log line (refusalLog in minimoi-tools). A report never changes the refusal.
 *  isolated(agent) says whether that agent's code-mode programs run on the isolated engine. Only then may a review run one. Left
 *  out, or if it throws, the answer is no. */
function tracker({instance, publish, states = globalThis[KEY], limit = 4096, settleMs = SETTLE_MS, timers = TIMERS, onRefuse = () => {}, isolated = () => false}) {
  function refuse(rule, blockReason, event, ctx) {
    try { onRefuse(rule, event, ctx); } catch { /* the refusal stands without its report */ }
    return {block: true, blockReason};
  }
  // Code mode's own two tools, in a review: exec runs the model's program, wait lets a program that took too long go on. Neither does
  // anything else, and each call the program makes comes by here under its own name. OpenClaw marks its exec, so the shell of the
  // same name never fits, also not when a program calls it. It does not mark wait.
  function reviewProgram(event, agent) {
    if (!(event?.toolName === 'exec' && event.toolKind === 'code_mode_exec') && event?.toolName !== 'wait') return false;
    try { return isolated(agent) === true; } catch { return false; }
  }
  function runIdentity(event, ctx) {
    const run = ctx?.runId ?? event?.runId;
    const session = ctx?.sessionKey ?? event?.sessionKey;
    const agent = ctx?.agentId ?? session?.match(/^agent:([^:]+):/)?.[1];
    return typeof run === 'string' && RUN.test(run) && typeof session === 'string'
      && session.length <= 512 && typeof agent === 'string' ? {run, session, agent} : null;
  }
  function find(event, ctx, create = false) {
    const id = runIdentity(event, ctx);
    if (!id) return null;
    const key = instance + ':' + id.run;
    let row = states.get(key);
    if (!row && create && states.size < limit) {
      row = {...id, instance, models: new Set(), tools: new Set(), terminal: false, valid: true, between: false, settle: null};
      states.set(key, row);
    }
    if (row && (row.session !== id.session || row.agent !== id.agent)) row.valid = false;
    return row;
  }
  function wait(row) {
    if (row.settle !== null) timers.clear(row.settle);
    row.settle = null;
  }
  async function finish(row, success) {
    if (row.terminal) return;
    wait(row);
    row.terminal = true; // fence native AND bound tools before publishing; never cleared
    row.between = false;
    if (!row.valid || row.models.size < 1) return;
    const receipt = {instance, run: row.run, session: row.session, agent: row.agent,
      success, model_calls: row.models.size, tool_calls: row.tools.size};
    await publish({...receipt, signature: identity(instance).sign(receipt)});
  }
  return {
    modelStarted(event, ctx) {
      const row = find(event, ctx, true);
      if (row) {
        if (row.terminal) row.valid = false;
        else if (row.between) { wait(row); row.between = false; } // same-run retry: a new attempt, no receipt exists yet
        if (typeof event?.callId !== 'string' || event.callId.length > 128) row.valid = false;
        else row.models.add(event.callId);
      }
    },
    beforeTool(event, ctx) {
      if (ctx?.runId && event?.runId && ctx.runId !== event.runId)
        return refuse('proof_identity_conflict', 'Runtime turn identity conflicts', event, ctx);
      const run = ctx?.runId ?? event?.runId;
      // Native CLI runs cannot produce continuation receipts. Preserve their
      // existing tool policy; a missing/malformed/conflicting identity still fails closed.
      if (typeof run === 'string' && NATIVE_RUN.test(run)) return undefined;
      // Such a review may look at the skills and save a draft, and nothing else, also from inside a code-mode program. It gets no row and no receipt, so it can prove nothing about a turn.
      if (typeof run === 'string' && REVIEW_RUN.test(run) && ctx?.agentId && ctx.sessionKey === reviewSession(ctx.agentId, run))
        return (event?.toolName === 'skill_workshop' && REVIEW_ACTIONS.has(event.params?.action)) || reviewProgram(event, ctx.agentId) ? undefined
          : refuse('proof_review', 'With depth proof on, a background review may only call skill_workshop, with action=list, action=view or action=draft', event, ctx);
      const row = find(event, ctx);
      if (!row || !row.valid) return refuse('proof_untracked', 'Runtime turn tracking is unavailable', event, ctx);
      if (row.terminal) return refuse('proof_finished', 'This runtime turn has finished', event, ctx);
      if (row.between) return refuse('proof_between_attempts', 'This runtime turn is between attempts', event, ctx);
      const call = ctx?.toolCallId ?? event?.toolCallId;
      if (typeof call !== 'string') row.valid = false;
      else row.tools.add(call);
      return undefined;
    },
    async ended(event, ctx) {
      const row = find(event, ctx);
      if (!row || row.terminal) return;
      if (event?.success === true) return finish(row, true);
      // Provisional: OpenClaw may retry this runId. Fence tools now; publish only if no attempt follows.
      row.between = true;
      wait(row);
      row.settle = timers.set(() => { if (row.between) finish(row, false).catch(() => {}); }, settleMs);
    },
  };
}

module.exports = {tracker, identity, isolatedEngine, SETTLE_MS};
