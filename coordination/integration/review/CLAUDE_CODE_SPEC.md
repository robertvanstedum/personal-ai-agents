---

## Integration Spec Review — INTEGRATION.md against foundation43 + coordination/

### Verdict: **Buildable with corrections.** The spec is thorough and the native engine is sound. Five specific blockers need resolution before build.

---

### 1. Scoped Authentication — Sound, one gap

The adapter (`coordination/adapters/minimoi.py:28-50`) correctly refuses browser-supplied authority fields; the `Bindings` class (`services/partnership_tasks/auth.py:53`) enforces token-only identity with SHA-256 hashed tokens. `ReviewRoute.execute` re-checks environment, principal, seat and origin on every call (line 36–40). The schema's `SECURITY DEFINER` functions use `session_user` as the sole actor — no caller-supplied identity reaches SQL.

**Gap:** The spec says "re-evaluate the active portal account and seat on every operation, including reads, refresh, history." The current `read_v1` SQL function does check route expiry and revocation (schema line 160–164), but `ReviewRoute.execute` skips `self.permitted()` for `action == "read"` only checking `b.read_scopes`. The host `permitted` callback (which proves conversation eligibility) must also run on reads. The contract test does exercise revocation on read (line 59–60), but via the Bindings layer, not the conversation restriction.

### 2. Usable Approval — Correct

K-code generation (schema line 118) uses `gen_random_uuid()`, is owner-visible only through `read_v1` when `session_user=r.approver` (line 153), and approval requires exact `'Yes ' || w.approval` match (line 120). The contract test confirms this (test line 50–51). The spec's "exact confirmation for that exact offer" is faithfully implemented.

### 3. Automatic Bounded Verifier — Correct

Verifier is a separate PostgreSQL login, never overlapping with lead/coordinator/reviewer (schema CHECK constraint line 12–13). Verifier can read only `answer` and `digest` and only during `returned` phase (schema line 146, 162–163). SHA-256 is computed server-side on return (line 126) and independently compared on verify (line 128). Contract test confirms the full chain (test lines 53–55).

### 4. Duplicate Return — Safe

Command replay uses `(actor, command_id)` unique constraint (schema line 33). A replayed command with matching intent fingerprint returns the prior receipt without side effects (schema lines 72–79). Changed content on the same command ID raises `'command reused'` (line 77). This satisfies the spec's "uncertain attempts require recovery/retry using the same identifier and intent."

### 5. Disabled Rollback — Blocker

The spec says "disable the switch on both hosts to stop new connected actions, block route touch/retry with the native revocation control." `revoke_route` exists in Python (coordination `__init__.py:51-55`), and the schema refuses transitions on revoked routes (line 94). **However**, the lead (`r.lead`) is exempt from the revocation/expiry check on replay (schema line 74). This means a lead can replay previously-recorded commands indefinitely on a revoked route. The spec says "re-enable only after checking the same persisted route/case bindings" — this implies full stop. The lead exemption must be scoped: allow only `stop` and `read` after revocation, not arbitrary replay.

### 6. Who/Why — The `investigation.explain` reference

The spec references `native_coordination.investigation.explain`. This file exists (`coordination/src/native_coordination/investigation.py`). The `read_v1` function already returns full event history with actor, action, reason and timestamp for lead/coordinator/approver (schema lines 154–157). The display-name map mentioned in the spec has no implementation yet in the adapter or portal — it must be built as part of host wiring.

---

### Required Corrections Before Build

1. **`ReviewRoute.execute`**: call `self.permitted(b, conversation, work, "read")` on read actions, not just scope check.
2. **Schema line 74**: restrict the lead replay exemption to `action IN ('stop','read')` on revoked routes.
3. **Portal entry**: `minimoi_portal/app.py` has only `cos_proxy` today (line 845) — no Confer review route exists. The spec's route wiring is net-new code, not a modification.
4. **`partnership_tasks.auth.Bindings`** is imported by the contract test but lives in the existing task service, not the native coordination package. The integration must bridge these without coupling the native schema to the existing task engine's binding format.
5. **Display-name map** for `investigation.explain` needs a concrete location and format.

### Minimum Acceptance Tests (with file evidence)

| Test | Proves | Reference |
|---|---|---|
| Full 8-transition happy path with 5 distinct PG logins | End-to-end authority separation | `coordination/tests/minimoi_contract.py` (exists, passes) |
| Revoked route blocks all transitions including lead replay | Disabled rollback | Schema line 74+94 — **needs new test** |
| Read with invalid conversation denied | Conversation restriction on reads | Adapter line 40 — **needs new test covering read path** |
| Expired session / revoked binding returns same response as nonexistent | No information leak | Adapter line 41 — partially covered |
| K-code not visible to non-approver | Approval isolation | Schema line 153 — **needs explicit negative test** |
| CoS note write idempotent after interrupted return | Return-to-thread durability | Spec §3 — **net-new, no code exists yet** |
| Switch off: no native connection, prior routes unaffected | Safe disable | Spec §Enablement — **net-new** |

The native engine and adapter are production-quality. The host wiring (portal routes, CoS history write-back, MC view, enable/disable switch) is entirely unbuilt and constitutes the majority of the remaining work.
