#!/bin/bash
# Saves one partner's Gmail app password in the secret store (issue 958; specs/partner-mail.md). The owner runs it and types
# the password; it is not shown, not kept in the shell history and not in any process list. Saving again replaces it.
# Usage: scripts/set_partner_mail_password.sh cos|mc [staging|production]
set -euo pipefail
who="${1:-}"; where="${2:-staging}"
case "$who" in cos|mc) ;; *) echo "Say cos or mc."; exit 2 ;; esac
case "$where" in staging|production) ;; *) echo "Say staging or production."; exit 2 ;; esac
read -rsp "App password for $who, $where (not shown): " word; echo
word="$(printf '%s' "$word" | tr -d '[:space:]')"
# Google's app passwords are 16 letters. Anything else is probably the account's own password, which must not be kept.
if ! [[ "$word" =~ ^[a-z]{16}$ ]]; then echo "That is not an app password (16 letters). Nothing was saved."; exit 1; fi
printf '%s' "$word" | aws ssm put-parameter --region us-east-1 --name "/minimoi/$where/${who}_mail_password" \
  --type SecureString --overwrite --value file:///dev/stdin --query Version --output text >/dev/null
echo "Saved for $who, $where."
