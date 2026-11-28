#!/bin/sh
# Load the baseline rules and routing into Grafana Cloud (WS3 Wave 2). Run by the release lead on Robert's word,
# from production (its role reads SSM), with Docker for the pinned mimirtool image.
#
#   grafana_apply.sh check      which SSM parameters exist (names only)
#   grafana_apply.sh diff       what `rules sync` would change (dry run)
#   grafana_apply.sh rules      sync config/observability/rules/minimoi_baseline.yaml to the hosted ruler
#   grafana_apply.sh routing    load alertmanager.yml + telegram.tmpl into the hosted Alertmanager
#
# Inputs, created by Robert in SSM under /minimoi/production/grafana_cloud/ (agents never handle the values):
#   ruler_url, ruler_user               the stack's Prometheus URL and instance id                (String)
#   alertmanager_url, alertmanager_user the stack's Alertmanager URL and instance id              (String)
#   admin_token                         access-policy token: rules:read/write, alerts:read/write  (SecureString)
# and, for routing, /minimoi/production/ops_telegram_bot_token and /minimoi/production/grafana_deadman_url.
#
# Secrets travel only in the environment (docker run -e NAME, never NAME=value on a command line) and in a 0600
# rendered copy under a private temporary folder, removed on exit. Nothing is echoed.
# Rollback: `mimirtool rules delete` / `alertmanager delete` by hand, or load the previous commit's files.
# Test hooks: AWS, DOCKER, PYTHON, MIMIRTOOL_IMAGE.
set -eu

mode="${1:-check}"
here="$(cd "$(dirname "$0")/../.." && pwd)"
conf="$here/config/observability"
aws_bin="${AWS:-aws}"
docker_bin="${DOCKER:-docker}"
image="${MIMIRTOOL_IMAGE:-grafana/mimirtool:latest}"     # pin the digest at install (VERSIONS.md)
gc=/minimoi/production/grafana_cloud
RULES_NAMES="$gc/ruler_url $gc/ruler_user $gc/admin_token"
ROUTING_NAMES="$gc/alertmanager_url $gc/alertmanager_user $gc/admin_token /minimoi/production/ops_telegram_bot_token /minimoi/production/grafana_deadman_url"

param() {
  "$aws_bin" ssm get-parameter --region us-east-1 --name "$1" --with-decryption --query Parameter.Value \
    --output text 2>/dev/null
}

exists() {
  [ "$("$aws_bin" ssm describe-parameters --region us-east-1 --parameter-filters "Key=Name,Values=$1" \
        --query 'length(Parameters)' --output text 2>/dev/null || echo 0)" = 1 ]
}

mimir() {   # mimirtool in the pinned image, as the calling user; address, tenant and key in the environment only
  dir="$1"; shift
  "$docker_bin" run --rm --user "$(id -u):$(id -g)" -e MIMIR_ADDRESS -e MIMIR_TENANT_ID -e MIMIR_API_KEY \
    -v "$dir:/work:ro" -w /work "$image" "$@"
}

private_dir() {
  work="$(umask 077; mktemp -d)"
  trap 'rm -rf "$work"' EXIT INT TERM
}

case "$mode" in
  check)
    missing=0
    for n in $(printf '%s\n' $RULES_NAMES $ROUTING_NAMES | sort -u); do
      if exists "$n"; then echo "present $n"; else echo "missing $n"; missing=1; fi
    done
    exit "$missing" ;;
  diff|rules)
    MIMIR_ADDRESS="$(param "$gc/ruler_url")"; MIMIR_TENANT_ID="$(param "$gc/ruler_user")"; MIMIR_API_KEY="$(param "$gc/admin_token")"
    export MIMIR_ADDRESS MIMIR_TENANT_ID MIMIR_API_KEY
    [ -n "$MIMIR_ADDRESS" ] && [ -n "$MIMIR_TENANT_ID" ] && [ -n "$MIMIR_API_KEY" ] || { echo "ruler parameters missing (run check)" >&2; exit 1; }
    private_dir
    "${PYTHON:-/usr/bin/python3}" -I -B "$here/scripts/observability/render.py" rules "$conf/rules/minimoi_baseline.yaml" "$work/minimoi_baseline.yaml"
    if [ "$mode" = diff ]; then
      mimir "$work" rules diff --rule-files=minimoi_baseline.yaml --namespaces=minimoi-baseline
    else
      mimir "$work" rules sync --rule-files=minimoi_baseline.yaml --namespaces=minimoi-baseline   # never touches other namespaces
    fi ;;
  routing)
    MIMIR_ADDRESS="$(param "$gc/alertmanager_url")"; MIMIR_TENANT_ID="$(param "$gc/alertmanager_user")"; MIMIR_API_KEY="$(param "$gc/admin_token")"
    OPS_TELEGRAM_BOT_TOKEN="$(param /minimoi/production/ops_telegram_bot_token)"
    GRAFANA_DEADMAN_URL="$(param /minimoi/production/grafana_deadman_url)"
    export MIMIR_ADDRESS MIMIR_TENANT_ID MIMIR_API_KEY OPS_TELEGRAM_BOT_TOKEN GRAFANA_DEADMAN_URL
    for v in "$MIMIR_ADDRESS" "$MIMIR_TENANT_ID" "$MIMIR_API_KEY" "$OPS_TELEGRAM_BOT_TOKEN" "$GRAFANA_DEADMAN_URL"; do
      [ -n "$v" ] || { echo "routing parameters missing (run check)" >&2; exit 1; }
    done
    private_dir
    "${PYTHON:-/usr/bin/python3}" -I -B "$here/scripts/observability/render.py" routing "$conf/alertmanager.yml" "$work/alertmanager.yml"
    cp "$conf/templates/telegram.tmpl" "$work/telegram.tmpl"
    mimir "$work" alertmanager load alertmanager.yml telegram.tmpl ;;
  *) echo "usage: $0 check|diff|rules|routing" >&2; exit 2 ;;
esac
