```
Initiative:   INIT-2026-0038 · MiniMoi product · Pillar 1
Serves:       The owner's request of 30 December 2026: Master Craftsman already knows the current state and answers from it. No design file names this block; the nearest is HANDOFF_CODEX_TO_CLAUDE_CODE_PARTNER_VOICE_AND_MEIN_DEUTSCH_v1.1_2026-12-30.md (v1.1)
Purpose:      Every written message to Master Craftsman and to Chief of Staff carries what runs where, what went in and what is open, with times, so that they answer at once and call no tool for it
Departs:      From #592 (trimmed messages) in one point: a message now carries this block also when its words do not ask for it. Asked for by the owner. And from the rule of 12 November 2026 (#542) that deployments and job health are not Chief of Staff's to know: the owner replaced it on 30 December
Supersedes:   The one-line deploy note of #592, except where the block is switched off
Status:       built, not yet proved on any host · Claude Code · 30 December 2026
```

# The current state in every message

**Intent.** The owner's first question of the day was "What was the latest deployment into Prod?" The answer took 59
seconds, because Master Craftsman looked it up: two file reads and two GitHub reads. The facts were already on the portal's
disk, and the note attached to the message told him to look elsewhere. It has worked when he answers such a question from
the message itself, with the time of the fact, in a few seconds and with no tool call.

**The owner's decision of 30 December, for Chief of Staff:** she "should know or be able to find out since it has solution
wide view". His example is "What went in for Mein Deutsch?". So she gets the same lines as Master Craftsman, in her
written chat. Her persona and her voice still follow the older rule until their own release.

## What it holds

The block comes first among what the platform attaches. It has a header, which says that it is data and when to look
further, and up to seven lines. All times are Chicago time.

| Line | Example | Read from |
| --- | --- | --- |
| Production | "Production: release e2974e1, version 1.5; on 5 services; verified 30 Dec 08:57." | `delivery.json`, else a finished `status.json` |
| A newer deploy, only if there is one | "Newer deploy 0123abc: IN PROGRESS since 30 Dec 10:02." | `status.json` |
| Went in | "Went in: Master Craftsman and portal 31 files, Mein Deutsch 4, tests 1." | the changes recorded for the release; for an older release, the changed files in its manifest |
| Staging | "Staging: release p1-package, branch claude/p1, confirmed by its images, recorded 29 Dec 20:11 (report of 10:07)." | staging's hourly health report, `health-dev.json` |
| MC agent and Guildhall | "MC agent: mc-agent-v0.1.36-5 (released 30 Dec 09:07)." | `mc-agent.json`, `guildhall.json` |
| Jobs | "Jobs: 1 needs action; checked ec2 30 Dec 10:07." | the health reports. The full job-health block is still attached, unchanged |
| Open | "Open: 3 waiting on the owner; 2 delegated jobs open; read 30 Dec 10:12." | the waiting view already built for the same message |

The release files are in `/opt/minimoi/release-status` on the host, which the portal reads at `/app/runtime/release`.

**The limit is 700 characters,** without the header (about 410). Over it, whole lines are left out, the last first: Open,
Jobs, MC agent and Guildhall, Staging, Went in. Production's lines always stay.

## What went in

When the owner's words ask what went in or what changed, or name an area together with a release word, a second part follows
the block, up to 2,500 characters. If he names an area, it holds that area only. It gives the release's subject, the number
of changed files by area, the changes themselves in the developers' own one-line words, whether the area got a new image,
and the release notes written by hand for its services. The areas are Mein
Deutsch, Meu Português, Curator, Chief of Staff, Master Craftsman and portal, voice, operations, tests, documents and
"other". One table in `core/current_state/went_in.py` maps a file to its area.

**How the deploy records it.** Before it replaces anything, the deploy's step "Record what goes into this release" does this:

1. It asks the host which release is verified there now. That is the commit in `delivery.json`, or in `PRODUCTION.json` on a
   host that has no `delivery.json` yet. If the same commit is deployed again, it is the release before it.
2. In the full history it counts every changed file since that commit, by area, and collects the commits' subjects. It uses
   the table above. Merge commits are left out, because their own commits are listed.
3. It writes `went_in.json` in the release-status folder. After the deploy is confirmed,
   `write_production_delivery_record.py` copies it into `delivery.json`, and into this release's line in `history.jsonl`.

It is a file of its own because the manifest may hold 4,096 bytes. `went_in.json` may hold 8,000 bytes: at most 40 subjects
of 120 characters each. The newest three of each area come first, so that a large release does not hide a small area. If
subjects are left out, the text says so.

**What it does not know, it says.** If the previous release is not recorded, or this one does not descend from it (after
going back to an older release), only the files of the last commit are counted, no change is listed, and both the line and
the text say that. The step can never stop a release: if it fails, the record has what it had before, "Recorded as changed
files only".

**Older releases** have no such record. For the release of 30 December, e2974e1, the text still says that only the first 12
of its 84 files are recorded. The first deploy with this change records its own.

## The words to know

- **verified**: the release script saw the released images running. It is not a test of a feature. The time is that
  moment, not the time the file was last written.
- **on portal**, or **on 5 services**: a release replaces only the services it selected.
- **IN PROGRESS**: a deploy started and has not recorded its end. After 45 minutes it also says **STALE**.
- **FAILED**: the deploy's own check failed. The line says that production still has the images of the verified release
  only if that check shows it for every service. Otherwise it says that what runs since then is NOT READ.
- **STALE** at a host: its report is older than the job-health limit (3 hours; 36 hours for the Mac).
- **NOT READ**: the record is missing, damaged, dated in the future, or could have been changed by another user.

STALE, NOT READ and IN PROGRESS are the words on which a partner looks it up live.

## How it works

- `core/current_state` reads the files and writes the lines. It uses no network and no model, and it takes no partner name.
- **Master Craftsman:** `minimoi_portal/guild_ui/current_state.py` adds it to the configured owner's messages.
- **Chief of Staff:** the state travels as `state` in the signed answer that her service already reads for the waiting list
  (`/internal/mc/v1/waiting`). Her copy is refreshed every minute and not used after five. The header shows when the state was
  read. `state_block` (`domains/cos/owner_waiting_client.py`) writes the same lines, and counts what is open from her own list.
  `domains/cos/confer_service.py` adds it to the changing part of her prompt, for the owner's written messages. No message
  waits for the portal. Without a copy it says "Current state: not loaded".
- Either service can be deployed first: an older one ignores `state`, and a newer one without it says that it is not loaded.
- **The last verified release is kept.** A new deploy overwrites `status.json` when it begins. So
  `write_production_delivery_record.py` now also writes the verified record, with its changed files, to `delivery.json` in the same folder. Until the
  first deploy with this script, a finished `status.json` is used.
- **Voice says the same.** The release line at the start of a voice call, and the one read during a walk, come from the same
  code. The job counts do too. The call's line has the host's own release only, because the call's status text is short.
- **`minimoi_live_status` is corrected.** It looked for the production record in a folder that the portal does not have, and
  for field names that the record does not use. It now reads `delivery.json`.

## Known limits

- A container swapped by hand, with no deploy recorded, does not show.
- On production, the staging line is up to an hour old.
- Staging cannot see production, and says so.
- A deploy that stops without recording its end shows as IN PROGRESS, then STALE, until the next one.
- Only agent requests that ask the owner something are counted, not all open ones.
- "At least" stands before the number of delegated jobs when there are more than the view lists.
- Each message to Master Craftsman is up to about 1,100 characters longer, and stays in the conversation's history. For Chief
  of Staff it is in the prompt of that message only.
- What went in is told for production's last verified release only, not for staging. Earlier releases stand in
  `history.jsonl`, which the block does not read.
- An area is a folder. A change in shared code, such as `core/`, counts as "other", also when it changes what Mein Deutsch does.
- The subjects are as good as the developers wrote them.
- The recording step makes a deploy longer, by an estimated half a minute (not measured).
- Chief of Staff's persona still tells her to leave deployments to Master Craftsman, so she may still send the owner to him.
- The mc-delivery skill in his persona still tells him to read the record first. The header says otherwise. Whether he
  follows the header is what the staging test must show.

## Switch and rollback

`MINIMOI_CURRENT_STATE=0` in the host's settings, then recreate the portal and `cos-scheduler` containers. Both read it. The block goes, the short deploy note
comes back for questions about releases (without the advice to look it up live), and voice uses its earlier release line.
Putting the earlier release back also works: it does not read `delivery.json`.

## Pending

- Chief of Staff's persona and voice wording, which still follow the rule of 12 November, in a persona release of their own.
- One sentence in Master Craftsman's persona, "answer from the current state", in the same way.
- Possibly later: an hourly job that looks at the running images again, which would show a swap made by hand.

## What the host needs for Chief of Staff

- `MINIMOI_OWNER_WAITING=1` for the portal and for `cos-scheduler`. Without it she has no block and no "not loaded" line.
- `MINIMOI_MC_ROOMS_STATE_DIR` for the portal, an absolute path. Without it the address is not there.
- The signed channel she already uses: `PORTAL_COS_OWNER_KEY_FILE` and `PORTAL_COS_OWNER_ENV` for the portal;
  `COS_WAITING_URL` or `COS_ROOM_APPROVE_URL`, `COS_OWNER_ASSERTION_KEY_FILE` and `COS_OWNER_ASSERTION_ENV` for her service.

## How to test it on staging

1. Open a new chat with Master Craftsman. As the first message, ask "What was the latest deployment into prod?"
2. Expected: he says that production is not visible from staging, and invents no release. He may then look it up, because the
   block does not hold the answer there. So this step does not prove the speed; step 3 does.
3. Ask "What is on staging?" Expected: the release, the branch and the time from the
   Staging line, in a few seconds, with no tool call in the work thread.
4. Ask "Please check that live." Expected: now he does use a tool.
5. Ask Chief of Staff the question of step 3, in a new chat. Expected: the same release, branch and time.
6. Ask both "What went in for Mein Deutsch?" Expected on staging: that no list of changes is recorded there.
7. Set `MINIMOI_CURRENT_STATE=0`, recreate both containers and repeat step 3. Then remove the setting.

The question that started this can be proved only on production, after a deploy: the answer names the release and its time.

| Check | Staging | Production |
| --- | --- | --- |
| The host's own release is answered from the block, with its time and no tool call | pending | pending |
| Chief of Staff gives the same answer in her written chat | pending | pending |
| "What went in for Mein Deutsch?" gives what is recorded, and says what is not | pending | pending |
| "Check that live" uses a tool | pending | pending |
| The switch takes the block out | pending | not planned |
| A voice call gives the same release and time | pending | pending |

**Automated tests:** `tests/current_state/`, `tests/guild/shop_floor/test_mc_context_trim.py`,
`tests/owner_waiting/`,
`tests/test_production_delivery_record.py`, `tests/mc_tools/test_readings.py`. None calls a model or a host.
