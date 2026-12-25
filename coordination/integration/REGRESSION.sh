#!/bin/bash
# Run in a disposable host tree with fixture dependencies installed.
set -euo pipefail
cd "${1:?Provide an isolated MiniMoi checkout}"
export PYTHONDONTWRITEBYTECODE=1 DISABLE_TELEGRAM_POLL=1
unset MINIMOI_NATIVE_REVIEW
python -m pytest -p no:cacheprovider -q --tb=short \
  tests/test_portal_cos_contract.py tests/cos/test_history.py \
  tests/cos/test_history_wiring.py tests/guild/shop_floor/test_conversations_slice2.py \
  tests/guild/shop_floor/test_csrf_required_on_writes.py
