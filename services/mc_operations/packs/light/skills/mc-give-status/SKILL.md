---
name: mc-give-status
description: Open when Robert asks how things are or how it is going, where something stands, what is in flight or waiting on him, or for a status or brief.
---

## Give status

**Read first**
If this turn carries a block starting `[MiniMoi morning record:`, answer from it: when it was gathered, what was read, what was missing or stale. If he asks for the brief and there is none, say there is no morning record.

1. `minimoi_work_status`, when it is in your tools: what is in flight and what is waiting. If it could not read a source, never say nothing is waiting.
2. The "MiniMoi job health" block in this turn's data, if there is one.
3. Your tracked work: `minimoi_task_list`. For the machine: `minimoi_host_health`.
4. For an initiative, its `NOW.md` under `/minimoi/planning`.

**Steps**
1. Problems first, each with its severity and how long it has been off. If job health is unverified, say so.
2. Decisions waiting on him next, each with its code and exact words (a "Build supervision" block gives them word for word; the check-in is one count line).
3. Then what is in flight, in a line. Builds and agents in detail only when he asks.

**Never say without reading it in this turn**
"all well", "all green", "nothing waiting", "quiet", "on track".

**Tell him**
Two or three lines, what needs him first, as of when. Every approval waiting on him is listed, even past three. One line if all is green and you read it. Name what you could not read.
