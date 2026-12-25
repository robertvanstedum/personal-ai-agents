# RETURN · W07, T08, T09, T19 evidence adapter

Second delivery. Same isolated directory `/tmp/grok-build-ops-b18-2026-12-21`. Artificial rows only. No host read, replay, cap, or inferred usage.

## Commands

```
cd /tmp/grok-build-ops-b18-2026-12-21
python3 attempt_adapter.py fixtures/adapter/attempts.json
python3 recon.py fixtures/adapter/recon-bundle.json
python3 -B -m unittest test_adapter.py
```

Samples: `samples/adapter/adapted.json` and `samples/adapter/recon.json`. Proposed diff: `proposed/w07.diff`.

## Adapter

Requested and served models are separate fields. `served_model` null stays unknown. The alias `minimoi-cos-agent-xai-fast` does not become the served model. Voice is a channel, not a text alias. Billing buckets are plan, API, unknown, reservation and settled. Failed and late attempts remain listed. Caps are not enforced.

## Reconciliation

Unresolved attempts stay unresolved and are not replayed. Duplicate settlement `s1` on two delivery ids counts once at 3200 micros. Conflicting receipts on the same instance and event with different asks raise `conflicting event id`. A restart without a heartbeat leaves last heartbeat empty and queue age 3600 s. Unpriced settlements display `unpriced`, not `$0.0000`.

## Missing evidence for Codex to collect on the running hosts

1. `served_model` from the gateway or provider response, never from an alias.
2. `requested_model` from the catalogue or caller request (MC, CoS, voice summary, voice intent).
3. `billing` from the access path actually used, including unverified plan sign-ins.
4. `confirmed_micros` from provider usage. Null stays unknown.
5. `channel` text versus realtime voice.
6. `outcome` for failed, late and unresolved attempts.
7. `plan_sign_in` on production and staging (still unverified from the earlier host read).

These fixtures do not close live T08/T09, set ceilings, or settle unknown turns.
