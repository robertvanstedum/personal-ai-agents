#!/bin/sh
# Start Master Craftsman's own container (spec_mc_agent_container v0.2, phase 1).
# 1. Refuse to start if the container holds a provider API key or the config names a non-plan Anthropic route
#    (spec_provider_access: agents use plan routes first; the only API route is a plan route's declared failover target,
#    on MC's capped key, and MiniMoi decides that switch: OpenClaw's own config fallbacks stay empty).
# 2. Lay out the pinned persona release into the workspace, refusing on any hash mismatch with the release manifest or
#    an AGENTS header version that differs from the release folder (the 0.1.6-label defect cannot recur). Load the
#    handbook the release pins (its manifest hash) into the same projection, counted in the same budget.
# 3. Install the image's config, validate it with OpenClaw's own validator, then run the gateway.
set -eu

IMAGE_DIR=/opt/minimoi/mc-agent
PERSONA="$IMAGE_DIR/persona"
STATE="${OPENCLAW_STATE_DIR:-/home/node/.openclaw}"
WORKSPACE="$STATE/workspace-mc"
OPENCLAW="node /app/openclaw.mjs"
log() { echo "mc-agent[start]: $*" >&2; }
die() { log "REFUSED: $*"; exit 78; }

# 1. Provider credentials remain forbidden. Explicit dev gateway mode accepts only
# MC's separately capped virtual key; plan mode still refuses it.
node "$IMAGE_DIR/model-access.cjs" || die "model access policy refused"
# Plan failover's tool evidence (relay_v2 toolsSince): nothing counts until this start's hook says it is marking.
rm -rf "${OPENCLAW_STATE_DIR:-/home/node/.openclaw}/mc-tool-starts"

# 2. Persona: verify the release against its manifest, then lay it out.
node -e '
const fs=require("fs"),c=require("crypto"),p=process.argv[1];
const m=JSON.parse(fs.readFileSync(p+"/manifest.json"));
for (const [f,h] of Object.entries(m.files)) {
  const got=c.createHash("sha256").update(fs.readFileSync(p+"/"+f)).digest("hex");
  if (got!==h) { console.error("hash mismatch "+f); process.exit(1); }
}
const head=fs.readFileSync(p+"/AGENTS.md","utf8").split("\n")[0];
if (!head.endsWith("persona "+m.version)) { console.error("AGENTS header \""+head+"\" != release "+m.version); process.exit(1); }
' "$PERSONA" || die "persona release failed verification"
mkdir -p "$WORKSPACE"
# 2b. Handbook: the release names the handbook it loads by version and manifest hash. handbook.mjs checks the image's
#     copy against that pin and its manifest, lays it out under the workspace, and prints the block that ends AGENTS.md.
hb=$(node -e '
const h=require(process.argv[1]).handbook||{};
if (!/^[0-9]+\.[0-9]+\.[0-9]+$/.test(h.version||"")||!/^[0-9a-f]{64}$/.test(h.manifest_sha256||"")) process.exit(1);
console.log(h.version+" "+h.manifest_sha256);
' "$PERSONA/manifest.json") || die "persona release names no handbook (manifest.json handbook.version, handbook.manifest_sha256)"
# The block is held in memory, not a file MC could replace. $(...) drops its final newline; printf puts it back.
# A release that loads the handbook as a skill (#553) also gets its own skills laid out under $WORKSPACE/skills, read on demand.
# shellcheck disable=SC2086
block=$(node "$IMAGE_DIR/handbook.mjs" "$IMAGE_DIR/handbook" "$WORKSPACE" $hb "$PERSONA") || die "handbook ${hb%% *} failed verification"
cp "$PERSONA/SOUL.md" "$WORKSPACE/SOUL.md"
# OpenClaw injects every bootstrap file it finds, every turn. It created empty IDENTITY.md and USER.md starter templates
# here (2.5k characters of "fill this in"); MC never uses them. agents.defaults.skipBootstrap stops them being created
# again (openclaw.json); this removes the ones already made. MEMORY.md is left alone.
rm -f "$WORKSPACE/IDENTITY.md" "$WORKSPACE/USER.md" "$WORKSPACE/BOOTSTRAP.md"
{ cat "$PERSONA/AGENTS.md"; printf '\n'; cat "$PERSONA/RUNTIME.openclaw.md"; printf '\n%s\n' "$block"; } > "$WORKSPACE/AGENTS.md"
chars=$(node -e 'console.log([...require("fs").readFileSync(process.argv[1],"utf8")].length)' "$WORKSPACE/AGENTS.md")
# 8,000 since persona 0.1.34 (#553): the base is ~5.5k here, so dated procedures can't grow back in; they belong in skills.
[ "$chars" -le 8000 ] || die "projected AGENTS.md is $chars characters (budget 8000)"
log "handbook ${hb%% *} loaded (manifest ${hb#* }) into $WORKSPACE/handbook"
log "persona $(node -e 'console.log(require(process.argv[1]).version)' "$PERSONA/manifest.json") laid out ($chars chars)"
injected=$(node -e 'const fs=require("fs");console.log(process.argv.slice(1).reduce((n,f)=>n+(fs.existsSync(f)?[...fs.readFileSync(f,"utf8")].length:0),0))' \
  "$WORKSPACE/AGENTS.md" "$WORKSPACE/SOUL.md" "$WORKSPACE/IDENTITY.md" "$WORKSPACE/USER.md" "$WORKSPACE/MEMORY.md")
log "workspace files injected each turn: $injected chars"
if [ -d "$WORKSPACE/skills" ]; then log "skills: $(ls "$WORKSPACE/skills" | tr '\n' ' ')"; fi

# 3. Config: merge the image's policy into the live config, refuse a metered route, validate.
#    The image config is authoritative for every key it sets (objects merge recursively; image scalars and arrays win),
#    except plugins.allow and plugins.deny, which are unions with the live lists (pluginLists in model-access.cjs): what the
#    image denies is taken out of allow, and allow is restricted to PLUGINS_PERMITTED. Keys only OpenClaw or
#    a plan sign-in added (e.g. the codex plugin entry after ChatGPT OAuth, gateway.controlUi.allowedOrigins) are kept.
#    The file is rewritten only when the merge changes it: OpenClaw refuses to start if its config changes mid-start,
#    and replacing it wholesale on every start erased sign-in entries and caused exactly that loop (25 Oct).
mkdir -p "$STATE"
# A new volume gets the image's config without the Skill Workshop's entry and its tool; the patch below adds both. OpenClaw
# ignores, and later deletes, an entry that was in the file before it recorded its own migration, and it puts skill_library,
# which publishes skills, beside a tool that was already listed (firstConfig in model-access.cjs says how).
[ -f "$STATE/openclaw.json" ] || node -e '
const fs=require("fs"),[img,live,policy]=process.argv.slice(1);
fs.writeFileSync(live+".new",JSON.stringify(require(policy).firstConfig(JSON.parse(fs.readFileSync(img))),null,2)+"\n");
fs.renameSync(live+".new",live);
' "$IMAGE_DIR/openclaw.json" "$STATE/openclaw.json" "$IMAGE_DIR/model-access.cjs" || die "the first config could not be written"
# 3a. First take out the settings an earlier image left there and this OpenClaw no longer accepts (the list, and why, are in
#     model-access.cjs; specs/mm13-path2.md section 20). It has to be a direct write: every `openclaw config` command refuses
#     to load such a file, the ones that would remove the setting included. It has to be here, with the gateway not yet
#     started: a running gateway takes an outside write for an accidental clobber and restores its own copy (seen 25 Oct).
#     The order matters for skills.workshop, which said whether MC may learn in the background. 3a only removes it. The policy
#     merged next sets it in its new place (plugins.entries.skill-workshop: propose, the owner's word of 25 December, where the
#     old setting said off), and the checks refuse the start if it is not there. The gateway never runs in between.
gone=$(node -e '
try { console.log(require(process.argv[2]).retireSettings(process.argv[1]).join(", ")); }
catch (e) { console.error(e.message); process.exit(1); }
' "$STATE/openclaw.json" "$IMAGE_DIR/model-access.cjs") || die "retired settings could not be taken out of the live config; it was left as it was"
[ -z "$gone" ] || log "removed from the live config, no longer accepted by this OpenClaw: $gone"
node -e '
const fs=require("fs"),[img,live,policyFile]=process.argv.slice(1);
const policy=require(policyFile);
const PLUGINS_PERMITTED=new Set(["memory-core","anthropic","xai","openai","codex","minimoi-tools","mc-bounded-search","skill-workshop"]);
const base=JSON.parse(fs.readFileSync(img)),L=JSON.parse(fs.readFileSync(live));
const isObj=v=>v&&typeof v==="object"&&!Array.isArray(v);
const merge=(i,l)=>{if(!isObj(i)||!isObj(l))return i;const o={...l};for(const k of Object.keys(i))o[k]=merge(i[k],l[k]);return o;};
const I=merge(policy.overlay(process.env),base);
if (process.env.MINIMOI_DEPTH_PROOF === "1") {
  I.plugins.entries["minimoi-tools"].hooks = {...I.plugins.entries["minimoi-tools"].hooks, allowConversationAccess: true};
}
// The tutors, only on a host that names them. The live config is kept between starts, so off is written too once it was on.
const tutors=process.env.MC_PARTNER_TUTOR === "1", had=(((L.plugins||{}).entries||{})["minimoi-tools"]||{}).config||{};
if (tutors || had.tutorEnabled !== undefined) {
  I.plugins.entries["minimoi-tools"].config = {...I.plugins.entries["minimoi-tools"].config, tutorEnabled: tutors};
}
// Saving a link to Curator, the same way.
const curator=process.env.MC_PARTNER_CURATOR === "1";
if (curator || had.curatorEnabled !== undefined) {
  I.plugins.entries["minimoi-tools"].config = {...I.plugins.entries["minimoi-tools"].config, curatorEnabled: curator};
}
policy.refuseUnrecordedWorkshop(L);
const retired=policy.retire(L,process.env);
const out=merge(I,L);
const lists=policy.pluginLists(I,L);
Object.assign(out.plugins,lists);
policy.validate(out,process.env);
const bad=lists.allow.filter(p=>!PLUGINS_PERMITTED.has(p));
if(bad.length){console.error("plugins not permitted: "+bad.join(","));process.exit(1);}
// Compare ignoring OpenClaw-owned bookkeeping (meta). The policy goes in through OpenClaw itself: emit a patch for
// `openclaw config patch`. Only step 3a writes the file directly, for what that command cannot load.
const strip=o=>{const c={...o};delete c.meta;return c;};
const changed=Boolean(retired)||JSON.stringify(strip(out))!==JSON.stringify(strip(L));
const patch={...(retired?merge(I,retired):I),plugins:{...I.plugins,...lists}};
fs.writeFileSync("/tmp/mc-config.patch.json",JSON.stringify(patch));
console.error(changed?"config differs from image policy: patching":"config unchanged");
process.exit(changed?10:0);
' "$IMAGE_DIR/openclaw.json" "$STATE/openclaw.json" "$IMAGE_DIR/model-access.cjs" && rc=0 || rc=$?
case "$rc" in
  0) ;;
  10) OPENCLAW_CONFIG_PATH="$STATE/openclaw.json" $OPENCLAW config patch --file /tmp/mc-config.patch.json >/tmp/patch.out 2>&1 \
        || { cat /tmp/patch.out >&2; die "openclaw config patch failed"; }
      log "config patched to image policy (openclaw config patch)" ;;
  *) die "config merge refused" ;;
esac
node -e 'require(process.argv[2]).validate(JSON.parse(require("fs").readFileSync(process.argv[1])),process.env)' \
  "$STATE/openclaw.json" "$IMAGE_DIR/model-access.cjs" || die "installed model access policy refused"
workshop=$(node -e '
try {
  const policy=require(process.argv[2]),c=JSON.parse(require("fs").readFileSync(process.argv[1]));
  console.log(policy.workshopState(c)+"; code mode engine "+policy.codeEngine(c));
}
catch (e) { console.error(e.message); process.exit(1); }
' "$STATE/openclaw.json" "$IMAGE_DIR/model-access.cjs") || die "Skill Workshop policy would not hold"
log "Skill Workshop: $workshop"
# Claude's own tools off, before anything can start a Claude turn. Refuse rather than start without it.
node -e '
const fs=require("fs"),s=require(process.argv[1]).claudeSettings(process.env);
if(s){fs.mkdirSync("/home/node/.claude",{recursive:true});fs.writeFileSync("/home/node/.claude/settings.json",JSON.stringify(s,null,2)+"\n",{mode:0o600});}
' "$IMAGE_DIR/model-access.cjs" || die "Claude tool limits could not be written"
node -e '
const c=JSON.parse(require("fs").readFileSync(process.argv[1]));
const prof=((c.auth||{}).profiles)||{};
for (const [k,v] of Object.entries(prof)) if (v.mode==="api_key") { console.error("api_key auth profile "+k); process.exit(1); }
const models=((c.agents||{}).defaults||{}).models||{};
for (const [ref,v] of Object.entries(models)) if (ref.startsWith("anthropic/") && !((v.agentRuntime||{}).id==="claude-cli")) { console.error(ref+" not on claude-cli"); process.exit(1); }
' "$STATE/openclaw.json" || die "config would allow a metered Anthropic route"
OPENCLAW_CONFIG_PATH="$STATE/openclaw.json" $OPENCLAW config validate --json >/tmp/validate.json 2>&1 || { cat /tmp/validate.json >&2; die "openclaw config validate failed"; }

# 4. MiniMoi tools (phase 2, plan D2/D5). The portal's tools credential arrives in MC_TOOLS_TOKEN and is written to a file
#    only the node user can read, outside the workspace (the plugin refuses anything else); it is then removed from the
#    environment so neither the gateway nor any tool process inherits it. The plugin reaches the portal only through
#    127.0.0.1:5011, which forwards to the tools door and nowhere else.
if [ -n "${MC_TOOLS_TOKEN:-}" ]; then
  printf '%s' "$MC_TOOLS_TOKEN" | grep -Eq '^[A-Za-z0-9_-]{32,256}$' || die "MC_TOOLS_TOKEN is not a valid tools credential"
  ( umask 077; mkdir -p /home/node/.minimoi-tools; printf '%s\n' "$MC_TOOLS_TOKEN" > /home/node/.minimoi-tools/executor.token )
  chmod 0600 /home/node/.minimoi-tools/executor.token
  unset MC_TOOLS_TOKEN
  log "MiniMoi tools: credential in place"
else
  log "MiniMoi tools: no credential (MC_TOOLS_TOKEN unset); the plugin registers nothing"
fi
# Bounded web search (plan D5/D8): MC's own capped gateway key, search route only, in a node-only file like the tools
# credential; the plugin reaches the gateway only through 127.0.0.1:4000 -> the door.
if [ -n "${MC_SEARCH_KEY:-}" ]; then
  printf '%s' "$MC_SEARCH_KEY" | grep -Eq '^sk-[A-Za-z0-9_-]{16,200}$' || die "MC_SEARCH_KEY is not a gateway virtual key"
  ( umask 077; mkdir -p /home/node/.mc-search; printf '%s\n' "$MC_SEARCH_KEY" > /home/node/.mc-search/key )
  chmod 0600 /home/node/.mc-search/key
  unset MC_SEARCH_KEY
  log "bounded search: key in place"
fi
DOOR="${MC_TOOLS_DOOR:-mc-tools-door}"
MC_FORWARD="127.0.0.1:5011=$DOOR:5011,127.0.0.1:4000=$DOOR:4000" node "$IMAGE_DIR/tcp-forward.mjs" &
log "forwarders: 127.0.0.1:5011 and :4000 -> $DOOR (the only way to MiniMoi)"

# After a hard stop, OpenClaw's owner lease on the state directory stays held for a few minutes and then clears on its own
# ("Another Gateway owner lease is still active"; see docker/mc-agent/start-mc.sh). A gateway that exits within 90 s is
# retried after a pause, at most START_ATTEMPTS times; one that ran longer exits with its own status (restart policy).
START_ATTEMPTS="${MC_START_ATTEMPTS:-14}"            # the lease was observed to take ~4 minutes to clear
# A clean stop. The lease is a row in OpenClaw's state database, renewed every 30 s with a 300 s expiry; only the gateway's own
# shutdown deletes it. `docker stop` sends TERM to the whole process group (the image runs this under `tini -g`), the gateway
# included. If this shell is not holding a trap it dies on that TERM at once, tini (PID 1) exits with it, the container's
# processes are killed, and the gateway is gone before it can give the lease back: reproduced 11 Dec with the pinned OpenClaw
# 2026.9.6 (`docker stop` returned in 0 s, the gateway logged nothing after the TERM, the lease row was still there). The next
# container is a new host name, so OpenClaw cannot tell the owner is dead and waits out the 300 s (attempts 1-5 failed, 6 started).
# So: the shell stays, waits for the gateway to finish its own shutdown (the gateway drains for as long as 315 s, so the
# container's stop_grace_period decides how long it gets), and never retries after a stop. It sends no second TERM: the
# gateway already has one from the group.
stopping=0
gw=""
trap 'stopping=1' TERM INT
n=1
while :; do
  [ "$stopping" = 1 ] && { log "stopped before the gateway started"; exit 0; }
  log "starting gateway (release ${MINIMOI_RELEASE_SHA:-unknown}), attempt $n/$START_ATTEMPTS"
  t0=$(date +%s)
  set +e
  $OPENCLAW gateway --port 18789 &
  gw=$!
  wait "$gw"
  rc=$?
  while kill -0 "$gw" 2>/dev/null; do wait "$gw"; rc=$?; done     # a trapped signal ends the first wait early
  set -e
  gw=""
  if [ "$stopping" = 1 ]; then log "stopped: the gateway shut down on its own (status $rc)"; exit 0; fi
  ran=$(( $(date +%s) - t0 ))
  [ "$rc" -eq 137 ] && { log "gateway was KILLED (status 137: out of memory or SIGKILL) after ${ran}s; not retrying here"; exit "$rc"; }
  [ "$ran" -lt 90 ] && [ "$n" -lt "$START_ATTEMPTS" ] || exit "$rc"
  log "gateway exited after ${ran}s (status $rc); likely a stale owner lease; retrying in 30 s"
  n=$((n + 1))
  sleep 30 &                                                       # in the background so a stop does not wait out the pause
  wait $! || true
done
