I have all the material. Here is the static review.

---

## Static Review — Native Text-Review Integration (Dev Fixture Cohort)

### Actual defects

**1. `oversight.py` cursor commit outside the for-loop body (line 221–224)**
The cursor update `db.execute(…cursor=str(after)…)` and `db.commit()` at line 221–224 sit inside the `for item in rows:` loop but are indented at the same level as `after = item["id"]`. This means the cursor is committed on **every** inbox item, not once per page. Under normal SQLite WAL this is harmless but wastes fsync calls. More importantly, if the budget timer fires mid-page (the `complete_page = False` break at line 174), `after` has already been persisted, so the next sweep silently skips unprocessed items in that page. **Fix:** move the cursor persist + commit after the item loop exits, keyed to `complete_page`.

**2. `native_review.py` `on_logout` swallows failure silently on `None` host (line 379–381)**
When `host` is `None` (config failed at startup), `on_logout` returns `True` (`not host` short-circuits to `True`), so logout proceeds and the portal clears the session. That is correct. However, `_session_update` catching `OSError | sqlite3.Error` returns `False`, which makes `on_logout` return `False` and **blocks the portal logout with a 503** (line 427). A transient SQLite lock during logout leaves the user stuck. **Fix:** log the error but return `True`; the session row will expire naturally.

**3. `oversight.py` `Client("")` with empty DSN (line 252)**
`main()` passes an empty string to `Client`, relying on `libpq` defaulting to the current user's peer/env credentials. This works on a provisioned host but will raise an opaque `OperationalError` without a socket. The error is caught by the outer handler, but the JSON message says only `OperationalError` with no DSN hint. **Fix:** accept `--dsn` or `COORDINATION_DSN` and fail with a clear message.

### Narrow items (not defects, worth noting)

- `native_review_store.py` `start_session` does not enforce a per-account session limit; a login storm creates unbounded rows until the expiry purge runs. The `CASE_LIMIT = 24` on cases already exists; a similar cap on sessions would be consistent.
- `schema.sql` `inbox_v1` orders by `w.id` (UUID), which is not temporal. With `uuid5` deterministic IDs this is stable but the pagination cursor is fragile if IDs are ever mixed.

### Rollout gates

1. Standalone PostgreSQL exercise (schema install, full eight-transition round, crash recovery) passes with the reviewed `schema.sql`.
2. Host patch (`native_review.py`, `native_review_store.py`, `app.py` hooks, `native-review.js`) installs with switch off; existing routes unaffected.
3. Enable on the dedicated Dev mount only after provisioning five distinct PostgreSQL logins, synthetic portal accounts, bound CoS/MC conversations, and verified CSRF configuration.
4. Full browser acceptance across all five seats before any shared switch or commit.
