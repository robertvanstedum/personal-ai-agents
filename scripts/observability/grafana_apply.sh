#!/bin/sh
# Load the baseline into the Grafana Cloud stack's Grafana-managed alerting (WS3 Wave 2). Run by the release lead on
# Robert's word, from production (its role reads SSM). Needs only python3 (scripts/observability/grafana_api.py).
#
#   grafana_apply.sh check       SSM names present? then: token works, the stack's Prometheus data source, what exists
#   grafana_apply.sh plan        what rules and routing would change (writes nothing)
#   grafana_apply.sh rules       Prometheus-format rules -> Grafana-managed rules, folder "minimoi-baseline" only
#   grafana_apply.sh routing     Telegram + healthchecks contact points, quiet hours, the notification policy tree
#   grafana_apply.sh dashboard   the platform overview board
#
# Inputs, created by Robert in SSM (agents never handle the values):
#   /minimoi/production/grafana_cloud/grafana_url        https://<stack>.grafana.net                       (String)
#   /minimoi/production/grafana_cloud/grafana_sa_token   service-account token, role Editor, in the stack  (SecureString)
#   /minimoi/production/ops_telegram_bot_token           the ops bot (Wave 0b)                             (SecureString)
#   /minimoi/production/grafana_deadman_url              healthchecks.io check "grafana-watchdog"          (SecureString)
# Values travel only in the environment of the python3 process: never on a command line, never printed.
# Rollback: load the previous commit's files the same way; DELETE /api/v1/provisioning/policies resets the tree.
# Test hooks: AWS, PYTHON.
set -eu

mode="${1:-check}"
here="$(cd "$(dirname "$0")/../.." && pwd)"
aws_bin="${AWS:-aws}"
py="${PYTHON:-/usr/bin/python3}"
gc=/minimoi/production/grafana_cloud
BASE_NAMES="$gc/grafana_url $gc/grafana_sa_token"
ROUTING_NAMES="/minimoi/production/ops_telegram_bot_token /minimoi/production/grafana_deadman_url"

param() {
  "$aws_bin" ssm get-parameter --region us-east-1 --name "$1" --with-decryption --query Parameter.Value \
    --output text 2>/dev/null || true
}

exists() {
  [ "$("$aws_bin" ssm describe-parameters --region us-east-1 --parameter-filters "Key=Name,Values=$1" \
        --query 'length(Parameters)' --output text 2>/dev/null || echo 0)" = 1 ]
}

case "$mode" in
  check|plan|rules|routing|dashboard) ;;
  *) echo "usage: $0 check|plan|rules|routing|dashboard" >&2; exit 2 ;;
esac

if [ "$mode" = check ]; then
  missing=0
  for n in $BASE_NAMES $ROUTING_NAMES; do
    if exists "$n"; then echo "present $n"; else echo "missing $n"; missing=1; fi
  done
  [ "$missing" = 0 ] || exit 1
fi

GRAFANA_URL="$(param "$gc/grafana_url")"; GRAFANA_TOKEN="$(param "$gc/grafana_sa_token")"
[ -n "$GRAFANA_URL" ] && [ -n "$GRAFANA_TOKEN" ] || { echo "grafana_url or grafana_sa_token missing (run check)" >&2; exit 1; }
export GRAFANA_URL GRAFANA_TOKEN
if [ "$mode" = routing ] || [ "$mode" = plan ]; then
  OPS_TELEGRAM_BOT_TOKEN="$(param /minimoi/production/ops_telegram_bot_token)"
  GRAFANA_DEADMAN_URL="$(param /minimoi/production/grafana_deadman_url)"
  export OPS_TELEGRAM_BOT_TOKEN GRAFANA_DEADMAN_URL
fi
exec "$py" -I -B "$here/scripts/observability/grafana_api.py" "$mode"
