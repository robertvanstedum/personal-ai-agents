```
Initiative:   INIT-2026-0037 MiniMoi 1.4 · a small fix ahead of INIT-2026-0036 MiniMoi 1.5
Serves:       HANDOFF_CLAUDE_CODE_KEEP_ALL_PORTUGUESE_SESSIONS_2026-12-27.md, DECISION_OWNER_1_4_KEEP_EVERYTHING_2026-12-27.md
Purpose:      Keep every Portuguese conversation session and every Portuguese and German writing text, while the pages still show only the recent ones.
Departs:      Nothing
Supersedes:   None
Status:       built, then corrected · Grok · 27 December 2026 · local commit only · no push, pull request, merge or deploy
```

# Keep every session and every writing text

**Why.** Each new save past 100 Portuguese conversations or 50 writing texts in either tutor removed the oldest. The owner: keep everything, and still show only the recent ones.

**Goal.** No saved session or writing text is removed by a later save.

**We will know it worked when** one more than the old limit is saved and the first is still in the file, unchanged; a damaged file is left as it is and the page says the entry was not saved; two saves at once are both kept; and the pages show no more than they do today.

## What was built

Portuguese `html_server.py` and German `german_domain.py` append to the practice JSON files and no longer cut the lists. An existing file that cannot be read is left untouched and the save fails. Writes go through `core.durable_files.write_bytes` (temp file, fsync, rename) under a thread lock and a sidecar `.json.lock` flock, so a stop mid-write leaves the previous file whole and two saves at once both remain. `core/` is unchanged.

German `/api/write-save` answers `{"ok": false, "error": "the text was not saved"}` when the write fails. Portuguese writing and conversation pages already reported a failed save.

The German writing page (Im Kontext and Tagebuch) shows "Gespeichert ✓", clears the draft or reloads only when the answer is HTTP success and `ok` is true. A refused save, an unreadable answer or a lost connection leaves the original and corrected text, keeps Speichern available and says in German that the text was not saved. When no answer came back, it also says to check the list before trying again. It never resends on its own.

Visitor Portuguese conversation lists now apply the same newest-first limit the signed-in path already used, so the list cannot grow on the page.

Pages still request the same limits as before: Portuguese conversas 5, escrita 5, arquivo 10, sessions API 5 (cap 20); German schreiben 10, archiv 50. Visitors on German writing pages still see an empty list.

## Not in this change

Recovering texts already dropped, other `safe_write_json` callers, and MiniMoi 1.5 ids, partner saves and Find.
