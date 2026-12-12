# Master Craftsman tools

Status: starter · 12 December 2026 · Codex · [Area index](../../specs/README.md)

## Intent

Give Master Craftsman evidence about source, work, and releases. Each reading reports where the evidence came from. Actions use the authority already in force for the installation and task.

```mermaid
flowchart LR
  MC[Master Craftsman] --> Tools[Bound tool surface]
  Tools --> Source[Repository or platform record]
  Source --> Report[Evidence with source revision]
```

| Module or procedure | Impact | Verification |
| --- | --- | --- |
| `readings.py` and release-reading tools | Reuse the platform delivery record | Report the recorded environment and source revision, or state what is missing |
| `tasks_adapter.py` repository read | Reuse the bound repository read path | An allowed read returns its revision; unavailable access is reported |
| `minimoi_portal/guild_ui/mc_tools_wiring.py` | Update Guild wiring when the contract changes | Verify current callers and shared review surfaces |

Check the copy status before interpreting a spec from the source mirror. Use the observed delivery record for what shipped. See the [release path spec](../../specs/release-path.md).
