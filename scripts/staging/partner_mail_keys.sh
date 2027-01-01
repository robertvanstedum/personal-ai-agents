#!/bin/bash
# Copies the keys for the partners' mail from the secret store to the files their services read (specs/partner-mail.md,
# specs/business-mail.md). Runs as root on the staging host. A key that is not saved yet is no error. Prints names, no values.
# Exit 0 when all three are in place, 3 while one is missing. Each file is written whole or not at all, for root only.
#
#   scripts/staging/partner_mail_keys.sh            once
#   scripts/staging/partner_mail_keys.sh wait       every minute until all are in place, for at most three days
set -uo pipefail
SEC="${PARTNER_MAIL_SECRETS:-/opt/minimoi-staging/secrets/partner-mail}"; STORE=/minimoi/staging
umask 077
take() { # name-in-store file
  local new
  mkdir -p "$(dirname "$SEC/$2")"
  new="$(mktemp "$SEC/$2.XXXXXX")" || return 1
  if aws ssm get-parameter --region us-east-1 --name "$STORE/$1" --with-decryption --query Parameter.Value --output text > "$new" 2>/dev/null && [ -s "$new" ]; then
    if cmp -s "$new" "$SEC/$2"; then rm -f "$new"; else mv -f "$new" "$SEC/$2"; echo "$1: in place $(date -u +%FT%TZ)"; fi
    return 0
  fi
  rm -f "$new"; [ -s "$SEC/$2" ]
}
all() {
  local missing=0
  take cos_mail_password cos/password || missing=1
  take mc_mail_password mc/password || missing=1
  take cos_business_mail_key cos/business.json || missing=1
  return $missing
}
if [ "${1:-}" != wait ]; then all && exit 0; exit 3; fi
for _ in $(seq 1 4320); do all && { echo "all in place"; exit 0; }; sleep 60; done
echo "a key is still missing after three days; start this again"; exit 3
