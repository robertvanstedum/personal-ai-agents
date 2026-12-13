# Release path

Status: starter · 12 December 2026 · Codex · [Area index](README.md)

## Intent

Let builders integrate and verify changes on Dev without an owner approval step. A production release is tied to an exact verified candidate and is approved by Robert or by Master Craftsman when Robert delegates the deployment. Give operators and agents a durable record of what ran.

```mermaid
flowchart LR
  PR[Change PR] --> Dev[Verified Dev candidate]
  Dev --> Gate{Production approval}
  Gate --> Apply[Production deploy]
  Apply --> Receipt[Observed release receipt]
```

The diagram shows the target flow. The current main workflow triggers on main pushes and checks the build and tests before deployment. Separate tagged release workflows exist. Production approval in GitHub and staging candidate automation are follow-on changes.

| Module or procedure | Impact | Verification |
| --- | --- | --- |
| `.github/workflows/branch-guards.yml` and `scripts/ci/select_tests.py` | Reuse the existing branch guard checks and extend candidate coverage | A staging PR and its integrated candidate have the relevant results |
| `scripts/ci/classify_release.py` | Recognize area spec and index edits without changing code deployment coverage | Docs-only edits skip service deployment; mixed PRs still select the code's services |
| Production and tagged deploy workflows | Place production writes behind the protected environment | Unapproved run cannot deploy; approved run applies the exact candidate |
| Platform delivery records | Add the corresponding spec links at the observed revision | Read back the revision, outcome, and spec links |

## Acceptance

A reviewer can trace a staged candidate from its PR and tests to the recorded approval, observed deployment, and matching specs. If the revision or outcome is unknown, the record says so.
