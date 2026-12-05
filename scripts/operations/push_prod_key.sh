#!/bin/bash
# #787 production: make the VAPID private key and store it in Parameter Store, once. The production version of
# scripts/staging/push_dev_keys.sh. The owner runs it on the Mac, with the production AWS profile:
#   AWS_PROFILE=<production profile> bash scripts/operations/push_prod_key.sh
# Then, on the EC2 host: sudo /opt/minimoi/scripts/deploy_mc_container_ec2.sh push on
# (that projects the key, makes Chief of Staff's raise token and sets the .env keys; docs/runbooks/push_notifications.md).
#
# The key is made in a private temp folder, sent as a SecureString and erased; it is never printed. Only the public key
# (87 characters, not secret) is printed, so it can be compared with what `push on` derives on the host.
# It refuses to replace an existing key: a new key means every device must subscribe again. If the parameter cannot be
# read for any reason other than "not found", it stops and changes nothing.
set -euo pipefail
PARAM=/minimoi/production/push_vapid_private_key
REGION=${AWS_REGION:-us-east-1}
AWS=${MINIMOI_AWS_CLI:-aws}          # tests put a fake here

die() { echo "push_prod_key: refused: $*" >&2; exit 2; }
command -v "$AWS" >/dev/null 2>&1 || die "no aws command"
command -v openssl >/dev/null 2>&1 || die "no openssl"

set +e
probe=$("$AWS" ssm get-parameter --region "$REGION" --name "$PARAM" --query Parameter.Version --output text 2>&1 >/dev/null)
found=$?
set -e
if [[ $found -eq 0 ]]; then
  die "$PARAM already exists; nothing changed (a new key would make every device subscribe again)"
fi
[[ "$probe" == *ParameterNotFound* ]] || die "cannot tell whether $PARAM exists (check the AWS profile); nothing changed"

umask 077
dir=$(mktemp -d)
erase() {
  if [[ -f "$dir/vapid.pem" ]]; then
    rm -P "$dir/vapid.pem" 2>/dev/null || shred -u "$dir/vapid.pem" 2>/dev/null || rm -f "$dir/vapid.pem"
  fi
  rmdir "$dir" 2>/dev/null || true
}
trap erase EXIT
openssl ecparam -name prime256v1 -genkey -noout -out "$dir/vapid.pem" 2>/dev/null
openssl ec -in "$dir/vapid.pem" -noout -text 2>/dev/null | grep -qE 'prime256v1|P-256' || die "the new key is not P-256"
public=$(openssl ec -in "$dir/vapid.pem" -pubout -outform DER 2>/dev/null | tail -c 65 | base64 | tr -d '\n' \
  | tr '+/' '-_' | tr -d '=')
[[ "$public" =~ ^[A-Za-z0-9_-]{87}$ ]] || die "could not derive the public key"
# No --overwrite: Parameter Store itself refuses an existing name, so a race cannot replace a key either.
"$AWS" ssm put-parameter --region "$REGION" --name "$PARAM" --type SecureString --value "file://$dir/vapid.pem" \
  --query Version --output text >/dev/null
echo "stored $PARAM (SecureString; the private key was not printed and is erased here)"
echo "public key (${#public} chars): $public"
echo "next, on the EC2 host: sudo /opt/minimoi/scripts/deploy_mc_container_ec2.sh push on"
echo "  it should log the same public key"
