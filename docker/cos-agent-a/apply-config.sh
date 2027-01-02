#!/bin/sh
# Apply the image's pinned openclaw.json to the Agent A state volume on EVERY
# start, then hand over to the gateway.
#
# Why: Docker seeds image files only into a newly created named volume. An
# existing state volume (staging, production) would otherwise keep whatever
# openclaw.json it was first created with, so a config change in the repo would
# never reach it. The managed openclaw.json and workspace AGENTS.md are
# replaced; a deny of the Skill Workshop is carried over. Auth profiles, sessions, the state database and adaptable workspace
# files (SOUL, MEMORY and USER) are preserved.
#
# If the volume held a different file, one copy of it is kept beside the new
# one as openclaw.json.replaced-by-image (the previous config, for rollback).
set -eu

PINNED_CONFIG=/opt/minimoi/cos-agent-a/openclaw.json
dest="${OPENCLAW_CONFIG_PATH:-/home/node/.openclaw/openclaw.json}"

[ -f "$PINNED_CONFIG" ] || {
  echo "cos-agent-a: pinned config $PINNED_CONFIG is missing; refusing to start" >&2
  exit 1
}

mkdir -p "$(dirname "$dest")"
if [ -f "$dest" ] && ! cmp -s "$PINNED_CONFIG" "$dest"; then
  cp -p "$dest" "$dest.replaced-by-image"
  echo "cos-agent-a: applied the image's pinned openclaw.json (previous file kept as $(basename "$dest").replaced-by-image)" >&2
fi

tmp="$dest.image-apply.$$"
cp "$PINNED_CONFIG" "$tmp"
chmod 600 "$tmp"
# One thing of the replaced file is kept: a host's deny of the Skill Workshop. A file that cannot be read holds none.
if [ -f "$dest" ]; then
  node /opt/minimoi/cos-agent-a/plan-access.cjs keep-deny "$dest" "$tmp" || echo "cos-agent-a: the replaced config was not read; a Skill Workshop deny in it is lost" >&2
fi
mv -f "$tmp" "$dest"

# A host that asks for its subscription gets it here, every start; anything wrong refuses rather than falling to the API.
if [ "${COS_RUNTIME_MODEL_ACCESS:-gateway}" != gateway ]; then
  node /opt/minimoi/cos-agent-a/plan-access.cjs "$dest" || { echo "cos-agent-a: plan model access refused; refusing to start" >&2; exit 1; }
  # Claude on the owner's plan, only where a host names a Claude route. Its sign-in is the owner's own and lives in this folder.
  node /opt/minimoi/cos-agent-a/plan-access.cjs claude-settings "${CLAUDE_CONFIG_DIR:-/home/node/.claude}/settings.json" \
    || { echo "cos-agent-a: the block on Claude's own tools could not be written; refusing to start" >&2; exit 1; }
fi
# A gateway host that names pay-per-use Grok tiers. Unset: this does nothing and the pinned config stands.
if [ "${COS_RUNTIME_MODEL_ACCESS:-gateway}" = gateway ] && [ -n "${COS_METERED_ROUTES:-}" ]; then
  node /opt/minimoi/cos-agent-a/plan-access.cjs "$dest" || { echo "cos-agent-a: metered route refused; refusing to start" >&2; exit 1; }
fi

# The tutors, only on a host that names them. The pinned config leaves them off, and it is applied fresh on every start.
if [ "${COS_PARTNER_TUTOR:-0}" = 1 ]; then
  node -e 'const fs=require("fs"),p=process.argv[1],c=JSON.parse(fs.readFileSync(p));
  c.plugins.entries["cos-bound"].config.tutorEnabled=true;
  fs.writeFileSync(p,JSON.stringify(c,null,2)+"\n",{mode:0o600});' "$dest"
  echo "cos-agent-a: tutor access is on" >&2
fi

# Saving a link to Curator, the same way.
if [ "${COS_PARTNER_CURATOR:-0}" = 1 ]; then
  node -e 'const fs=require("fs"),p=process.argv[1],c=JSON.parse(fs.readFileSync(p));
  c.plugins.entries["cos-bound"].config.curatorEnabled=true;
  fs.writeFileSync(p,JSON.stringify(c,null,2)+"\n",{mode:0o600});' "$dest"
  echo "cos-agent-a: saving to Curator is on" >&2
fi

# Reading the owner's business mailbox, the same way. The key itself is with cos-scheduler, never here.
if [ "${COS_BUSINESS_MAIL:-0}" = 1 ]; then
  node -e 'const fs=require("fs"),p=process.argv[1],c=JSON.parse(fs.readFileSync(p));
  c.plugins.entries["cos-bound"].config.businessMailEnabled=true;
  fs.writeFileSync(p,JSON.stringify(c,null,2)+"\n",{mode:0o600});' "$dest"
  echo "cos-agent-a: reading business mail is on" >&2
fi

if [ "${MINIMOI_DEPTH_PROOF:-0}" = 1 ]; then
  node -e 'const fs=require("fs"),p=process.argv[1],c=JSON.parse(fs.readFileSync(p));
  c.plugins.entries["cos-bound"].hooks={...c.plugins.entries["cos-bound"].hooks,allowConversationAccess:true};
  fs.writeFileSync(p,JSON.stringify(c,null,2)+"\n",{mode:0o600});' "$dest"
fi

# The last look at the finished config, before anything can start: CoS may propose skills but never change one herself, and
# nothing may start a model turn on a schedule (specs/mm13-path2.md section 21).
background=$(node --no-warnings /opt/minimoi/cos-agent-a/plan-access.cjs background "$dest" "${OPENCLAW_STATE_DIR:-$(dirname "$dest")}/state/openclaw.sqlite") || {
  echo "cos-agent-a: background work is not held to its policy; refusing to start" >&2; exit 1; }
echo "cos-agent-a: $background" >&2

# Existing volumes must receive the reviewed owner-directed runtime policy too.
# Preserve adaptable SOUL/MEMORY/USER files, credentials and sessions.
PINNED_POLICY=/opt/minimoi/cos-agent-a/AGENTS.md
# Dev now runs distinct CoS and MC agents. Keep the legacy shared deployment
# explicit and reversible; never load MC's compiled role into separate CoS.
case "${COS_AGENT_ROLE:-shared}" in
  shared) ;;
  cos) PINNED_POLICY=/opt/minimoi/cos-agent-a/COS_AGENTS.md ;;
  *) echo "cos-agent-a: invalid role selection; refusing to start" >&2; exit 1 ;;
esac
policy_dest="${OPENCLAW_AGENT_POLICY_PATH:-$(dirname "$dest")/workspace-cos-agent-a/AGENTS.md}"
[ -f "$PINNED_POLICY" ] || { echo "cos-agent-a: managed policy missing; refusing to start" >&2; exit 1; }
mkdir -p "$(dirname "$policy_dest")"
if [ -f "$policy_dest" ] && ! cmp -s "$PINNED_POLICY" "$policy_dest"; then
  cp -p "$policy_dest" "$policy_dest.replaced-by-image"
fi
tmp="$policy_dest.image-apply.$$"
cp "$PINNED_POLICY" "$tmp"
chmod 600 "$tmp"
mv -f "$tmp" "$policy_dest"

# CoS's own capped gateway key (scripts/operations/cos_prod.sh key; Robert, 26 Oct 2026). When the read-only key file
# is mounted and holds a gateway virtual key, it replaces the master key for this process tree: the provider config
# and the bounded search plugin both read MINIMOI_MODEL_GATEWAY_KEY. Without it the master key stays (the rollback).
COS_KEY_FILE="${COS_GATEWAY_KEY_FILE:-/run/cos-key/key}"
if [ -r "$COS_KEY_FILE" ]; then
  cos_key=$(head -n 1 "$COS_KEY_FILE" | tr -d '[:space:]')
  if printf '%s' "$cos_key" | grep -Eq '^sk-[A-Za-z0-9_-]{16,200}$'; then
    if [ "$cos_key" = "${MINIMOI_MODEL_GATEWAY_KEY:-}" ] && [ "${COS_GATEWAY_KEY_CAPPED:-}" != 1 ]; then
      echo "cos-agent-a: gateway key: master (the CoS key file holds the same key)" >&2
    else
      echo "cos-agent-a: gateway key: CoS's own capped key (key file)" >&2
    fi
    MINIMOI_MODEL_GATEWAY_KEY="$cos_key"
    export MINIMOI_MODEL_GATEWAY_KEY
  else
    echo "cos-agent-a: gateway key file is not a gateway virtual key; refusing to start" >&2
    exit 1
  fi
  cos_key=""
elif [ -n "${MINIMOI_MODEL_GATEWAY_KEY:-}" ] && [ "${COS_GATEWAY_KEY_CAPPED:-}" = 1 ]; then
  # A host may pass her own key by environment instead: docker-compose.staging-cos-key.yml puts COS_MODEL_GATEWAY_KEY in
  # MINIMOI_MODEL_GATEWAY_KEY and sets this mark. From in here only the mark tells it from the master key.
  echo "cos-agent-a: gateway key: CoS's own capped key (setting COS_MODEL_GATEWAY_KEY)" >&2
elif [ -n "${MINIMOI_MODEL_GATEWAY_KEY:-}" ]; then
  echo "cos-agent-a: gateway key: master (no CoS key file, no COS_MODEL_GATEWAY_KEY)" >&2
else
  echo "cos-agent-a: no gateway key at all (no CoS key file and no master key); refusing to start" >&2
  exit 1
fi

exec "$@"
