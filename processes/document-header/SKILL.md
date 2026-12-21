---
name: document-header
description: The six-line header that opens every detailed spec, build spec, build brief and handoff on this installation - Initiative, Serves, Purpose, Departs, Supersedes, Status. Read it before writing any such document, and when reviewing one. It is not for code files (see code-comments), commit messages or chat replies.
status: adopted
source: Spec-driven development reference, version 1.13, section 18.3. Adopted by the owner on 16 December 2026.
---
# The header every document carries

These are the first lines of every detailed spec, build spec, build brief and handoff. Write them as a fenced block, before the title, in this order and with these six labels:

```
Initiative:   ID and name
Serves:       the initiative's current design, file name and version
Purpose:      one sentence: what this delivers toward that design, and why
Departs:      "Nothing", or exactly what it narrows, replaces or defers, and who decided
Supersedes:   earlier spec or version this replaces, or "None"
Status:       draft | reviewed by ... | accepted by the owner on ...   Author   Date
```

## The rules

- **"Serves" names a version.** A file name and its version, not "the design".
- **"Departs" is never blank.** Write "Nothing", or exactly what the document narrows, replaces or defers, and who decided it.
- **Only the owner decides a departure.** If your work departs and nobody has ruled, say so in the line and stop for a decision; do not write "Nothing".
- **"Supersedes" is never blank.** Name the earlier document or version, or write "None".
- **"Status" carries three things:** the state (draft, reviewed by whom, or accepted by the owner and when), the author, and the date.
- **All six lines, every time.** A line you cannot fill is a question to ask, not a line to drop.

A reader who sees only these lines knows what the work is for.

## Names

Documents say "the owner". They do not name a person, a client or an employer. An agent author is named by its role, for example "Claude Code" or "Codex".
