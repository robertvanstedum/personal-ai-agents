#!/bin/bash
# Run only with an isolated, patched checkout. Does not switch a shared route.
set -euo pipefail
app=$(cd "${1:?Provide a disposable patched MiniMoi checkout}" && pwd)
wheel="${2:?Provide the full path to the candidate wheel}"
test -f "$app/tests/native_review/test_host.py"
test -f "$wheel"
export PATH="$(pg_config --bindir):$PATH"
trial=$(mktemp -d /tmp/nchost.XXXXXXXX)
trap 'pg_ctl -D "$trial/db" -m fast -w stop >/dev/null 2>&1 || true; if [[ "$trial" == /tmp/nchost.???????? ]]; then rm -rf -- "$trial"; fi' EXIT
mkdir -m 700 "$trial/home" "$trial/tmp"
python -m pip install --no-deps --no-index --no-cache-dir --target "$trial/lib" "$wheel"
initdb -U lab_owner -D "$trial/db" -A trust --encoding=UTF8 --locale=C >/dev/null
pg_ctl -D "$trial/db" -l "$trial/log" -o "-h '' -k $trial -p 55442" -w start
cd "$app"
env -i PATH="$PATH" HOME="$trial/home" TMPDIR="$trial/tmp" \
  PYTHONPATH="$trial/lib" PYTHONDONTWRITEBYTECODE=1 DISABLE_TELEGRAM_POLL=1 \
  NATIVE_REVIEW_TEST_DSN="host=$trial user=lab_owner port=55442 dbname=postgres" \
  NATIVE_REVIEW_BROWSER=1 NATIVE_REVIEW_CHROMIUM="${NATIVE_REVIEW_CHROMIUM:-}" \
  python -m pytest -p no:cacheprovider -q --tb=short -rs tests/native_review/test_host.py |tee "$trial/result"
if grep -E '[0-9]+ skipped' "$trial/result"; then exit 1; fi
