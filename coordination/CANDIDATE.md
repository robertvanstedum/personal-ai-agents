# Native coordination 1.1.0rc1 · qualification plan

Robert authorized six packages for a private Dev candidate on 14 December. The 1.0.0 wheel, PostgreSQL demo and paused shared routes stay untouched. No merge, live route, outbound notification or production switch is part of this build.

## Release and database

The client and inbox remain compatible with 1.0.0. Limit confirmed or proposed replacements to eight total offers per case, including the first, to bound loops. Reject the ninth atomically without losing the prior approval or changing custody. A same-command retry always returns its original receipt within current rights. Add the command UUID to privileged history for correlation, never to reviewer or verifier views. Refuse privileged database memberships during provisioning.

Only the installer may replace functions. Compare source against the exact previous release and the actual installed definitions, lock out mutations for the change and commit all replacements together. No table migration. Test the forward and reverse directions with live pending approvals and claimed work. Keep the route disabled during rollback. Returning to 1.0 removes the new limit and correlation field. Do not use 1.0 for new admissions after rollback without a separate review.

## Configuration and trace

Onboard an authenticated human approver, lead, coordinator, deferred reviewer and bounded verifier by mapping host identities and login aliases to fixed actions in operator configuration. Fail on duplicate identities, foreign grants, missing rights or unsupported action types. Require a trusted conversation policy on every call. The application decides how an identity is reached. A label or transport never confers rights.

Trace the authorized work reference in one read. Derive assignment, actual performer, recorded reason and status from event order. No guesses about internal reasoning. An absent reason is unknown. Keep the original revision available as a citation. Do not expose approval codes, connection strings, database login names or other participants' results through the summary. Prove the same explanation is returned to both authorized partners. Deny history to reviewer and verifier.

## Bounded worker

The reference verifier processes one explicitly assigned result. The host supplies the original conversation, existing request ID, current reviewer-independent verifier credential and an allowlist of eligible work. No discovery beyond the requested case, automatic retries, remote tools, file access or use of model text as instructions. The worker recomputes SHA-256 on the exact UTF-8 bytes, refuses changed or oversized results, and issues one stable verify command under the same host policy. A missing or already-verified result returns unavailable and triggers no mutation. A lost reply requires a new authorized read by the accountable lead. This proves content integrity only. The lead assesses substance.

## Combined load and fault test

Use the installed wheel in an empty socket-only cluster. Run five minutes of repeated work in small batches with at most six concurrent clients. Drop the pickup response and replay the original command. Inject a second racing admission, a revoked route, changed approval, a held late result and a second unprivileged observer. Require exact receipt counts, no extra returns and no unexpected visible data. Stop on a failed invariant, less than 2 GiB of available disk, the case cap or the time budget. Report actual duration, successful outcomes, blocked cases and batch time. Treat the result as a bounded engineering test. Schedule longer representative qualification separately before any live activation.
