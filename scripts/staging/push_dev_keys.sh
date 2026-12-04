#!/bin/bash
# #787 Dev (dev.minimoi.ai, EC2): make the VAPID key pair and Chief of Staff's raise token ON THE HOST.
# The owner runs this once, from the Mac:
#   ~/minimoi-runtime/operators/dev-to-aws-staging-20261030/ssm_run.sh <checkout>/scripts/staging/push_dev_keys.sh 120
# Nothing secret leaves the host or is printed: the private key and the token are root 0600 files there. It prints only
# the public key (not secret) and the token's SHA-256, and keeps both in push/public.env for the Dev slice to read.
# It refuses to replace an existing key: a new key means every device must subscribe again.
set -euo pipefail
R=/opt/minimoi-staging
KEY=$R/push/vapid-private.pem
TOKEN=$R/push-raise/token
if [ -e "$KEY" ] || [ -e "$TOKEN" ]; then
  echo "refused: a Dev push key or token already exists; nothing changed"; exit 2
fi
install -d -m 0700 -o root -g root "$R/push" "$R/push-raise"
( umask 077; openssl ecparam -name prime256v1 -genkey -noout -out "$KEY.tmp" && mv "$KEY.tmp" "$KEY" )
( umask 077; openssl rand -hex 32 > "$TOKEN.tmp" && mv "$TOKEN.tmp" "$TOKEN" )
PUBLIC=$(openssl ec -in "$KEY" -pubout -outform DER 2>/dev/null | tail -c 65 | base64 | tr '+/' '-_' | tr -d '=\n')
HASH=$(tr -d '\n' < "$TOKEN" | sha256sum | cut -d' ' -f1)
( umask 077; printf 'MINIMOI_PUSH_VAPID_PUBLIC=%s\nMINIMOI_PUSH_RAISE_TOKENS=chief-of-staff:%s\n' "$PUBLIC" "$HASH" > "$R/push/public.env" )
echo "public key (${#PUBLIC} chars): $PUBLIC"
echo "raise token hash: chief-of-staff:$HASH"
stat -c '%a %U %n' "$R/push" "$KEY" "$R/push-raise" "$TOKEN" "$R/push/public.env"
