# Native coordination 1.1.0rc1 · MiniMoi Dev qualification

14 December 2026 · INIT-2026-0024 · package 43

**Ready for review of one isolated text-review route.** The engine installs independently. MiniMoi receives a separately reviewable [14-file patch](native-review.patch) with both switches off by default. No change to the live application or domain authority. The previous release documents and demo describe 1.0.0.

Read the [walkthrough](START_HERE.md), [integration contract](INTEGRATION.md), [role onboarding](ONBOARDING.md), [qualification plan](../CANDIDATE.md) and [oversight contract](../HARDENING_SPEC.md). The host base is `654f5e5d4f82b2c756cfdd24a0491c50be6b8291`. Both patch directions were checked on a disposable copy, with all 14 before and after file hashes verified.

## Host revision 2

The [session amendment](SESSION_CONTINUITY.md) adds independent local revocation during a single database write lock. [12 host tests](evidence/host-revision2.txt) and [92 selected regressions](evidence/regression-revision2.txt) passed on revision 2. This includes both lock orders, unavailable review login, session eviction, disabled startup and an interrupted offline purge with a preserved delivery receipt. The first five-test summary and timed engine runs remain as prior evidence. The native wheel did not change.

## What the tests establish

| Area | Exercise and result |
| --- | --- |
| Engine | Six concurrent workers completed 330 synthetic reviews and deliberately held 30 in five minutes. The two extra request receipts covered admission and revocation probes. Separately tested 16 racing claims, 105 concurrent admissions, revocation and the ninth-offer refusal. |
| Host | 92 selected tests passed on the original application and the same 92 passed with the patch disabled. Twelve host tests passed with real HTTP and browser interaction including five separate sign-ins, denied actions, lost responses and recovery of a single note in the originating CoS conversation. |
| Identity | Each seat uses independent credentials. Withdrawing conversation permission stopped both partners from reading. Only the owner saw the approval code. A bounded Python verifier checked the exact result through host permissions. Browser seats used assisted synthetic inputs. |
| Investigation | The lead and coordinator can reconstruct custody, recorded rationale and actual return from role-filtered history. A claim alone cannot establish performance. Missing explanations remain unknown. |
| Operations | 25 sweeps in 180.2 seconds reported zero errors, seven alerts and two hold records. The alert ledger and command receipt survived a database restart. A separate deterministic test covers mid-page interruption and two uncertain sends with one command ID. |
| Release | A pending approval and a claim survived upgrade, downgrade and re-upgrade. Logical backup restored into a second database. No automatic migration or background worker enabled. |

[Recorded outputs](evidence/) contain selected passing lines from two isolated PostgreSQL runs, the host summaries and the extra boundary test. The latter was added to the runner after the timed runs and also executed separately. Python 3.14, PostgreSQL 16.15, macOS. Wheel SHA-256 `1c5a6945b3b93256a2acb042429f712fe04c10170b0eeb90902c49025cecaf62`. Host patch SHA-256 `d16a039b4628d43346af2f091c22563c706cf9f28f9ca7085e4877a7b89ad4bb`.

## Review decisions

Claude Code reviewed the [spec](review/CLAUDE_CODE_SPEC.md) and [implementation](review/CLAUDE_CODE_IMPLEMENTATION.md) statically. The walkthrough records the first responses. The second review led to explicit connection guidance, a four-session cap per account and a logout that clears the browser even when revocation fails. A 503 warns of unconfirmed revocation. If both stores fail, a copied signed session may remain usable until expiry or successful revocation. Require operational handling before shared use.

We retained the per-item cursor. The saved UUID is the last inspected item. The next ordered query resumes strictly after it. Interrupting after item one returned items two and three on restart. UUID order gives no chronological guarantee. A new lower key waits for the next wrap. The time budget bounds starting work and cannot interrupt a running database call. Claude Code has not signed off a deployment.

## Repeat in a disposable environment

From the coordination directory use a clean disposable MiniMoi checkout at the pinned revision. Activate its test dependencies, PostgreSQL tools, wheel build dependencies and Playwright Chromium. Use an absolute APP path. The commands modify only the disposable host and temporary test services.

```sh
python integration/check_files.py "$APP" before
bash integration/REGRESSION.sh "$APP"
git -C "$APP" apply --check "$PWD/integration/native-review.patch"
git -C "$APP" apply "$PWD/integration/native-review.patch"
python integration/check_files.py "$APP" after
bash integration/REGRESSION.sh "$APP"
bash integration/TEST_HOST.sh "$APP" "$PWD/dist/native_coordination-1.1.0rc1-py3-none-any.whl"
MINIMOI_CHECKOUT="$APP" REVIEW_SOAK_SECONDS=300 OVERSIGHT_SOAK_SECONDS=180 bash tests/run.sh
```

Use the packaged wheel from the private release archive or rebuild with `SOURCE_DATE_EPOCH=1700000000 python -m pip wheel --no-deps --no-build-isolation -w dist .`. Set NATIVE_REVIEW_CHROMIUM to an installed executable if browser discovery needs it. Observe with `PGSERVICE=lead python -m native_coordination.oversight --ledger /private/path/alerts.sqlite` after provisioning the service and private folder. Alerts are local records and JSON output. No external notification or automatic replacement is wired.

## Decision for the next session

Review the resulting host diff and play the five roles before authorizing a shared route. Use fresh signing material, separate database logins and a dedicated non-private pair of conversations. The Dev store is single-host and capped at 24 cases. Real agent availability, model output quality, prolonged production load, host loss and real account permissions remain unqualified. Keep new admissions off if reverting to 1.0.0 because the older version lacks the stricter replay and offer limits.
