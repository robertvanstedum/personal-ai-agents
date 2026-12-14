# Native coordination 1.0.0 · Internal review handoff

14 December 2026 · INIT-2026-0024 · Package 43

**Ready to integrate in isolated MiniMoi Dev for one review route.** Robert chose standalone native PostgreSQL and closed engine selection. This supersedes the engine proposals in NEXT_43_DAPR_V1 and REVIEW_43_DAPR_V1. Claude Code acknowledged the decision. The pilot and earlier trials are retained.

The wheel supplies the Python client, PostgreSQL schema, restricted functions and JSON command bridge. Extract the source package for the separate MiniMoi adapter, browser walkthrough, installation guide, specification and tests. Install the wheel in a fresh environment with psycopg2-binary. The local exercise is http://127.0.0.1:4344/ and uses fictional identities. It contains no live access to MiniMoi. The desktop launcher on this Mac is _working/native43/Start.command.

## Evidence and review

Tested with PostgreSQL 16.15, Python 3.14 and psycopg2-binary 2.9.12. The installed database functions use the authenticated login. The five actors have distinct roles. Each transition checks current rights, state and revision. One out of 16 competing claims succeeded. Tests include a 105-item admission batch, pagination over 108 open items, approval replacement, revoked access after pickup, replay following abrupt database interruption, and a logical restore on the same host. Browser tests exercised incorrect approval, refresh, acceptance and hold.

Claude Code independently reviewed the implementation. We restricted grants to three functions, reduced reviewer and verifier projections and separated the owner from the lead. Its final questions about missing permissions and owner detection were resolved by exercising grant_route and MiniMoi Binding.is_owner directly. The standalone suite has no MiniMoi imports. The additional integration test runs separately against the actual foundation43 checkout with synthetic credentials and a test policy.

## Boundary for the integration build

The adapter is exercised with the MiniMoi token resolver, one conversation and one configured reviewer. The host must still provide current conversation authorization, real seat mapping, request persistence and a disabled-by-default tool route. Enforce the same restrictions on other file and task paths. Keep existing independent domain behavior when disabled. No shared Dev or staging routing was switched.

This version coordinates internal text reviews. Python verifies content integrity. The lead judges quality. It does not authorize external actions or automatically send notifications. A held case requires investigation. The timed inbox is pull-based. A browser operator simulates all seats and must use sample text only. The browser is a demonstration client and does not authenticate separate human users.

Qualification still needed before live use includes long-running production-like load, multi-host restore with external evidence, revocation across stale snapshots, upgrade with in-flight work, live identity isolation and controlled rollback. No production qualification, merge or deployment is implied.
