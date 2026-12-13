#!/bin/bash
# Master Craftsman's own container on EC2 (spec_mc_agent_container v0.2 §5 and §7b; runbook docs/runbooks/mc_container_prod.md).
#
#   deploy_mc_container_ec2.sh deploy <mc-agent-vX.Y.Z[-n]>   start or update the MC project. Never touches the portal.
#   deploy_mc_container_ec2.sh status                         containers, relay health and which chat partner the portal uses
#   deploy_mc_container_ec2.sh switch mc|cos                  point the Guild chat at MC's container (mc) or back at CoS (cos)
#   deploy_mc_container_ec2.sh collect                        move MC's capture blocks into the private judgment store
#   deploy_mc_container_ec2.sh approve-policy "<words>"       record Robert's approval of the exact prod policy digest
#   deploy_mc_container_ec2.sh issues on|off                  MC's GitHub issue writes (comments, tickets) on or off
#   deploy_mc_container_ec2.sh notices prepare                host files for the notices release (run BEFORE merging it)
#   deploy_mc_container_ec2.sh notices on [<agent hashes>]|off|status   action-waiting notices on or off
#   deploy_mc_container_ec2.sh push on|off|status                       phone push (#787) on or off
#
# The MC project is its own compose project (minimoi-mc). Tokens are generated on the host into /opt/minimoi/mc/mc.env
# (root, 0600) and never printed. The portal's caller token is the same relay caller token, written into
# /opt/minimoi/.env as MC_RUNTIME_TOKEN only by `switch mc`. Switching re-runs the ordinary scoped deploy for the portal
# alone at its current image tag, so it takes the exact path every release takes.
set -euo pipefail

ROOT=/opt/minimoi
MC_DIR=$ROOT/mc
MC_ENV=$MC_DIR/mc.env
MAIN_ENV=$ROOT/.env
COMPOSE_FILE=$ROOT/docker-compose.mc.prod.yml
# MC's 1.2 production layer: present only once an operator placed it, on Robert's word; absent, nothing changes.
MC_LAYER=$ROOT/docker-compose.mc-1-2-production.yml
JUDGMENT=$ROOT/private/judgment
JUDGMENT_TOOL=$ROOT/scripts/judgment_store.py
# MC's conversation records inside its own state volume (agent mc-chat). Read only through a copy: opening the live
# database from the host would create root-owned side files in MC's volume.
MC_DB_DIR=/var/lib/docker/volumes/minimoi-mc-state/_data/agents/mc-chat/agent
CRON_FILE=/etc/cron.d/minimoi-mc-judgment
REPO_REFRESH=$ROOT/scripts/mc_repo_refresh.sh
REGISTRY=332704997792.dkr.ecr.us-east-1.amazonaws.com
RELAY_URL=http://mc-relay:8790/v1
CHAT_MODEL=openclaw/mc-chat
# MC's GitHub token: fine-grained, this repo only, Issues read/write (Robert makes it; runbook). Never printed.
ISSUES_TOKEN_PARAM=/minimoi/production/mc_github_issues_token
ISSUES_TOKEN_FILE=$MC_DIR/portal/github-issues-token
# Build supervision (#365): the approvals bot's token (Robert makes it with BotFather) and its root-only copy.
APPROVALS_TOKEN_PARAM=/minimoi/production/telegram_approvals_bot_token
SUPERVISOR_DIR=$ROOT/supervisor
# Action-waiting notices (planning-studio/operations/specs/SPEC_ACTION_WAITING_NOTICES_v0.2_2026-10-29.md): the notices
# bot's token (Robert makes the bot with BotFather), its root-only copy, the store folder (inside data/guild), and the
# two auth files the portal now keeps on the host (pending registrations, reset requests).
NOTICES_TOKEN_PARAM=/minimoi/production/telegram_notices_bot_token
NOTICES_DIR=$ROOT/notices
NOTICES_DATA=$ROOT/data/guild/notices          # inside the portal's guild mount and its daily backup
# Phone push (#787; docs/runbooks/push_notifications.md): the VAPID private key (the owner makes it and stores it in
# Parameter Store; runbook), its root-only copy, Chief of Staff's raise token for the portal's door (generated here,
# never printed; only its hash goes into .env) and the subscriptions folder (inside the guild mount and its backup).
PUSH_KEY_PARAM=/minimoi/production/push_vapid_private_key
PUSH_DIR=$ROOT/push
PUSH_RAISE_DIR=$ROOT/push-raise
PUSH_DATA=$ROOT/data/guild/push
TAG_ERE='^mc-agent-v[0-9]+\.[0-9]+\.[0-9]+(-[A-Za-z0-9]+(\.[A-Za-z0-9]+)*)?$'

log() { echo "mc-container: $*"; }
die() { echo "mc-container: REFUSED: $*" >&2; exit 2; }
mc_compose() {
  if [[ -f "$MC_LAYER" ]]; then
    # The image is the tag being released, never a value left in mc.env (the shell's value beats --env-file).
    MC_IMAGE_TAG="$1" MINIMOI_MC_IMAGE="$REGISTRY/minimoi/cos-scheduler:$1" \
      docker-compose -p minimoi-mc --env-file "$MC_ENV" -f "$COMPOSE_FILE" -f "$MC_LAYER" "${@:2}"
  else
    MC_IMAGE_TAG="$1" docker-compose -p minimoi-mc --env-file "$MC_ENV" -f "$COMPOSE_FILE" "${@:2}"
  fi
}

refresh_mc_layer() {
  # A layer already switched on follows the release bundle. It is never created here: placing it is the opt-in, and its
  # required settings may not exist yet. A setting the new copy needs and the host lacks stops the pull, with MC untouched.
  local bundled="$ROOT/mc-release/${MC_LAYER##*/}"
  if [[ -f "$MC_LAYER" && -f "$bundled" ]]; then
    install -m 0644 "$bundled" "$MC_LAYER"
  fi
}
env_value() { sed -n "s/^$2=//p" "$1" | tail -1; }

gateway_listening() {   # STARTED_AT: true once the gateway in the current mc-agent container has opened its server
  # Read the whole log before matching. `docker logs | grep -q` under pipefail fails once grep leaves early and docker
  # is still writing (status 141), which failed the 11 Dec release after MC's gateway was already listening.
  local logs
  logs="$(docker logs --since "$1" minimoi-mc-agent 2>&1)" || return 1
  [[ "$logs" == *"http server listening"* ]]
}

relay_health() {
  # From inside the relay container (no host port exists). Prints the HTTP status only.
  docker exec minimoi-mc-relay node -e \
    "fetch('http://127.0.0.1:8790/healthz').then(r=>{console.log(r.status)}).catch(()=>{console.log('down')})" 2>/dev/null || echo down
}

prepare() {
  install -d -m 0750 -o 1000 -g 1000 "$MC_DIR/work" "$MC_DIR/inbox" "$MC_DIR/workshops" "$MC_DIR/apprenticeship"
  # 0711, not 0700: the repo's owner (uid 1000) must pass through to it. Nothing here can be listed, and each thing inside keeps its own mode.
  install -d -m 0711 -o root -g root "$MC_DIR"
  # The judgment store: owner-only and never mounted into any container (spec §7b). The collector runs as root.
  install -d -m 0700 -o root -g root "$ROOT/private" "$JUDGMENT"
  # Nightly collection inside the standing batch window (midnight-6am Chicago), after the other early jobs.
  ( umask 022
    printf 'CRON_TZ=America/Chicago\n50 4 * * * root %s collect >> %s/logs/mc-judgment-collect.log 2>&1\n' \
      "$ROOT/scripts/deploy_mc_container_ec2.sh" "$ROOT" > "$CRON_FILE" )
  # The 04:40 refresh of MC's repository copy has its own script and cron file (shipped by the main deploy).
  if [[ -d "$MC_DIR/repo" && -f "$REPO_REFRESH" ]]; then
    MINIMOI_MC_DIR="$MC_DIR" bash "$REPO_REFRESH" install-cron || log "WARNING: the repository refresh schedule was not written"
  fi
  if [[ ! -f "$MC_ENV" ]]; then
    ( umask 077
      printf 'MC_CONTAINER_GATEWAY_TOKEN=%s\nMC_RELAY_CALLER_TOKEN=%s\n' \
        "$(openssl rand -hex 32)" "$(openssl rand -hex 32)" > "$MC_ENV" )
    log "generated MC tokens in $MC_ENV (not printed)"
  fi
  chmod 0600 "$MC_ENV"
  docker network inspect minimoi-mc-portal >/dev/null 2>&1 \
    || die "network minimoi-mc-portal is missing; it is created by the main deploy (docker-compose.prod.yml)"
  # Phase 2: MC's own tools credential and the Mac agent worker's credential (the portal holds only their hashes),
  # and MC's capped search key minted inside the gateway (the master key never leaves it).
  grep -q '^MC_TOOLS_TOKEN=' "$MC_ENV" || printf 'MC_TOOLS_TOKEN=%s\n' "$(openssl rand -base64 48 | tr -d '/+=\n' | cut -c1-48)" >> "$MC_ENV"
  grep -q '^MC_WORKER_TOKEN=' "$MC_ENV" || printf 'MC_WORKER_TOKEN=%s\n' "$(openssl rand -base64 48 | tr -d '/+=\n' | cut -c1-48)" >> "$MC_ENV"
  grep -q '^MC_SEARCH_KEY=' "$MC_ENV" || mint_search_key
  # MC's web fetch (#584): the portal's credential for the mc-fetch service. mc-fetch gets it from mc.env; the portal
  # reads the same value from /run/secrets/mc/mc-fetch-token (written below). Never printed.
  grep -q '^MC_FETCH_TOKEN=' "$MC_ENV" || printf 'MC_FETCH_TOKEN=%s\n' "$(openssl rand -base64 48 | tr -d '/+=\n' | cut -c1-48)" >> "$MC_ENV"
  # Governed artifacts (same path inside MC as the portal names).
  install -d -m 0750 -o 1000 -g 1000 "$MC_DIR/artifacts"
  # The portal's MC files (mounted read-only at /run/secrets/mc) and stores. The policy comes from the release; its
  # authority record only from `approve-policy` with Robert's words; registries start empty.
  install -d -m 0700 -o root -g root "$MC_DIR/portal" "$ROOT/data/mc-lessons"
  install -m 0600 -o root -g root "$ROOT/mc-release/mc-policy.prod.json" "$MC_DIR/portal/mc-policy.prod.json"
  ( umask 077; env_value "$MC_ENV" MC_FETCH_TOKEN > "$MC_DIR/portal/mc-fetch-token.tmp" )
  chown root:root "$MC_DIR/portal/mc-fetch-token.tmp"; chmod 0600 "$MC_DIR/portal/mc-fetch-token.tmp"
  mv -f "$MC_DIR/portal/mc-fetch-token.tmp" "$MC_DIR/portal/mc-fetch-token"
  [[ -f "$MC_DIR/portal/approved-handoff-registry.json" ]] || ( umask 077; echo '{"handoffs":{}}' > "$MC_DIR/portal/approved-handoff-registry.json" )
  [[ -f "$MC_DIR/portal/task-watch-registry.json" ]] || ( umask 077; echo '{"subscriptions":[]}' > "$MC_DIR/portal/task-watch-registry.json" )
  [[ -f "$MC_DIR/portal/enrollment.json" ]] || log "note: $MC_DIR/portal/enrollment.json absent until the Mac worker is enrolled (agent contact stays off)"
}

mint_search_key() {
  local out
  # A gateway without its key database cannot issue per-agent keys (prod, 26 Oct). Then MC runs with web search off
  # and says so; nothing else depends on it, and no shared or master key ever stands in.
  out=$(docker exec -i minimoi-model-gateway python3 - 2>/dev/null <<'PY'
import json, os, urllib.request as u
master = os.environ["LITELLM_MASTER_KEY"]
req = u.Request("http://127.0.0.1:4000/key/generate", method="POST",
    headers={"Authorization": "Bearer " + master, "Content-Type": "application/json"},
    data=json.dumps({"models": ["minimoi-cos-web-search"], "allowed_routes": ["/v1/responses", "/responses"],
                     "max_budget": 5.0, "budget_duration": "30d", "rpm_limit": 10,
                     "key_alias": "mc-search-" + os.urandom(3).hex(),
                     "metadata": {"role": "guild.mc.search", "caller": "deploy"}}).encode())
print(json.loads(u.urlopen(req, timeout=60).read())["key"])
PY
) || true
  if [[ ! "$out" =~ ^sk-[A-Za-z0-9_-]{16,200}$ ]]; then
    log "WARNING: MC's search key could not be minted (gateway key database unavailable?); MC web search stays OFF"
    return 0
  fi
  printf 'MC_SEARCH_KEY=%s\n' "$out" >> "$MC_ENV"
  log "minted MC's capped search key (\$5 / 30 days, search route only); not printed"
}

sha() { printf '%s' "$1" | sha256sum | cut -d' ' -f1; }

approve_policy() {
  # Robert's approval of the exact prod policy digest, in his own words. Nothing else writes the authority record.
  local words="${1:-}" digest revision
  [[ -n "$words" ]] || die 'approve-policy "<Robert'"'"'s exact words of approval>"'
  digest=$(docker exec minimoi-portal python3 -m core.mc_tools.policy digest /run/secrets/mc/mc-policy.prod.json)
  revision=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["revision"])' "$MC_DIR/portal/mc-policy.prod.json")
  ( umask 077; python3 - "$digest" "$revision" "$words" > "$MC_DIR/portal/mc-policy.prod.authority.json" <<'PY'
import datetime, json, sys
digest, revision, words = sys.argv[1:4]
print(json.dumps({"schema": "mc-policy-authority/1", "revision": revision, "digest": digest, "approved_by": "robert",
                  "approved_at": datetime.datetime.now(datetime.timezone.utc).isoformat(), "ref": words}))
PY
  )
  docker exec minimoi-portal python3 -m core.mc_tools.policy check /run/secrets/mc/mc-policy.prod.json \
    /run/secrets/mc/mc-policy.prod.authority.json || die "policy check failed"
  log "policy ${revision} (${digest:0:12}) approved by Robert"
}

first_repo_copy() {   # TAG: a self-contained copy of the repository (main), made before MC starts and mounts part of it
  [[ -d "$MC_DIR/repo/.git" ]] && return 0
  [[ -f "$REPO_REFRESH" ]] || die "missing $REPO_REFRESH; the main deploy installs it"
  [[ -d "$MC_DIR/repo" ]] || install -d -m 0755 -o 1000 -g 1000 "$MC_DIR/repo"
  # The same confined step as every later refresh. A copy that is already there but could not be updated is left as it is.
  MINIMOI_MC_DIR="$MC_DIR" MINIMOI_MC_REFRESH_IMAGE="$REGISTRY/minimoi/cos-scheduler:$1" bash "$REPO_REFRESH" refresh \
    || [[ -d "$MC_DIR/repo/prototype-lab" ]] || die "could not make MC's repository copy"
  MINIMOI_MC_DIR="$MC_DIR" bash "$REPO_REFRESH" install-cron || log "WARNING: the repository refresh schedule was not written"
}

deploy() {
  local tag="${1:-}"
  [[ "$tag" =~ $TAG_ERE ]] || die "invalid release tag '$tag'"
  test -f "$COMPOSE_FILE" || die "missing $COMPOSE_FILE"
  prepare
  refresh_mc_layer
  aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin "$REGISTRY" >/dev/null
  mc_compose "$tag" pull
  first_repo_copy "$tag"
  mc_compose "$tag" up -d --remove-orphans
  echo "$tag" > "$MC_DIR/RELEASE"
  for _ in $(seq 1 36); do
    [[ "$(relay_health)" == "200" ]] && break
    sleep 10
  done
  [[ "$(relay_health)" == "200" ]] || { docker logs --tail 40 minimoi-mc-agent 2>&1 | tail -20; die "relay not healthy"; }
  # #619 (15 Nov): the relay is healthy before MC's own gateway is. A new gateway can wait out the old one's owner lease
  # for minutes, and the release must not report success until MC can answer. Wait for this container's gateway.
  local started
  started="$(docker inspect -f '{{.State.StartedAt}}' minimoi-mc-agent)"
  for _ in $(seq 1 60); do
    gateway_listening "$started" && break
    sleep 10
  done
  gateway_listening "$started" || { docker logs --tail 40 minimoi-mc-agent 2>&1 | tail -20; die "MC gateway not listening after 10 minutes"; }
  log "MC project on $tag; relay healthy and MC's gateway listening. The portal is unchanged (switch separately)."
}

status() {
  docker ps -a --filter name=minimoi-mc- --format '{{.Names}} {{.Image}} {{.Status}}' | sort
  echo "release: $(cat "$MC_DIR/RELEASE" 2>/dev/null || echo none)"
  echo "relay health: $(relay_health)"
  echo "portal chat partner (.env): $(env_value "$MAIN_ENV" MINIMOI_GUILD_CHAT)"
  echo "portal chat partner (running): $(docker exec minimoi-portal printenv MINIMOI_GUILD_CHAT 2>/dev/null || echo unknown)"
}

set_env_keys() {
  # Rewrite only the named keys in /opt/minimoi/.env, atomically, keeping a timestamped backup. Values never printed.
  local backup="$MAIN_ENV.bak-mc-switch-$(date -u +%Y%m%dT%H%M%SZ)"
  cp -p "$MAIN_ENV" "$backup"
  local tmp; tmp=$(mktemp "$MAIN_ENV.mc-switch.XXXXXX")
  cp -p "$MAIN_ENV" "$tmp"
  while [[ $# -gt 0 ]]; do
    local key="$1" value="$2"; shift 2
    local next; next=$(mktemp "$MAIN_ENV.mc-next.XXXXXX")
    grep -v "^${key}=" "$tmp" > "$next" || true
    [[ -n "$value" ]] && printf '%s=%s\n' "$key" "$value" >> "$next"
    mv "$next" "$tmp"
  done
  chmod --reference="$backup" "$tmp"; chown --reference="$backup" "$tmp"
  mv "$tmp" "$MAIN_ENV"
  log "updated $MAIN_ENV (backup $backup)"
}

switch() {
  local to="${1:-}"
  local tag; tag=$(docker inspect --format '{{.Config.Image}}' minimoi-portal | sed 's/.*://')
  [[ -n "$tag" ]] || die "cannot read the running portal tag"
  case "$to" in
    mc)
      test -f "$MC_ENV" || die "MC project not deployed"
      [[ "$(relay_health)" == "200" ]] || die "MC relay is not healthy; not switching"
      [[ -f "$MC_DIR/portal/mc-policy.prod.authority.json" ]] || die "no policy authority yet (approve-policy)"
      local worker_sha=""
      # The Mac worker's token is generated on the Mac; only its hash comes here (MC_WORKER_TOKEN_SHA256), so the secret
      # never passes through SSM command history. A host-generated MC_WORKER_TOKEN is the fallback.
      if [[ -f "$MC_DIR/portal/enrollment.json" ]]; then
        worker_sha=$(env_value "$MC_ENV" MC_WORKER_TOKEN_SHA256)
        [[ "$worker_sha" =~ ^[0-9a-f]{64}$ ]] || worker_sha=$(sha "$(env_value "$MC_ENV" MC_WORKER_TOKEN)")
      fi
      set_env_keys MINIMOI_GUILD_CHAT mc MC_RUNTIME_URL "$RELAY_URL" MC_RUNTIME_CHAT_MODEL "$CHAT_MODEL" \
                   MC_RUNTIME_TOKEN "$(env_value "$MC_ENV" MC_RELAY_CALLER_TOKEN)" \
                   MINIMOI_MC_TOOLS 1 MINIMOI_MC_TOOLS_TOKEN_SHA256 "$(sha "$(env_value "$MC_ENV" MC_TOOLS_TOKEN)")" \
                   MINIMOI_MC_DELEGATION 1 MINIMOI_MC_AGENT_WORKER_TOKEN_SHA256 "$worker_sha" \
                   MINIMOI_MC_WORKER_PUBLIC "$([[ -n "$worker_sha" ]] && echo 1)"
      ;;
    cos)
      set_env_keys MINIMOI_GUILD_CHAT cos MC_RUNTIME_URL "" MC_RUNTIME_CHAT_MODEL "" MC_RUNTIME_TOKEN "" \
                   MINIMOI_MC_TOOLS "" MINIMOI_MC_TOOLS_TOKEN_SHA256 "" MINIMOI_MC_DELEGATION "" \
                   MINIMOI_MC_AGENT_WORKER_TOKEN_SHA256 "" MINIMOI_MC_WORKER_PUBLIC "" \
                   MINIMOI_MC_TOOLS_TICKETS "" MINIMOI_MC_TOOLS_COMMENTS "" MINIMOI_MC_DELEGATION_RUNNER_TOKEN_SHA256 ""
      ;;
    *) die "switch mc|cos";;
  esac
  "$ROOT/scripts/deploy_scoped_release.sh" "$tag" portal
  log "portal chat partner now: $(docker exec minimoi-portal printenv MINIMOI_GUILD_CHAT)"
  docker logs --since 5m minimoi-portal 2>&1 | grep -E "guild mounts: production activation" | tail -1 || true
}

issues() {
  # Project MC's issues-only GitHub token from Parameter Store into the portal's MC folder (root 0600, mounted read-only
  # at /run/secrets/mc) and turn issue comments and tickets on; `off` removes both. Re-run `on` after rotating the token.
  local to="${1:-}" tag
  tag=$(docker inspect --format '{{.Config.Image}}' minimoi-portal | sed 's/.*://')
  [[ -n "$tag" ]] || die "cannot read the running portal tag"
  case "$to" in
    on)
      [[ "$(env_value "$MAIN_ENV" MINIMOI_MC_TOOLS)" == 1 ]] || die "MC's tools are off (switch mc first)"
      local tmp; tmp=$(mktemp "$MC_DIR/portal/.issues-token.XXXXXX")
      aws ssm get-parameter --region us-east-1 --name "$ISSUES_TOKEN_PARAM" --with-decryption \
        --query Parameter.Value --output text > "$tmp" 2>/dev/null \
        || { rm -f "$tmp"; die "cannot read $ISSUES_TOKEN_PARAM from Parameter Store"; }
      # A fine-grained token only (github_pat_…): a classic token cannot be scoped to one repository's issues.
      grep -qE '^github_pat_[A-Za-z0-9_]{20,240}$' "$tmp" \
        || { rm -f "$tmp"; die "$ISSUES_TOKEN_PARAM is not a fine-grained GitHub token (github_pat_...)"; }
      chown root:root "$tmp"; chmod 0600 "$tmp"; mv -f "$tmp" "$ISSUES_TOKEN_FILE"
      log "projected MC's GitHub issues token into $ISSUES_TOKEN_FILE (not printed)"
      set_env_keys MINIMOI_MC_TOOLS_TICKETS 1 MINIMOI_MC_TOOLS_COMMENTS 1
      ;;
    off)
      rm -f "$ISSUES_TOKEN_FILE"
      set_env_keys MINIMOI_MC_TOOLS_TICKETS "" MINIMOI_MC_TOOLS_COMMENTS ""
      ;;
    *) die "issues on|off";;
  esac
  "$ROOT/scripts/deploy_scoped_release.sh" "$tag" portal
  docker exec minimoi-portal python3 -c 'import os
from minimoi_portal.guild_ui import mc_tools_wiring as w
cfg = w.settings(os.environ)
print("mc-container: issue comments", "on" if cfg and w.issue_commenter(cfg) else "off",
      "| tickets", "on" if cfg and w.issue_filer(cfg) else "off")'
}

supervision() {
  # Build supervision (#365; docs/runbooks/supervision.md). `on <sha256>`: project the approvals bot token from
  # Parameter Store (root 0600, read-only in the supervisor), record the Mac sync token's HASH (the token itself is made
  # and kept on the Mac), turn the portal's path on, start or recreate the supervisor on the portal's tag, redeploy the
  # portal alone. `off`: stop the supervisor, clear both keys, remove the token copy. Run the migrations first.
  local to="${1:-}" tag
  tag=$(docker inspect --format '{{.Config.Image}}' minimoi-portal | sed 's/.*://')
  [[ -n "$tag" ]] || die "cannot read the running portal tag"
  local compose=(docker-compose --project-name minimoi -f "$ROOT/docker-compose.prod.yml")
  # Host runtime P1-a's production layer, when switched on: the same layer every deploy script adds (never sourced),
  # so the supervisor is recreated with its runtime link and the authority's timers.
  if [[ -f "$ROOT/docker-compose.runtime.prod.yml" ]]; then
    compose+=(-f "$ROOT/docker-compose.runtime.prod.yml")
  fi
  case "$to" in
    on)
      local worker_sha="${2:-}"
      [[ "$worker_sha" =~ ^[0-9a-f]{64}$ ]] || die "supervision on <sha256 of the Mac sync token>"
      [[ "$(docker exec postgres-ai-agents psql -U postgres -d personal_agents -Atc \
            "select to_regclass('guild.supervision_decisions') is not null")" == "t" ]] \
        || die "supervision tables missing (mc_prod_db_migrate.sh apply first)"
      install -d -m 0700 -o root -g root "$SUPERVISOR_DIR"
      local tmp; tmp=$(mktemp "$SUPERVISOR_DIR/.token.XXXXXX")
      aws ssm get-parameter --region us-east-1 --name "$APPROVALS_TOKEN_PARAM" --with-decryption \
        --query Parameter.Value --output text > "$tmp" 2>/dev/null \
        || { rm -f "$tmp"; die "cannot read $APPROVALS_TOKEN_PARAM from Parameter Store"; }
      grep -qE '^[0-9]{5,15}:[A-Za-z0-9_-]{30,64}$' "$tmp" \
        || { rm -f "$tmp"; die "$APPROVALS_TOKEN_PARAM is not a Telegram bot token"; }
      chown root:root "$tmp"; chmod 0600 "$tmp"; mv -f "$tmp" "$SUPERVISOR_DIR/approvals-bot-token"
      log "projected the approvals bot token into $SUPERVISOR_DIR (not printed)"
      set_env_keys MINIMOI_SUPERVISION 1 MINIMOI_SUPERVISION_WORKER_TOKEN_SHA256 "$worker_sha"
      MINIMOI_IMAGE_TAG="$tag" "${compose[@]}" --profile supervisor up -d --no-deps supervisor
      "$ROOT/scripts/deploy_scoped_release.sh" "$tag" portal
      ;;
    off)
      # With the host runtime's layer on, the supervisor runs the authority's timers: removing it would leave a version
      # 2 portal with no sweeper. Roll the runtime back first (P1-A_RESULT.md §6.7), then switch supervision off.
      if [[ -f "$ROOT/docker-compose.runtime.prod.yml" ]]; then
        die "the host runtime's layer is on ($ROOT/docker-compose.runtime.prod.yml): roll it back first (switch_on rollback-check, then remove the layer), then supervision off"
      fi
      "${compose[@]}" --profile supervisor rm -sf supervisor || true
      rm -f "$SUPERVISOR_DIR/approvals-bot-token"
      set_env_keys MINIMOI_SUPERVISION "" MINIMOI_SUPERVISION_WORKER_TOKEN_SHA256 ""
      "$ROOT/scripts/deploy_scoped_release.sh" "$tag" portal
      ;;
    status) ;;
    *) die "supervision on <sha256>|off|status";;
  esac
  echo "supervision (.env): $(env_value "$MAIN_ENV" MINIMOI_SUPERVISION)"
  echo "supervisor: $(docker inspect --format '{{.Config.Image}} {{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}' minimoi-supervisor 2>/dev/null || echo absent)"
  docker logs --since 30m minimoi-supervisor 2>&1 | grep -E "check-in|supervisor up|decision" | tail -5 || true
}

runner() {
  # The Mac delegation runner's door (#365): `on <sha256>` records the runner token's HASH (the token is made and
  # kept in the Mac's Keychain by install_delegation_runner.sh) and redeploys the portal alone; `off` clears it.
  local to="${1:-}" tag
  tag=$(docker inspect --format '{{.Config.Image}}' minimoi-portal | sed 's/.*://')
  [[ -n "$tag" ]] || die "cannot read the running portal tag"
  case "$to" in
    on)
      [[ "${2:-}" =~ ^[0-9a-f]{64}$ ]] || die "runner on <sha256 of the Mac runner token>"
      [[ "$(env_value "$MAIN_ENV" MINIMOI_MC_DELEGATION)" == 1 ]] || die "delegation is off (switch mc first)"
      set_env_keys MINIMOI_MC_DELEGATION_RUNNER_TOKEN_SHA256 "$2" ;;
    off) set_env_keys MINIMOI_MC_DELEGATION_RUNNER_TOKEN_SHA256 "" ;;
    *) die "runner on <sha256>|off";;
  esac
  "$ROOT/scripts/deploy_scoped_release.sh" "$tag" portal
  docker logs --since 5m minimoi-portal 2>&1 | grep -E "delegation: runner door" | tail -1 || true
}

portal_binds() {
  # 0 when the running portal already has a mount at this container path.
  docker inspect --format '{{range .Mounts}}{{.Destination}}{{"\n"}}{{end}}' minimoi-portal 2>/dev/null | grep -qx "$1"
}

notices_prepare() {
  # Before the release that adds the notices binds: the two folders, and pending.json / reset_requests.json as host
  # files (they live only in the portal's container layer until then). It fails closed: only a confirmed "the running
  # portal has no such file" may start an empty one, and an existing host file is never replaced by an empty one.
  # Copies are validated, written atomically (temp, then rename) and the previous host copy is kept, dated.
  # The release itself takes a final copy just before it recreates the portal (deploy_scoped_release.sh), so requests
  # made or answered between this copy and the release are carried over; only the seconds between that final copy and
  # the old portal stopping remain uncovered.
  install -d -m 0700 -o root -g root "$NOTICES_DIR" "$NOTICES_DATA"
  [[ -f "$ROOT/auth/users.json" ]] || die "$ROOT/auth/users.json missing; cannot take its owner and mode"
  [[ "$(docker inspect --format '{{.State.Running}}' minimoi-portal 2>/dev/null)" == "true" ]] \
    || die "minimoi-portal is not running (or docker cannot be asked); nothing changed"
  local name target host tmp rc key
  for name in pending.json reset_requests.json; do
    target=/app/minimoi_portal/auth/$name
    host=$ROOT/auth/$name
    key=$([[ "$name" == pending.json ]] && echo pending || echo requests)
    if portal_binds "$target"; then
      [[ -f "$host" && ! -L "$host" ]] || die "$host is bound but is not a regular file"
      log "$name: already a host file ($host); nothing to copy"
      continue
    fi
    [[ -d "$host" || -L "$host" ]] && die "$host is a directory or a link (a bind made it?); move it aside first"
    rc=0
    docker exec minimoi-portal test -e "$target" || rc=$?
    if (( rc == 1 )); then
      if [[ -f "$host" ]]; then
        log "$name: the running portal has none; keeping the existing host file"
      else
        tmp=$(mktemp "$host.XXXXXX")
        printf '{"%s": []}\n' "$key" > "$tmp"
        chown --reference="$ROOT/auth/users.json" "$tmp"; chmod --reference="$ROOT/auth/users.json" "$tmp"
        mv -f "$tmp" "$host"
        log "$name: the running portal has none; created empty"
      fi
      continue
    fi
    (( rc == 0 )) || die "cannot tell whether the running portal has $name (docker exec exit $rc); nothing changed"
    tmp=$(mktemp "$host.XXXXXX")
    docker cp "minimoi-portal:$target" "$tmp" >/dev/null 2>&1 \
      || { rm -f "$tmp"; die "could not copy $name out of the running portal; the host file is untouched"; }
    python3 - "$tmp" "$key" <<'PY' || { rm -f "$tmp"; die "$name from the running portal is not valid (a write in progress?); retry; the host file is untouched"; }
import json, sys
data = json.load(open(sys.argv[1]))
if not isinstance(data, dict) or not isinstance(data.get(sys.argv[2], []), list):
    raise SystemExit(1)
PY
    [[ -f "$host" ]] && cp -p "$host" "$host.bak-notices-$(date -u +%Y%m%dT%H%M%SZ)"
    chown --reference="$ROOT/auth/users.json" "$tmp"; chmod --reference="$ROOT/auth/users.json" "$tmp"
    mv -f "$tmp" "$host"
    log "$name: copied from the running portal"
  done
  log "prepared. Until the release: requests made after this copy are not in it, and requests answered after this copy"
  log "are still in it. The release's final copy (deploy_scoped_release.sh, just before the portal is recreated)"
  log "replaces both with the live files; only the seconds between that copy and the old portal stopping stay open."
}

notices() {
  # `prepare`: see notices_prepare. `on [claude-code:<sha256>,codex:<sha256>]`: project the notices bot token from
  # Parameter Store (root 0600, read-only in the portal, never printed), set the mode (and the agents' token HASHES when
  # given) in .env, redeploy the portal alone. `off`: mode off, token copy removed, portal redeployed. `status`.
  local to="${1:-}" tag
  case "$to" in
    prepare) notices_prepare; return ;;
    status) ;;
    on|off)
      tag=$(docker inspect --format '{{.Config.Image}}' minimoi-portal | sed 's/.*://')
      [[ -n "$tag" ]] || die "cannot read the running portal tag"
      ;;
    *) die "notices prepare|on [<agent hashes>]|off|status";;
  esac
  case "$to" in
    on)
      local hashes="${2:-}" name
      # partnership: the task worker's own hash, so its failed-task notices are raised (minimoi_1_2_prod_bind.py keeps it in .env).
      [[ -z "$hashes" || "$hashes" =~ ^(claude-code|codex|partnership):[0-9a-f]{64}(,(claude-code|codex|partnership):[0-9a-f]{64}){0,2}$ ]] \
        || die "notices on [claude-code:<sha256>,codex:<sha256>,partnership:<sha256>] (waiting.py install prints the first two)"
      for name in pending.json reset_requests.json; do
        [[ -f "$ROOT/auth/$name" ]] || die "$ROOT/auth/$name missing: run notices prepare first"
      done
      install -d -m 0700 -o root -g root "$NOTICES_DIR" "$NOTICES_DATA"
      local tmp; tmp=$(mktemp "$NOTICES_DIR/.token.XXXXXX")
      aws ssm get-parameter --region us-east-1 --name "$NOTICES_TOKEN_PARAM" --with-decryption \
        --query Parameter.Value --output text > "$tmp" 2>/dev/null \
        || { rm -f "$tmp"; die "cannot read $NOTICES_TOKEN_PARAM from Parameter Store"; }
      grep -qE '^[0-9]{5,15}:[A-Za-z0-9_-]{30,64}$' "$tmp" \
        || { rm -f "$tmp"; die "$NOTICES_TOKEN_PARAM is not a Telegram bot token"; }
      chown root:root "$tmp"; chmod 0600 "$tmp"; mv -f "$tmp" "$NOTICES_DIR/bot-token"
      log "projected the notices bot token into $NOTICES_DIR (not printed)"
      if [[ -n "$hashes" ]]; then
        set_env_keys MINIMOI_ACTION_NOTICES on MINIMOI_ACTION_NOTICES_AGENT_TOKENS "$hashes"
      else
        set_env_keys MINIMOI_ACTION_NOTICES on
      fi
      "$ROOT/scripts/deploy_scoped_release.sh" "$tag" portal
      ;;
    off)
      set_env_keys MINIMOI_ACTION_NOTICES off
      rm -f "$NOTICES_DIR/bot-token"
      "$ROOT/scripts/deploy_scoped_release.sh" "$tag" portal
      ;;
  esac
  echo "notices (.env): $(env_value "$MAIN_ENV" MINIMOI_ACTION_NOTICES)"
  echo "notices (running): $(docker exec minimoi-portal printenv MINIMOI_ACTION_NOTICES 2>/dev/null || echo unknown)"
  echo "token file: $([[ -f "$NOTICES_DIR/bot-token" ]] && echo present || echo absent)"
  local f
  for f in pending.json reset_requests.json; do
    echo "$f: $(portal_binds "/app/minimoi_portal/auth/$f" && echo 'host file (bound)' || echo 'container only (not bound)')"
  done
  echo "service: $(docker exec minimoi-portal python3 -m minimoi_portal.action_waiting status 2>/dev/null || echo unavailable)"
}

collect() {
  test -f "$MC_DB_DIR/openclaw-agent.sqlite" || { log "no MC records yet; nothing to collect"; return 0; }
  local copy; copy=$(mktemp -d /root/mc-judgment-copy.XXXXXX)
  trap 'rm -rf "$copy"' RETURN
  # The database and its write-ahead log together, so the copy holds every committed turn.
  cp -p "$MC_DB_DIR/openclaw-agent.sqlite" "$copy/"
  [[ -f "$MC_DB_DIR/openclaw-agent.sqlite-wal" ]] && cp -p "$MC_DB_DIR/openclaw-agent.sqlite-wal" "$copy/"
  python3 "$JUDGMENT_TOOL" --store "$JUDGMENT" --db "$copy/openclaw-agent.sqlite" collect --apply
}

push() {
  # `on`: project the VAPID private key from Parameter Store (root 0600, read-only in the portal, never printed), derive
  # its public key, make Chief of Staff's raise token once (root 0600, read-only in cos-scheduler), set the switch, the
  # public key, the token's HASH and the raise URL in .env, then redeploy the portal and cos-scheduler, each at the tag
  # it runs now. `off`: switch off, raise URL emptied, key copy removed, both redeployed; the owner's devices are kept,
  # so `on` again needs no re-subscribe (same key). `status`.
  local to="${1:-}" portal_tag cos_tag
  case "$to" in
    status) ;;
    on|off)
      portal_tag=$(docker inspect --format '{{.Config.Image}}' minimoi-portal | sed 's/.*://')
      cos_tag=$(docker inspect --format '{{.Config.Image}}' minimoi-cos-scheduler | sed 's/.*://')
      [[ -n "$portal_tag" && -n "$cos_tag" ]] || die "cannot read the running portal and cos-scheduler tags"
      ;;
    *) die "push on|off|status";;
  esac
  case "$to" in
    on)
      install -d -m 0700 -o root -g root "$PUSH_DIR" "$PUSH_RAISE_DIR" "$PUSH_DATA"
      local tmp; tmp=$(mktemp "$PUSH_DIR/.key.XXXXXX")
      aws ssm get-parameter --region us-east-1 --name "$PUSH_KEY_PARAM" --with-decryption \
        --query Parameter.Value --output text > "$tmp" 2>/dev/null \
        || { rm -f "$tmp"; die "cannot read $PUSH_KEY_PARAM from Parameter Store"; }
      openssl ec -in "$tmp" -noout -text 2>/dev/null | grep -qE 'prime256v1|P-256' \
        || { rm -f "$tmp"; die "$PUSH_KEY_PARAM is not a P-256 private key"; }
      chown root:root "$tmp"; chmod 0600 "$tmp"; mv -f "$tmp" "$PUSH_DIR/vapid-private.pem"
      local public
      public=$(openssl ec -in "$PUSH_DIR/vapid-private.pem" -pubout -outform DER 2>/dev/null | tail -c 65 \
        | base64 -w0 | tr '+/' '-_' | tr -d '=')
      [[ "$public" =~ ^[A-Za-z0-9_-]{87}$ ]] || die "could not derive the VAPID public key"
      log "projected the VAPID private key into $PUSH_DIR (not printed); public key $public"
      if [[ ! -s "$PUSH_RAISE_DIR/token" ]]; then
        tmp=$(mktemp "$PUSH_RAISE_DIR/.token.XXXXXX")
        openssl rand -hex 32 > "$tmp"
        chown root:root "$tmp"; chmod 0600 "$tmp"; mv -f "$tmp" "$PUSH_RAISE_DIR/token"
        log "made Chief of Staff's raise token in $PUSH_RAISE_DIR (not printed)"
      fi
      local digest; digest=$(tr -d '\n' < "$PUSH_RAISE_DIR/token" | sha256sum | cut -d' ' -f1)
      set_env_keys MINIMOI_PUSH on MINIMOI_PUSH_VAPID_PUBLIC "$public" \
        MINIMOI_PUSH_RAISE_TOKENS "chief-of-staff:$digest" MINIMOI_PUSH_RAISE_URL http://portal:5001
      "$ROOT/scripts/deploy_scoped_release.sh" "$portal_tag" portal
      "$ROOT/scripts/deploy_scoped_release.sh" "$cos_tag" cos-scheduler
      ;;
    off)
      set_env_keys MINIMOI_PUSH off MINIMOI_PUSH_RAISE_URL ""
      rm -f "$PUSH_DIR/vapid-private.pem"
      "$ROOT/scripts/deploy_scoped_release.sh" "$portal_tag" portal
      "$ROOT/scripts/deploy_scoped_release.sh" "$cos_tag" cos-scheduler
      ;;
  esac
  echo "push (.env): $(env_value "$MAIN_ENV" MINIMOI_PUSH)"
  echo "push (running): $(docker exec minimoi-portal printenv MINIMOI_PUSH 2>/dev/null || echo unknown)"
  echo "key file: $([[ -f "$PUSH_DIR/vapid-private.pem" ]] && echo present || echo absent)"
  echo "raise token: $([[ -s "$PUSH_RAISE_DIR/token" ]] && echo present || echo absent)"
  echo "raise URL (cos-scheduler): $(docker exec minimoi-cos-scheduler printenv MINIMOI_PUSH_RAISE_URL 2>/dev/null || echo unknown)"
}

case "${1:-}" in
  deploy) deploy "${2:-}";;
  status) status;;
  switch) switch "${2:-}";;
  collect) collect;;
  approve-policy) approve_policy "${2:-}";;
  issues) issues "${2:-}";;
  supervision) supervision "${2:-}" "${3:-}";;
  runner) runner "${2:-}" "${3:-}";;
  notices) notices "${2:-}" "${3:-}";;
  push) push "${2:-}";;
  *) echo "usage: $0 deploy <mc-agent-vX.Y.Z> | status | switch mc|cos | collect | approve-policy \"<words>\" | issues on|off | supervision on <sha256>|off|status | runner on <sha256>|off | notices prepare|on [<hashes>]|off|status | push on|off|status" >&2; exit 2;;
esac
