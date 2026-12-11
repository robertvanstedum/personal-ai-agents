#!/bin/sh
# Send the morning record's gatherer from this checkout to AWS staging and install it there (block 7).
# Only committed files go (git archive of HEAD). Restarts and rebuilds nothing.
set -eu

ssm="${MINIMOI_SSM_RUN:-$HOME/minimoi-runtime/operators/dev-to-aws-staging-20261030/ssm_run.sh}"
cd "$(dirname "$0")/../.."
commit="$(git rev-parse --short=12 HEAD)"
script="$(mktemp)"
trap 'rm -f "$script"' EXIT
{
  echo 'set -eu'
  echo 'work="$(mktemp -d)"; trap '\''rm -rf "$work"'\'' EXIT'
  echo 'base64 -d <<'\''BUNDLE'\'' | tar -xzf - -C "$work"'
  git archive --format=tar HEAD core/__init__.py core/jobs/__init__.py core/jobs/alert.py core/jobs/status.py \
    core/morning utils/__init__.py utils/credential_scrub.py scripts/watch/watch.py config/watch.json scripts/morning | gzip -9 | base64
  echo 'BUNDLE'
  echo 'sh "$work/scripts/morning/install_staging.sh" --from "$work"'
  echo "echo from $commit"
  echo 'journalctl -u minimoi-morning-record.service -n 5 --no-pager'
  echo 'systemctl list-timers minimoi-morning-record.timer --no-pager'
} > "$script"
RAW_PUBLIC_OUTPUT=1 "$ssm" "$script" 600
