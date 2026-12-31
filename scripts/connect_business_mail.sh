#!/bin/bash
# Turns Zoho's one-time code into the lasting key for reading the owner's business mailbox, and saves it in the secret store
# (specs/business-mail.md). The owner runs it within minutes of making the code, and pastes three things from Zoho's API
# console. Nothing he pastes is shown, kept in the shell history or put in a process list. Running it again replaces the key.
# Usage: scripts/connect_business_mail.sh [staging|production]
set -euo pipefail
where="${1:-staging}"
case "$where" in staging|production) ;; *) echo "Say staging or production."; exit 2 ;; esac
read -rsp "Client ID (not shown): " id; echo
read -rsp "Client Secret (not shown): " secret; echo
read -rsp "Code (not shown): " code; echo
printf '%s\n%s\n%s\n' "$id" "$secret" "$code" | python3 -I -c '
import json, sys, urllib.parse, urllib.request
cid, secret, code = (line.strip() for line in sys.stdin.read().splitlines()[:3])
form = urllib.parse.urlencode(dict(grant_type="authorization_code", client_id=cid, client_secret=secret, code=code)).encode()
try:
    with urllib.request.urlopen("https://accounts.zoho.com/oauth/v2/token", form, timeout=20) as got:
        answer = json.load(got)
except Exception as error:
    sys.exit(f"Zoho did not answer ({type(error).__name__}). Nothing was saved.")
if not answer.get("refresh_token"):
    why = str(answer.get("error", "no lasting key came back"))[:60]
    sys.exit(f"Zoho refused: {why}. The code may have ended; make a new one. Nothing was saved.")
wider = [s for s in str(answer.get("scope", "")).replace(",", " ").split() if not s.upper().endswith(".READ")]
if wider:
    sys.exit("This code allows more than reading. Make a new one with only the three READ scopes. Nothing was saved.")
json.dump(dict(client_id=cid, client_secret=secret, refresh_token=answer["refresh_token"]), sys.stdout)
' | { key="$(cat)"; [ -n "$key" ] || exit 1; printf '%s' "$key" | aws ssm put-parameter --region us-east-1 \
  --name "/minimoi/$where/cos_business_mail_key" --type SecureString --overwrite --value file:///dev/stdin --query Version --output text >/dev/null; }
echo "Saved for $where."
