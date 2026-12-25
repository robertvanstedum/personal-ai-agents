# Staging verification · 15 December 2026

Build 6e0e49a2fb75de203053b22d98f99b5f4e2eb70e on the private codex/staging-native43-20261214 branch. Staging receipt verified at 06:12:56 UTC. No production change or schema migration.

## Owner experience

Type a correction while a reply is forming. Choose Send now to prioritize it. Ordinary Send queues the next message in order. A stop applies to a matching typed reply. Already started operations can finish and generate cost. The portal needs a connected or reopened client to dispatch waiting work. If the outcome is unknown, check the original before continuing.

* CoS history in cosc-3d3450456df2c86c54044635 showed exactly one owner stop and one answered correction containing the requested marker. The test used background sends and polling. SSM 4d907ab4-0165-436f-ac5f-ad2665f10760.
* MC 1703 and 1704 exercised priority without a confirmed stop. The first trial read the queue before the running claim cleared. A fresh ledger read confirmed the original answer and one waiting correction. Dispatch of that exact entry yielded reply 22349 with the marker. No second submission. The updated trial waits for a stream acknowledgement and ledger settlement.
* MC 1705 stopped with acknowledgement, preserved an interruption note and 1706 answered with the marker in reply 22353. Duplicate dispatch was refused. SSM 7a77ea22-1612-4d8a-b4b4-037ec6b00130.
* MC 1707 and 1708 overlapped. Repeated admission kept the original identity. Replies 22356 and 22357 arrived in order and a duplicate dispatch was refused. SSM effe8ebb-33e1-4782-a3e0-66d0232b572d.
* The existing night/owner_trial.py passed the explicit file transfer to MC, return to CoS, saved recommendation and download check. SSM 29f5678a-a294-4711-96e3-3651a2696b44.
* Both real lead runtimes read the prior synthetic returns with their own grants. The MC and CoS results each had current acceptance, a presentation receipt and no second model review. Both flagged missing references. CoS also showed an unsearched area. SSM 53cdc99d-9e3f-4ffa-ac23-5a8a152aff4f. The existing automatic routes were enabled. This check reused completed tasks. Changed editions and evidence failures were exercised in fixtures.

## Verification and recovery

The combined suite passed 2,071 tests and 228 subtests with 64 skips and four fork warnings. Separately the MC implementer passed 21 queue tests on disposable PostgreSQL. Both CoS JavaScript harnesses passed. Local Chrome passed 14 tests after updating two stale warning assertions and adding a phone-width priority submission. Live staging trials used owner HTTP routes with synthetic data. Live voice, provider billing and a physical phone were outside those trials.

Run each trial separately on quiet Dev from /opt/minimoi-staging with python3 and --synthetic-owner. The scripts create synthetic conversations and incur model usage. Reconcile identities after failures. Never automatically replay a paid turn.

The first deployment restored the prior images when a temporary memory feed ended during the peer comparison. The unchanged reapplication passed after that job exited, including idle, health, permissions, mounts, peers and receipts. SSM 0dc34c4f-e52d-4b62-9d60-5ce3f0a28b70. Portal image c7fbbed9ec77 and CoS scheduler 1b85a25c6b6b. The operator directory is native43-continuation-20261215 under staging operators. The guarded rollback is python3 staging/release.py rollback there while this candidate is current.

## Reproduction

From the build commit export only the application files named in files.sha256, excluding generated core/mc_tools/flow43. Apply staging.patch with git apply --unidiff-zero in that isolated export only. This preserves the pre-existing staging exclusions of native review UI hooks in four files. Do not apply it to the branch. Copy the two Dockerfiles, release.py, check.py and probe.py from this directory to the export root. Write the full build hash with a newline to source. Run python3 -B -m core.mc_tools.technical_partner from the build tree with the export path and full hash. Verify files.sha256 before packaging. All 30 files were reproduced and matched.
