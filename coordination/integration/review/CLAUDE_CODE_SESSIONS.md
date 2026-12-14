**Blocking: `_session_update` exception path not shown**
`logout` raises `sqlite3.OperationalError` on double-lock failure, but `_session_update`'s body is not in the diff. The spec requires HTTP 503 and browser cookie clear on this path. If `_session_update` only catches `False`-y returns and lets the exception bubble, the portal returns 500, not 503, and the browser cookie may survive. This needs explicit confirmation in the caller.

**Blocking: `on_logout` no-host branch logic inversion**
Old: `return not host` → always True when feature is off. New: `return SESSION_KEY not in session`. If a user has a stale `native_review_session` key in a feature-off deployment (e.g., mid-rollback), this returns False and blocks the portal logout path. That violates "A normal portal login still works during a review outage."

**Test weakness: single-lock 503 path not fully covered**
`test_logout_under_write_lock` with `outage != "both"` checks for 302 and later confirms the guard row is gone after the lock releases, but never confirms the session is dead *during* the lock window before the cleanup logout. A locked main file with guard deleted should deny access immediately; that assertion is missing.

**Rollback concern: guard timeout is 0.25s**
`start_session` uses the same 0.25s timeout for the guard. Under any brief filesystem contention during login, the guard write fails and the user gets a login error, not a review-only degradation. The spec permits login to continue through a review outage; this timeout makes login itself fragile.

None of these are cosmetic. The first two are behavioural mismatches against explicit spec clauses.
