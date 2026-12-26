#!/bin/bash
# The working-files worker on a host (issue 977): once a minute, read the owner's working store and publish the
# server's private copy. Usage: run | install dev|ec2 | remove dev|ec2 | consent dev|ec2 | status
# Build spec: specs/working-files-read-977.md. Runbook: docs/runbooks/working_files.md.
#
# Layout under $BASE/working-files (dev: /opt/minimoi-staging, ec2: /opt/minimoi):
#   replica/   the copy. Mounted read-only into the two tool services (portal, CoS scheduler). No agent mounts it.
#   secrets/   registry.json, oauth.json (0600), app_key (0600). Only the worker's own short-lived container sees it.
# The worker runs in a throwaway container of the CoS scheduler's image, so it needs nothing installed on the host
# and the partners' services never hold the store's consent. It prints counts and a reason code, never a file name.
set -euo pipefail
umask 022
# The installed copy lives in <base>/scripts, so "status" by hand reads its own host's copy without a setting.
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
[[ -d "$HERE/working-files" ]] || HERE=/opt/minimoi
BASE="${MINIMOI_WF_BASE:-$HERE}"
WF="$BASE/working-files"; REPLICA="$WF/replica"; SECRETS="${MINIMOI_WF_SECRETS:-$WF/secrets}"
MIRROR="${MINIMOI_PLANNING_ROOT:-$BASE/planning}/tree"
FROM="${MINIMOI_WF_IMAGE_FROM:-minimoi-cos-scheduler}"
ETC="${MINIMOI_ETC:-/etc}"; SCTL="${SYSTEMCTL:-systemctl}"; DOCKER="${DOCKER:-docker}"; AWSCLI="${AWSCLI:-aws}"; PYTHON="${PYTHON:-python3}"
now() { date -u +%Y-%m-%dT%H:%M:%SZ; }

filed() {  # one line for the lookup: the mirror's own status plus how far it is behind. Missing stays missing.
  local a="" b=""
  [[ -f "$MIRROR/PLANNING_STATUS.txt" ]] && a="$(head -n 1 "$MIRROR/PLANNING_STATUS.txt")"
  [[ -f "$MIRROR/PLANNING_BEHIND.txt" ]] && b="$(head -n 1 "$MIRROR/PLANNING_BEHIND.txt")"
  [[ -n "$a" ]] || return 0
  printf '%s %s\n' "$a" "$b" > "$REPLICA/.filed_status.tmp"; chmod 0644 "$REPLICA/.filed_status.tmp"
  mv -f "$REPLICA/.filed_status.tmp" "$REPLICA/filed_status.txt"
}

run() {
  install -d -m 0755 "$WF" "$REPLICA"
  if command -v flock >/dev/null; then exec 9>"$WF/.lock"; flock -n 9 || exit 0; fi
  filed || true
  local image rc=0
  image="$("$DOCKER" inspect -f '{{.Config.Image}}' "$FROM" 2>/dev/null)" || { echo "$(now) working-files: failed reason=no-image"; exit 1; }
  "$DOCKER" run --rm --name minimoi-working-files-sync --user "$(stat -c %u:%g "$SECRETS")" \
    --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges \
    -v "$SECRETS:/secrets" -v "$REPLICA:/replica" \
    -e MINIMOI_DROPBOX=1 -e MINIMOI_DROPBOX_REGISTRY=/secrets/registry.json \
    -e MINIMOI_DROPBOX_OAUTH_STORE=/secrets/oauth.json -e MINIMOI_DROPBOX_APP_KEY_FILE=/secrets/app_key \
    -e MINIMOI_WORKING_VIEW_ROOT=/replica -e PYTHONDONTWRITEBYTECODE=1 \
    --entrypoint python "$image" -m core.shared_files.working_sync | sed "s/^/$(now) /" || rc=$?
  exit "$rc"
}

install_host() {  # $1 = dev | ec2
  local base=/opt/minimoi; [[ "$1" == dev ]] && base=/opt/minimoi-staging
  local u="$ETC/systemd/system" d="$base/scripts"
  mkdir -p "$u" "$d" "$base/working-files/replica"
  cp "${BASH_SOURCE[0]}" "$d/.wfw.tmp" && chmod 0755 "$d/.wfw.tmp" && mv -f "$d/.wfw.tmp" "$d/working_files_worker.sh"
  printf '[Unit]\nDescription=MiniMoi working-files copy (issue 977)\nAfter=network-online.target docker.service\n[Service]\nType=oneshot\nEnvironment=MINIMOI_WF_BASE=%s\nEnvironment=MINIMOI_WF_SECRETS=%s\nEnvironment=MINIMOI_PLANNING_ROOT=%s/planning\nExecStart=%s/working_files_worker.sh run\n' \
    "$base" "${MINIMOI_WF_SECRETS:-$base/working-files/secrets}" "$base" "$d" > "$u/minimoi-working-files.service"
  printf '[Unit]\nDescription=MiniMoi working-files copy, every minute\n[Timer]\nOnBootSec=2min\nOnCalendar=*:0/1\nAccuracySec=5s\n[Install]\nWantedBy=timers.target\n' \
    > "$u/minimoi-working-files.timer"
  "$SCTL" daemon-reload; "$SCTL" enable --now minimoi-working-files.timer
  echo "installed the working-files timer ($base)"
}

remove_host() {
  "$SCTL" disable --now minimoi-working-files.timer || true
  rm -f "$ETC/systemd/system/minimoi-working-files."{timer,service}; "$SCTL" daemon-reload
  echo "removed the working-files timer; the copy and the secrets are left in place"
}

consent() {  # $1 = dev | ec2. Takes the owner's read-only consent from Parameter Store into the secrets folder.
  # Guarantees: the value goes from the AWS tool into a 0600 file and is never printed; the old consent is replaced
  # only by a complete, valid record for the same store account as the register names. Refuses anything else.
  local name="${MINIMOI_WF_CONSENT_PARAM:-/minimoi/production/working_files_consent}" region="${AWS_REGION:-us-east-1}"
  [[ "$1" == dev ]] && name="${MINIMOI_WF_CONSENT_PARAM:-/minimoi/staging/working_files_consent}"
  local tmp="$SECRETS/.oauth.json.new"
  [[ -d "$SECRETS" && -f "$SECRETS/registry.json" ]] || { echo "consent: no secrets folder with a register here"; exit 2; }
  ( umask 077; "$AWSCLI" ssm get-parameter --region "$region" --name "$name" --with-decryption \
      --query Parameter.Value --output text > "$tmp" 2>/dev/null ) || { rm -f "$tmp"; echo "consent: could not read $name"; exit 1; }
  "$PYTHON" - "$tmp" "$SECRETS/registry.json" <<'PY' || { rm -f "$tmp"; echo "consent: refused, the old consent stays"; exit 1; }
import json, sys
d, reg = json.load(open(sys.argv[1])), json.load(open(sys.argv[2]))
ok = isinstance(d, dict) and all(isinstance(d.get(k), str) and d[k] for k in ("refresh_token", "account_id", "app"))
sys.exit(0 if ok and d["account_id"] == reg.get("account") and d["app"] == reg.get("app") else 1)
PY
  chown --reference="$SECRETS/registry.json" "$tmp" 2>/dev/null || true
  chmod 0600 "$tmp"; mv -f "$tmp" "$SECRETS/oauth.json"
  echo "$(now) consent: installed from $name"
}
case "${1:-} ${2:-}" in
  "run "*) run ;;
  "install dev"|"install ec2") install_host "$2" ;;
  "remove dev"|"remove ec2") remove_host ;;
  "consent dev"|"consent ec2") consent "$2" ;;
  "status "*) cat "$REPLICA/status.json" 2>/dev/null || echo "no pass recorded"; cat "$REPLICA/filed_status.txt" 2>/dev/null || true ;;
  *) echo "usage: $0 run | install dev|ec2 | remove dev|ec2 | consent dev|ec2 | status" >&2; exit 2 ;;
esac
