# Staging acceptance · 14 December 2026 · Chicago

[English spec](SPEC.md) · [Continuity](../night/SPEC.md) · [CoS files](../executive/COS.md) · [MC investigation](../technical/TECHNICAL.md)

The deployed private revision is `6325da29d88ddf46b8995999e2f857735afa6e3b` on codex/staging-native43-20261214. The preceding file and continuity overlay was `5421d50a6320de4f7fc7d6d944037e6b4cda8642`. Both applied to the existing staging portal and CoS scheduler. The portal's final image is `sha256:3961b23176931c159ff42dde2e304e3fe61f45e1950ab8eea0127b7189260c32`. The subsequent documentation commit changes no runtime files. Production was untouched.

## Live owner tests

The normal staging sign-in for synthetic owner tests issued separate UAT chats. We used the portal's HTTP routes and saved responses. These were live chat and download checks. They do not certify visual layout in a browser.

| Lead and helper | Staging assignment | Observed answer |
|---|---|---|
| CoS and Executive Assistant | TK-h-103b1d0850083902063d13e21cc662af | First round, reviewed. No match among 135 Build Log items. Explicitly excluded conversations and CoS history. |
| MC and Apprentice | TK-mc-75daeb8662eddeb46e60cf11a31823e0 | First round, reviewed. No matching file or sources reported. Limited answer to the files searched. |

The same single synthetic word was used for both tasks. Different evidence coverage is expected. The repeated call and tampered result checks used synthetic readers inside both installed images. No real result was tampered with. Both image checks withheld altered content. No change to the approved helper charters.

## Owner-mediated file transfer

Run [the owner trial](../night/owner_trial.py) on the staging host only from /opt/minimoi-staging with the explicit --synthetic-owner argument. Each invocation creates test chats and calls both live models. Run sequentially. No production credentials or customer files are required.

The final case `case-a3108a1d-9` started with a synthetic memo that contradicted the portal receipt. CoS file `853ff084226c43e5b527f1108c1b7993` and MC document `d-84bec7d3cdeac7c3` matched at 211 bytes, SHA-256 `c4df2a1e575bcbf84bedd4aa1c06aa71bc04d27480fef6ad2a7362a2050ffc90`. MC identified the case and competing revisions. The test returned the assessment to CoS, requested a recommendation and downloaded the saved answer. It matched the recorded response. Recommendation SHA-256 `36e516dcca01ab7ce37e28604fc3a0f62242a6686605c5d5fa1bde2a52489ad7`.

A separate overlapping request received HTTP 409 at MC after file transfer. The harness stopped that case. No automatic retry or completion is claimed for it. The successful sequential case used a new assignment. A queued concurrent end-to-end handoff remains unproven. The operator mediated the cross-domain copy using the owner's existing access. Preparing a handoff in CoS alone does not deliver it.

## Regression and limits

The final local run covered 1,974 passing tests, 228 passing subtests and 43 skips with a disposable socket-only PostgreSQL database. There were no failures. An earlier run without the disposable database and loopback access produced fixture and network errors. Separate staging checks covered 11 bounded worker scenarios, owner access, family denial, verified deployment receipts and nine MC manifest entries. An initial live trial on the first overlay verified stale revision refusal, lost-response replay, file listing and download. Two isolated worker runs identified conflicting evidence from the initial test case. Each reused two calls after checkpoint reopen.

Vault access boundary tests use synthetic authorized and excluded records. No private chat corpus was scanned. On-demand retrieval cannot guarantee completeness. Automatic background reconciliation across specialist sessions, deployment to production and a general automatic file-transfer grant are outside this result.
