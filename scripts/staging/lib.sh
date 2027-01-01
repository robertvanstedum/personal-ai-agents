#!/bin/bash
# lib.sh — shared settings for the Mac Docker staging stack (dev.minimoi.ai).
#
# Sourced by every scripts/staging/*.sh. It is the ONLY place that builds the
# compose command line. Staging runs the production compose file plus
# docker-compose.staging.yml, both taken from the pinned release worktree,
# under project "minimoi-staging", with all state under $STAGING_ROOT.
#
# Never prints secret values. See scripts/staging/README.md.

set -euo pipefail

STAGING_SCRIPTS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# The data root, laid out exactly like /opt/minimoi. Compose does not expand
# "~", so it must be absolute. Colima shares $HOME into its VM, so keep it
# under $HOME or the containers would see empty folders.
STAGING_ROOT="${STAGING_ROOT:-$HOME/minimoi-staging}"
# The pinned, detached release worktree: build context and compose source.
# Nothing is ever bind-mounted from it.
RELEASE_DIR="${STAGING_RELEASE_DIR:-$HOME/.worktrees/staging-release}"
STAGING_PROJECT="minimoi-staging"
# The repository whose object store the release worktree and the seed read.
# Any worktree of it works; default to the one these scripts came from.
STAGING_REPO="${STAGING_REPO:-$(git -C "$STAGING_SCRIPTS_DIR" rev-parse --show-toplevel 2>/dev/null || true)}"

STAGING_ENV_FILE="$STAGING_ROOT/.env"
STAGING_RELEASE_ENV="$STAGING_ROOT/release.env"
STAGING_RELEASE_FILE="$STAGING_ROOT/RELEASE"
STAGING_BOTS_FLAG="$STAGING_ROOT/state/bots.on"
# Where env.sh got each name in .env (names and source labels, never values).
STAGING_ENV_SOURCES="$STAGING_ROOT/env.sources"
# Written by build.sh when a build fails after it moved the release worktree.
STAGING_BUILD_FAILED="$STAGING_ROOT/state/build.failed"
# Marker file build.sh puts in the release worktree's private git folder, so a
# mis-set STAGING_RELEASE_DIR can never reset somebody's own worktree.
STAGING_RELEASE_MARKER="minimoi-staging-release"

# Every host port the staging stack publishes (docker-compose.prod.yml plus
# docker-compose.staging.yml, all on 127.0.0.1). tests/test_staging_environment.py
# keeps this list equal to the compose files.
STAGING_HOST_PORTS="5001 5432 8766 8767 8769 8770 14000 18790"
# lsof command names (truncated to 9 characters) of the Docker/Colima port forwarder.
STAGING_FORWARDER_RE='^(ssh|limactl|colima|com\.docke|vpnkit|docker|gvproxy)'

# The staging bots' Telegram tokens. They come ONLY from these Keychain TEST
# accounts (env.sh), never from the root .env, and only while bots.on exists.
STAGING_TELEGRAM_TOKEN_NAMES="TELEGRAM_COS_BOT_TOKEN TELEGRAM_SYSTEM_BOT_TOKEN"
telegram_test_source() {
  case "$1" in
    TELEGRAM_COS_BOT_TOKEN) echo "keychain:telegram/cos_test_bot_token" ;;
    TELEGRAM_SYSTEM_BOT_TOKEN) echo "keychain:telegram/system_test_bot_token" ;;
  esac
}

# Container names match production (CoS health checks address them by name).
STAGING_CORE_CONTAINERS=(
  postgres-ai-agents minimoi-model-gateway minimoi-cos-agent-a minimoi-curator
  minimoi-german minimoi-portuguese minimoi-portal minimoi-cos-scheduler
)
STAGING_BOT_CONTAINERS=(minimoi-system-bot minimoi-cos-bot)

# Compose service -> container name for the main staging project.
container_of() {
  case "$1" in
    postgres) echo postgres-ai-agents ;;
    model-gateway) echo minimoi-model-gateway ;;
    cos-agent-a) echo minimoi-cos-agent-a ;;
    curator) echo minimoi-curator ;;
    german) echo minimoi-german ;;
    portuguese) echo minimoi-portuguese ;;
    portal) echo minimoi-portal ;;
    cos-scheduler) echo minimoi-cos-scheduler ;;
    system-bot) echo minimoi-system-bot ;;
    cos-bot) echo minimoi-cos-bot ;;
  esac
}
STAGING_CORE_SERVICES="postgres model-gateway cos-agent-a curator german portuguese portal cos-scheduler"
STAGING_BOT_SERVICES="system-bot cos-bot"

# Focus (Robert, 2026-09-28): on the 8 GB Mac, run only the containers under
# test. scripts/staging/focus.sh writes the set's name to state/focus and the
# services it keeps stopped to state/focus.stopped; up.sh and verify.sh read
# them, so a later up.sh never silently restarts a stopped service.
STAGING_FOCUS_FILE="$STAGING_ROOT/state/focus"
STAGING_FOCUS_STOPPED="$STAGING_ROOT/state/focus.stopped"
focus_name() { [[ -f "$STAGING_FOCUS_FILE" ]] && tr -d '[:space:]' < "$STAGING_FOCUS_FILE" || echo all; }
focus_stopped() { [[ -f "$STAGING_FOCUS_STOPPED" ]] && tr -s '[:space:]' ' ' < "$STAGING_FOCUS_STOPPED" | sed 's/^ //; s/ $//' || true; }
# is_focus_stopped SERVICE: true when the focus set keeps it stopped.
is_focus_stopped() { [[ " $(focus_stopped) " == *" $1 "* ]]; }
# Container name -> service (for verify.sh).
service_of() {
  local s
  for s in $STAGING_CORE_SERVICES $STAGING_BOT_SERVICES; do
    [[ "$(container_of "$s")" != "$1" ]] || { echo "$s"; return 0; }
  done
}

# Master Craftsman (MC spec v0.9 §3): its OWN Compose project, never in the
# main one. scripts/staging/mc.sh is the only place that runs it.
STAGING_MC_PROJECT="minimoi-staging-mc"
STAGING_MC_FILE="docker-compose.mc.yml"
STAGING_MC_ENABLED="$STAGING_ROOT/state/mc.enabled"
STAGING_MC_ENV="$STAGING_ROOT/mc.env"
STAGING_MC_NET="minimoi-staging-mc-net"
STAGING_MC_FRONT="minimoi-staging-mc-front"
STAGING_MC_CONTAINER="minimoi-mc-agent"
STAGING_MC_VOLUMES=(minimoi-staging-mc-agent-state minimoi-staging-mc-agent-auth)
mc_enabled() { [[ -f "$STAGING_MC_ENABLED" ]]; }

# The shared gateway's key database (stage C; mc.sh gateway-keys).
STAGING_KEYS_FILE="$STAGING_ROOT/state/gateway.keys"
STAGING_KEYS_OVERLAY="docker-compose.staging-keys.yml"
STAGING_GATEWAY_ENV="$STAGING_ROOT/gateway.env"
assurance_on() { [[ -f "$STAGING_ROOT/state/assurance" && "$(tr -d '[:space:]' < "$STAGING_ROOT/state/assurance")" == on ]]; }
gateway_keys_on() { [[ -f "$STAGING_KEYS_FILE" && "$(tr -d '[:space:]' < "$STAGING_KEYS_FILE")" == on ]]; }
# CoS's own capped gateway key (cos.sh key): cos.env (600, interpolation only)
# and an overlay that gives Agent A that key instead of the master key, only
# while state/cos.key says "on".
STAGING_COS_ENV="$STAGING_ROOT/cos.env"
STAGING_COS_KEY_FILE="$STAGING_ROOT/state/cos.key"
STAGING_COS_KEY_OVERLAY="docker-compose.staging-cos-key.yml"
# The CoS turn log (Spec 160 path (a)): cos-scheduler's data/cos-turns mount
# and COS_TURNS_DIR. Opt-in: included only while state/cos.turns says "on"
# (cos.sh turns on|off), so it switches off without a rebuild.
STAGING_COS_TURNS_OVERLAY="docker-compose.staging-cos-turns.yml"
STAGING_COS_TURNS_FILE="$STAGING_ROOT/state/cos.turns"
cos_turns_on() { [[ -f "$STAGING_COS_TURNS_FILE" && "$(tr -d '[:space:]' < "$STAGING_COS_TURNS_FILE")" == on ]]; }
# Portal-only memory observability switches (#292). No production effect.
if [[ -z "${STAGING_PORTAL_RELEASE_DIR:-}" && -f "$STAGING_ROOT/state/portal.release" ]]; then
  STAGING_PORTAL_RELEASE_DIR=$(cat "$STAGING_ROOT/state/portal.release")
fi
STAGING_PORTAL_RELEASE_DIR="${STAGING_PORTAL_RELEASE_DIR:-$RELEASE_DIR}"
STAGING_JOBS_FILE="$STAGING_ROOT/state/jobs.status"
STAGING_MC_CAPTURE_FILE="$STAGING_ROOT/state/mc.capture"
jobs_status_on() { [[ -f "$STAGING_JOBS_FILE" && "$(tr -d '[:space:]' < "$STAGING_JOBS_FILE")" == on ]]; }
mc_capture_on() { [[ -f "$STAGING_MC_CAPTURE_FILE" && "$(tr -d '[:space:]' < "$STAGING_MC_CAPTURE_FILE")" == on ]]; }

cos_key_on() { [[ -f "$STAGING_COS_KEY_FILE" && "$(tr -d '[:space:]' < "$STAGING_COS_KEY_FILE")" == on ]]; }

# The portal's Master Craftsman switches (stage B), from state files; both
# default to off. mc.mode: off | stub | openclaw | grok. mc.turns: on | off.
STAGING_MC_MODE_FILE="$STAGING_ROOT/state/mc.mode"
STAGING_MC_TURNS_FILE="$STAGING_ROOT/state/mc.turns"
STAGING_MC_MODES="off stub openclaw grok"
mc_mode() {
  local mode=off
  [[ ! -f "$STAGING_MC_MODE_FILE" ]] || mode=$(tr -d '[:space:]' < "$STAGING_MC_MODE_FILE")
  [[ -n "$mode" ]] || mode=off
  [[ " $STAGING_MC_MODES " == *" $mode "* ]] || die "$STAGING_MC_MODE_FILE says '$mode'; use one of: $STAGING_MC_MODES"
  echo "$mode"
}
mc_turns() {
  local turns=off
  [[ ! -f "$STAGING_MC_TURNS_FILE" ]] || turns=$(tr -d '[:space:]' < "$STAGING_MC_TURNS_FILE")
  case "$turns" in on) echo on ;; ""|off) echo off ;; *) die "$STAGING_MC_TURNS_FILE says '$turns'; use on or off" ;; esac
}

# A network's IPAM gateways, one per line, without Docker's renderings of
# "none": an isolated bridge (gateway_mode_ipv4=isolated) has no gateway, and
# Docker 29 prints "invalid IP" (older versions "<no value>" or nothing).
network_gateways() {
  local line
  docker network inspect -f '{{range .IPAM.Config}}{{printf "%s\n" .Gateway}}{{end}}' "$1" 2>/dev/null \
    | while IFS= read -r line; do
        case "$line" in ""|"invalid IP"|"<no value>") ;; *) echo "$line" ;; esac
      done
}

# IPv4 addresses on a network's bridge interface inside the Docker VM, one per
# line (empty = the bridge has no host address). Needs colima; prints
# "unknown" when the VM cannot be asked.
bridge_ipv4() {
  local id name
  id=$(docker network inspect -f '{{.Id}}' "$1" 2>/dev/null) || { echo unknown; return 0; }
  name=$(docker network inspect -f '{{index .Options "com.docker.network.bridge.name"}}' "$1" 2>/dev/null || true)
  case "$name" in ""|"<no value>") name="br-${id:0:12}" ;; esac
  command -v colima >/dev/null 2>&1 || { echo unknown; return 0; }
  colima ssh -- ip -4 -o addr show dev "$name" 2>/dev/null | awk '{print $4}' || echo unknown
}

# External volumes (docker-compose.staging.yml). `compose down -v` cannot
# remove external volumes, and down.sh refuses -v anyway.
STAGING_VOLUMES=(minimoi-staging-postgres-data minimoi-staging-cos-agent-a-state minimoi-staging-cos-agent-a-auth)

file_mode() { stat -c '%a' "$1" 2>/dev/null || stat -f '%Lp' "$1"; }
die() { echo "staging: $*" >&2; exit 1; }
[[ "$STAGING_PORTAL_RELEASE_DIR" == /* ]] || die "portal release directory must be absolute"
note() { echo "staging: $*"; }

require_absolute_root() {
  case "$STAGING_ROOT" in
    /*) ;;
    *) die "STAGING_ROOT must be an absolute path (got '$STAGING_ROOT')" ;;
  esac
  case "$STAGING_ROOT" in
    /opt/minimoi|/opt/minimoi/*) die "STAGING_ROOT may never be the production root /opt/minimoi" ;;
  esac
}

require_release_files() {
  [[ -f "$RELEASE_DIR/docker-compose.prod.yml" ]] \
    || die "no release worktree at $RELEASE_DIR; run scripts/staging/build.sh <ref> first"
  [[ -f "$RELEASE_DIR/docker-compose.staging.yml" ]] \
    || die "$RELEASE_DIR has no docker-compose.staging.yml; the pinned release predates staging support"
  [[ -f "$STAGING_RELEASE_ENV" ]] \
    || die "missing $STAGING_RELEASE_ENV (image tag); run scripts/staging/build.sh <ref>"
  [[ -f "$STAGING_RELEASE_FILE" ]] \
    || die "missing $STAGING_RELEASE_FILE; run scripts/staging/build.sh <ref>"
}

release_sha() {
  sed -n 's/^sha=//p' "$STAGING_RELEASE_FILE" | tail -n 1
}

# Prints why the release worktree does not match RELEASE (empty when it does).
# A failed build.sh can leave compose files from one commit next to images of
# another; up/down/verify must never pair them.
release_mismatch() {
  local want head
  want=$(release_sha)
  [[ -n "$want" ]] || { echo "$STAGING_RELEASE_FILE has no sha= line"; return 0; }
  head=$(git -C "$RELEASE_DIR" rev-parse HEAD 2>/dev/null || true)
  if [[ "$head" != "$want" ]]; then
    echo "release worktree $RELEASE_DIR is at ${head:-an unknown commit}, but RELEASE pins $want (a build.sh run failed or was interrupted); rerun build.sh until it succeeds"
  fi
}

require_release() {
  require_release_files
  local problem
  problem=$(release_mismatch)
  [[ -z "$problem" ]] || die "$problem"
}

require_env() {
  [[ -f "$STAGING_ENV_FILE" ]] || die "missing $STAGING_ENV_FILE; run scripts/staging/env.sh"
  local mode
  mode=$(file_mode "$STAGING_ENV_FILE")
  [[ "$mode" == "600" ]] || die "$STAGING_ENV_FILE must be mode 600 (is $mode)"
}

release_tag() {
  sed -n 's/^MINIMOI_IMAGE_TAG=//p' "$STAGING_RELEASE_ENV" | tail -n 1
}

# The single compose invocation. Shell variables win over --env-file values,
# so MINIMOI_ROOT always equals this script's STAGING_ROOT.
staging_compose() {
  local arg
  for arg in "$@"; do
    case "$arg" in
      -v|--volumes|--volumes=*) die "refusing 'compose $*': staging volumes are never removed by a script" ;;
    esac
  done
  require_absolute_root
  require_release
  require_env
  local extra=() files=() mode turns
  # MC's relay caller token reaches the portal only through interpolation of
  # its explicit MC_RUNTIME_TOKEN entry: mc.env is never an env_file.
  if [[ -f "$STAGING_MC_ENV" ]]; then
    [[ "$(file_mode "$STAGING_MC_ENV")" == 600 ]] || die "$STAGING_MC_ENV must be mode 600"
    extra=(--env-file "$STAGING_MC_ENV")
  fi
  # The gateway's key database (stage C): an overlay plus gateway.env
  # (interpolation only), only while state/gateway.keys says "on".
  if gateway_keys_on; then
    [[ -f "$RELEASE_DIR/$STAGING_KEYS_OVERLAY" ]] \
      || die "state/gateway.keys is on but the pinned release has no $STAGING_KEYS_OVERLAY"
    [[ -f "$STAGING_GATEWAY_ENV" && "$(file_mode "$STAGING_GATEWAY_ENV")" == 600 ]] \
      || die "state/gateway.keys is on but $STAGING_GATEWAY_ENV is missing or not mode 600 (mc.sh gateway-keys)"
    extra+=(--env-file "$STAGING_GATEWAY_ENV")
    files=(-f "$RELEASE_DIR/$STAGING_KEYS_OVERLAY")
  fi
  # CoS's own capped key (cos.sh key): only with the key database on.
  if cos_key_on; then
    gateway_keys_on || die "state/cos.key is on but the gateway has no key database (state/gateway.keys)"
    [[ -f "$RELEASE_DIR/$STAGING_COS_KEY_OVERLAY" ]] \
      || die "state/cos.key is on but the pinned release has no $STAGING_COS_KEY_OVERLAY"
    [[ -f "$STAGING_COS_ENV" && "$(file_mode "$STAGING_COS_ENV")" == 600 ]] \
      || die "state/cos.key is on but $STAGING_COS_ENV is missing or not mode 600 (cos.sh key)"
    extra+=(--env-file "$STAGING_COS_ENV")
    files+=(-f "$RELEASE_DIR/$STAGING_COS_KEY_OVERLAY")
  fi
  # The CoS turn log (Spec 160 path (a)): only while state/cos.turns says "on"
  # (cos.sh turns on); build.sh makes the folder.
  if cos_turns_on; then
    [[ -f "$RELEASE_DIR/$STAGING_COS_TURNS_OVERLAY" ]] \
      || die "state/cos.turns is on but the pinned release has no $STAGING_COS_TURNS_OVERLAY"
    files+=(-f "$RELEASE_DIR/$STAGING_COS_TURNS_OVERLAY")
  fi
  # Fail closed when the pinned release does not yet contain an overlay.
  if jobs_status_on; then
    [[ -f "$STAGING_PORTAL_RELEASE_DIR/docker-compose.staging-jobs.yml" ]] || die "jobs.status is on but the pinned release lacks its overlay"
    mkdir -p "$STAGING_ROOT/data/jobs"; chmod 700 "$STAGING_ROOT/data/jobs"
    files+=(-f "$STAGING_PORTAL_RELEASE_DIR/docker-compose.staging-jobs.yml")
  fi
  if mc_capture_on; then
    [[ -f "$STAGING_PORTAL_RELEASE_DIR/docker-compose.staging-mc-turns.yml" ]] || die "mc.capture is on but the pinned release lacks its overlay"
    mkdir -p "$STAGING_ROOT/data/mc-turns"; chmod 700 "$STAGING_ROOT/data/mc-turns"
    files+=(-f "$STAGING_PORTAL_RELEASE_DIR/docker-compose.staging-mc-turns.yml")
  fi
  if assurance_on; then
    gateway_keys_on || die "assurance requires the staging gateway key database"
    [[ -f "$RELEASE_DIR/scripts/staging/assurance.compose.yml" ]] || die "missing assurance overlay"
    local credential
    for credential in assurance.env assurance-uat-token; do
      [[ -s "$STAGING_ROOT/config/$credential" && "$(file_mode "$STAGING_ROOT/config/$credential")" == 600 ]] \
        || die "missing or invalid staging assurance credential file"
    done
    files+=(-f "$RELEASE_DIR/scripts/staging/assurance.compose.yml")
  fi
  mode=$(mc_mode)
  turns=$(mc_turns)
  # Ignore any production-only intake filename inherited from the shell.
  MINIMOI_VAULT_READER_ENV_FILE=.env \
  MINIMOI_CURATOR_INTAKE_ENV_FILE=.env \
  MINIMOI_ROOT="$STAGING_ROOT" MINIMOI_GUILD_MC="$mode" MINIMOI_GUILD_MC_TURNS="$turns" docker compose \
    -p "$STAGING_PROJECT" \
    --env-file "$STAGING_ENV_FILE" \
    --env-file "$STAGING_RELEASE_ENV" \
    ${extra[@]+"${extra[@]}"} \
    -f "$RELEASE_DIR/docker-compose.prod.yml" \
    -f "$RELEASE_DIR/docker-compose.staging.yml" \
    ${files[@]+"${files[@]}"} \
    "$@"
}

bots_enabled() { [[ -f "$STAGING_BOTS_FLAG" ]]; }

# The NAMES in the staging .env, one per line (values are never printed).
env_names() {
  sed -n 's/^\([A-Za-z_][A-Za-z0-9_]*\)=.*/\1/p' "$STAGING_ENV_FILE"
}

# One line per problem with the staging bots' Telegram token names, empty when
# none: with bots.on both must be in .env and recorded by env.sh as coming from
# their Keychain test account; with bots off neither may be in .env.
bot_token_problems() {
  local names name want got
  names=$(env_names)
  for name in $STAGING_TELEGRAM_TOKEN_NAMES; do
    want=$(telegram_test_source "$name")
    got=""
    if [[ -f "$STAGING_ENV_SOURCES" ]]; then
      got=$(sed -n "s/^$name //p" "$STAGING_ENV_SOURCES" | tail -n 1)
    fi
    if bots_enabled; then
      if ! grep -qx "$name" <<< "$names"; then
        echo "$name is not in $STAGING_ENV_FILE while bots.on is set (rerun env.sh --force)"
      elif [[ "$got" != "$want" ]]; then
        echo "$name source is '${got:-unrecorded}' in $STAGING_ENV_SOURCES, expected $want (rerun env.sh --force)"
      fi
    elif grep -qx "$name" <<< "$names"; then
      echo "$name is in $STAGING_ENV_FILE while the bots are off (rerun env.sh --force)"
    fi
  done
}

# Commands listening on 127.0.0.1:PORT (or any address), as name(pid) lines.
port_listeners() {
  lsof -nP -iTCP:"$1" -sTCP:LISTEN 2>/dev/null | awk 'NR>1 {print $1"("$2")"}' | sort -u || true
}

# Describes whatever holds PORT other than a staging container (empty when
# the port is free or held only through a staging container's forward).
foreign_port_holder() {
  local port="$1" holders native containers name project others="" staging_held=0 desc=""
  holders=$(port_listeners "$port")
  [[ -n "$holders" ]] || return 0
  native=$(grep -Ev "$STAGING_FORWARDER_RE" <<< "$holders" | tr '\n' ' ' || true)
  containers=$(docker ps --filter "publish=$port" \
    --format '{{.Names}} {{.Label "com.docker.compose.project"}}' 2>/dev/null || true)
  while read -r name project; do
    [[ -n "$name" ]] || continue
    if [[ "$project" == "$STAGING_PROJECT" ]]; then
      staging_held=1
    else
      others="${others}container $name (project ${project:-none}) "
    fi
  done <<< "$containers"
  [[ -z "$native" ]] || desc="native process ${native}"
  desc="$desc$others"
  if [[ -z "$desc" && "$staging_held" == 0 ]]; then
    desc="forwarder $(tr '\n' ' ' <<< "$holders")with no running container publishing it"
  fi
  [[ -z "$desc" ]] || echo "${desc% }"
}

# port_allowed PORT "5001,8767": is PORT in the comma list?
port_allowed() { [[ ",$2," == *",$1,"* ]]; }

# Validates a comma list of ports against STAGING_HOST_PORTS.
check_allow_list() {
  local port
  for port in ${1//,/ }; do
    [[ " $STAGING_HOST_PORTS " == *" $port "* ]] || die "--allow-holder $port is not a staging host port ($STAGING_HOST_PORTS)"
  done
}


