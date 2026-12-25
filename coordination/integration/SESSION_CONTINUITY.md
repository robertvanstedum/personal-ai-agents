# MiniMoi Dev review sessions · amendment 2

A portal sign-out must revoke review access even if one SQLite file is temporarily locked. A normal portal login still works during a review outage. A review login needs two positive grants, the existing session row and an independent guard row in a sibling file with suffix .guard. Both use the signed nonce hash, exact route and cohort, principal, credential generation and expiry. Both cap each account at four rows. No grant is reconstructed from a browser cookie or a surviving row.

Create the guard first and return a new browser nonce only after both commits. An interrupted login can leave an unusable row until cleanup. Read both grants for review requests. Missing or unavailable authority denies access. Delete independently on logout. Either committed deletion revokes access. If neither deletion is confirmed, clear this browser, report HTTP 503 and require operator investigation. A single successful deletion is sufficient even if another file is locked. Logout does not cancel work already admitted.

This is single-host fault isolation for a bounded Dev trial. Both files share a filesystem. Host failure or a simultaneous outage can still leave a copied session live until expiry. Keep the route disabled during recovery. Invalidate all sessions before restoring service, including before a downgrade to the prior single-store version. Never restore the guard from backup. An empty guard requires new sign-ins. Keep review state, delivery receipts and history intact. A disabled or unconfigured host cannot confirm revocation of a previously issued review nonce.

Acceptance covers each individual write lock, both locks, a reopened store, interrupted sign-in, account isolation, expiry and four-session eviction. Run the normal five-seat browser test, feature-off regressions and patch reversal. The native engine contract stays unchanged.

## Operator recovery

On unconfirmed revocation, suspend admissions, stop every portal worker and check the configured absolute host database path. Use the amended MiniMoi checkout and its Python environment. Back up the case database under restricted access. Exclude the guard from backups. After any restore and before rollback to the old portal, run this offline procedure against the restored host database.

```python
import os
from pathlib import Path
from minimoi_portal.native_review_store import Store

path = Path(os.environ["MINIMOI_NATIVE_REVIEW_HOST_DB"])
if not path.is_absolute() or not path.is_file() or path.is_symlink():
    raise RuntimeError("Check the provisioned host database")
Store(path).invalidate_sessions_offline()
```

Any exception keeps the route closed. Resolve storage failure and retry the entire procedure. Verify the resulting case and delivery records, then restart only in the intended environment and require a new password login. This procedure clears every review session in the installation. It does not revoke unrelated portal sessions or rotate portal signing keys.

## Claude Code review disposition

[Static review of the first change](review/CLAUDE_CODE_SESSIONS.md) raised four concerns. The initial diff omitted unchanged caller code. The final suite exercises those callers through the actual portal.

- The existing session update helper catches SQLite and OS errors. Two failed deletions lead to HTTP 503 after clearing the browser. The response explicitly warns that server revocation is unconfirmed.
- With the switch off, an ordinary logout redirects normally. A stale review key requires an explicit warning. Both responses clear the signed browser session, including the 503. This distinction is intentional.
- The original test waited until the lock was released. Added a request with the previously valid session during each individual lock, then checked again after release.
- A failed review grant during password login is caught in the same helper. Test the portal identity and absence of a review grant under both write locks. Releasing the lock must not silently enroll that portal session.

The final offline purge and expanded tests postdate Claude Code's static review. The review is not a release approval.
