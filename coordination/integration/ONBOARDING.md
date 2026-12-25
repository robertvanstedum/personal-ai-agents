# Opt-in MiniMoi native review fixture

The patch is for the real MiniMoi application at foundation43. The switch defaults off. For independently approved Dev qualification, install the matching native wheel into the portal Python environment, retain existing PostgreSQL access for the application itself, and provision a separate native review database. CoS only needs the application patch and its existing dependencies. Install and provision the route from the operator identity. Create five distinct least-privilege logins for the route and make the credentials accessible only to the portal service. The owner password is used by the owner alone. Four separate synthetic portal password accounts hold CoS lead, MC coordinator, reviewer and verifier seats.

Pick one synthetic non-private canonical Confer conversation and one persisted, unarchived Guild conversation owned by the installation owner. Keep the two thread IDs and the installation owner fixed for this short-lived route. The paired MC conversation is the entry anchor for the coordinator. All five seats are limited to this single recorded route and its cases. Do not use an interview, shared session or personal conversation for qualification.

## Environment and route file

- Portal and CoS need `MINIMOI_ENV=dev`, `MINIMOI_NATIVE_REVIEW=1`, `MINIMOI_NATIVE_REVIEW_OWNER_ID`, `MINIMOI_NATIVE_REVIEW_COS_THREAD`, and `MINIMOI_NATIVE_REVIEW_KEY_FILE`. The CoS owner ID is the portal's canonical owner subject ID, meaning the authenticated `auth_id` when present, otherwise the username. Use the same dedicated assertion key file contents on both services, separate from the key used for normal Confer. The signing key file has one line `kid:secret` and a random secret of at least 32 characters.
- The portal needs `MINIMOI_NATIVE_REVIEW_CONFIG`, `MINIMOI_NATIVE_REVIEW_HOST_DB`, all five role DSN variables, a staging-allowed `BASE_URL`, the existing `COS_BACKEND` configured to the pinned CoS origin, a strong `PORTAL_SECRET_KEY`, and the normal Dev Guild mount. Use absolute file paths in service-owned directories with mode 0700. All portal workers that serve this fixture use the same host database file and session key. This fixture uses one host and local persistent storage.
- CoS needs `MINIMOI_NATIVE_REVIEW_COS_NONCE_FILE` in its persistent service-owned state directory and its existing `COS_CONVERSATIONS_DIR` with `COS_STORE_ENVIRONMENT=dev`. Keep the nonce store on the same persistent volume across restarts.
- The local host route file follows the shape below. The example UUID, conversation ID, usernames and labels are placeholders. `mc_owner` is the portal username corresponding to the paired Guild conversation, including when the CoS owner uses a different canonical `auth_id`. The five PostgreSQL logins are read from `user` in each role DSN. `delay` and `ttl` are seconds and must fit within native grant expiry.

```json
{
  "route": "a04659ed-f6ad-48e7-982a-dbab17f9b01a",
  "mc_owner": "fixture-owner",
  "mc_thread": "c-0123456789ab",
  "ttl": 900,
  "delay": 0,
  "session_seconds": 1800,
  "seats": {
    "lead": {"username": "fixture-cos", "tier": "family", "dsn_env": "NATIVE_REVIEW_COS_DSN", "label": "Chief of Staff"},
    "coordinator": {"username": "fixture-mc", "tier": "family", "dsn_env": "NATIVE_REVIEW_MC_DSN", "label": "Master Craftsman"},
    "approver": {"username": "fixture-owner", "tier": "owner", "dsn_env": "NATIVE_REVIEW_OWNER_DSN", "label": "Owner"},
    "reviewer": {"username": "fixture-reviewer", "tier": "family", "dsn_env": "NATIVE_REVIEW_REVIEWER_DSN", "label": "Synthetic reviewer"},
    "verifier": {"username": "fixture-verifier", "tier": "family", "dsn_env": "NATIVE_REVIEW_VERIFIER_DSN", "label": "Independent verifier"}
  }
}
```

## Open and verify the fixture

Sign in fresh through MiniMoi's standard password login for each seat. Use separate browser profiles or contexts. The lead and approver open `/app/cos/native-reviews/<CoS conversation ID>`. The signed-in owner can reach it from **More for this chat → Text reviews** in Confer. The enrolled MC coordinator opens `/guild-next/native-reviews/<MC conversation ID>`. The two separate review participants open `/app/native-reviews` from their authenticated portal sessions. Their role views never grant access to the owner's full chat history.

Keep the visible case UUID for support in the portal. The evidence history also includes the native work UUID plus revision as an audit reference. The host derives the internal work UUID from the configured route, case and original thread. The quote in Confer shows the exact returned text under its separately verified attribution.

A test route admits up to 24 cases, including withdrawn and revoked cases, and each account retains up to four review sessions. Use a new route and new fixture state for a fresh qualification. Deactivate old grants explicitly. If acknowledgement fails after acceptance, use **Retry return to Confer** in the lead view. This repairs the one canonical note. If an action remains pending, retry the same action and inputs. The browser stores only a fingerprint and its command ID as recovery metadata.

## Verify and roll back

From the patched application root, run the following with a disposable empty native PostgreSQL database. The test creates synthetic test accounts, threads and route-specific logins and starts two loopback HTTP listeners. Supply a DSN that can install the schema and create the five test roles. Never point it at an operational cluster. Set `NATIVE_REVIEW_CHROMIUM` only if using an explicit Chromium executable. Install Playwright and its Chromium build for the browser exercise.

```sh
NATIVE_REVIEW_TEST_DSN='<disposable PostgreSQL DSN>' \
NATIVE_REVIEW_BROWSER=1 \
PYTHONPATH='<native candidate source root or omit if installed>' \
python -m pytest -q tests/native_review/test_host.py
```

To disable, clear the feature switch on both services and restart only through the approved Dev procedure. Existing signed-in users retain normal chat. Revoke the native grant for a retired route. Preserve the host database, canonical history notes and native receipts for audit. Disabling the host leaves the standalone native exercise and rollback available. Credential files and runtime databases stay out of patch and test evidence.

Host revision 2 also provisions a private sibling session store with suffix `.guard`. Follow the [session recovery procedure](SESSION_CONTINUITY.md) before any restored host or downgrade is allowed to receive traffic.
