#!/usr/bin/env bash
# Working files (issue 977): send the owner's read-only store consent from the workstation to a host, encrypted.
# Spec: specs/working-files-read-977.md. Runbook: docs/runbooks/working_files.md.
#
#   working_files_consent_put.sh dev|ec2 [path to the consent file]
#
# The owner runs this once after scripts/dropbox_oauth_authorize.py --read-only. It stores the consent file as one
# encrypted value in Parameter Store; the host then takes it with `working_files_worker.sh consent dev|ec2`.
# Guarantees: the value is read from the file by the AWS tool itself (file://), so it is never on a command line, in
# this script's output, or in a command's history. Nothing is printed but names and sizes.
# Refuses: a file that is not a consent record, one that others can read, and one too large for a standard value.
set -euo pipefail
set +x
case "${1:-}" in
  dev) NAME="${MINIMOI_WF_CONSENT_PARAM:-/minimoi/staging/working_files_consent}" ;;
  ec2) NAME="${MINIMOI_WF_CONSENT_PARAM:-/minimoi/production/working_files_consent}" ;;
  *) echo "usage: $0 dev|ec2 [consent file]" >&2; exit 2 ;;
esac
FILE="${2:-$HOME/minimoi-runtime/secrets/working-files-oauth.json}"
REGION="${AWS_REGION:-us-east-1}"; AWS="${AWS:-aws}"; PY="${PYTHON:-python3}"
[[ -f "$FILE" && ! -L "$FILE" ]] || { echo "refusing: no consent file at the given path" >&2; exit 2; }
"$PY" - "$FILE" <<'PY' || { echo "refusing: not a consent record this script will send (see the runbook)" >&2; exit 2; }
import json, os, stat, sys
p = sys.argv[1]
st = os.stat(p)
ok = stat.S_IMODE(st.st_mode) & 0o077 == 0 and 0 < st.st_size <= 4096      # owner-only; a standard value holds 4 KB
d = json.load(open(p))
ok = ok and isinstance(d, dict) and all(isinstance(d.get(k), str) and d[k] for k in ("refresh_token", "account_id", "app"))
sys.exit(0 if ok else 1)
PY
"$AWS" ssm put-parameter --region "$REGION" --name "$NAME" --type SecureString --overwrite \
  --description "MiniMoi working files: read-only store consent (issue 977)" --value "file://$FILE" >/dev/null
echo "consent stored as $NAME ($(wc -c < "$FILE" | tr -d ' ') bytes). On the host: working_files_worker.sh consent $1"
