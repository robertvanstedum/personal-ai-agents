```
Initiative:   INIT-2026-0038 MiniMoi product · Pillar 2
Serves:       P2_PLAN_v1.0.md item 7 · PLAN.md v1.0
Purpose:      Show which partner conversations have matching local search records and which can be compared with a separate copy.
Departs:      Nothing
Supersedes:   None
Status:       draft v1.8 · Codex · 29 December 2026
```

# Can we find and recover the conversation?

When a partner cannot find a conversation, the owner needs to know where to look next. A conversation can be present on the shelf while the search index still describes yesterday’s version. A sync acknowledgement can survive a later replacement of the destination. This check separates the evidence available on this computer from the evidence that still requires a live demonstration.

## How to run the check

Run the command locally on an idle shelf with its single-file SQLite search index. The first argument is the shelf directory containing the catalogue and session folders. Supply the actual index file. To compare an already unpacked backup, add `--restored` followed by the separate shelf directory.

```sh
python3 -m scripts.partner_learning "$SHELF" recovery-check "$INDEX"
python3 -m scripts.partner_learning "$SHELF" recovery-check "$INDEX" --restored "$COPY"
```

The portable partner-learning-v1.8.pyz accepts the same arguments in place of the module. Both versions print dated JSON counts. The command creates no practice run, transcript, report file or sync request. No network service, model or partner is called. Keep results internal. A successful command can report gaps.

## What each number means

MC and CoS are counted separately by conversation provider. These counts describe whose history was captured. They say nothing about who has permission to read it. Each catalogued partner session receives one search result, using the first applicable row below.

| Result | Meaning and next step |
|---|---|
| missing_file | The expected current file is missing. Check the shelf and preservation records first. |
| absent | The index has no row for that identifier. Check index timing and intended coverage. |
| identity_mismatch | Provider, path, record kind or control marker disagrees. Investigate the mapping. |
| not_indexed | The row exists without indexed status. Check the reason before considering a retry. |
| different_bytes | The retained file’s full SHA-256 differs from the indexed file digest. Compare the editions before deciding which to use. |
| passage_gap | The recorded passage count is zero or inconsistent, or a passage lacks a matching path, edition hash, ordinary status or keyword row. Check index integrity. |
| aligned | The bytes match the recorded digest and the passage checks passed. A relevant answer still requires a separate search. |

The separate index_only count covers ordinary partner session rows without corresponding catalogue IDs for that provider. The check relies on the catalogue and index metadata. It does not parse conversation meaning, verify the original export, test keyword ranking or validate vectors. An empty catalogue cannot establish completeness.

## What recovery means

For each available current file the copy result is unchecked without a comparison directory. With one supplied, the command checks the same relative path and reports missing, different_bytes or same_bytes. A different copy may simply be older. Keep both versions. Matching bytes establish equality at those paths only. Backup provenance, prior editions, attachments, a working restored service and current role permissions still require separate evidence.

Use trusted local directories. The check rejects a dirty catalogue marker, duplicate partner identities or directories, unsafe folder names, linked current files, an index with active journal side files and a copy that points to the same file. It checks observed file metadata again and looks for missing files that appeared during the run. Rerun on stable inputs after an error. This is a consistency check across files without a system-wide lock.

## How to demonstrate it

Run against the local shelf and preserve the time and counts privately. Confirm the older or missing entries with an independent edition comparison. When an independently restored shelf is available, run again with that directory and compare any differences against the backup date. Never replace a live file as part of this exercise.

For the approved private conversation, check the serving revision and ask each authorised role separately to retrieve a relevant passage through its own normal access. Verify the citation against the original privately. Record access refused, unavailable search and a search with no result separately. A result supplied by the owner cannot demonstrate independent retrieval. No result changes permission to teach, grade, file or act.
