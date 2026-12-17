#!/bin/bash
set -euo pipefail
set +x
umask 077
exec 9>/opt/minimoi-staging/uat/.uat.lock
flock -n 9
image=minimoi-staging/uat-runner:pw1.49.1
docker image inspect "$image" >/dev/null
d=$(mktemp -d)
trap 'rm -f "$d/token"; rmdir "$d"' EXIT
aws ssm get-parameter --name /minimoi/staging/uat_signin_token --with-decryption --query Parameter.Value --output text > "$d/token"
docker run --rm --init --shm-size 256m --memory 900m -e HOME=/tmp \
 -v "$d/token:/run/uat_token:ro" -v "$PWD/staging/browser.py:/tmp/browser.py:ro" "$image" python3 /tmp/browser.py
