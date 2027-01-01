```
Initiative:   INIT-2026-0026 · MiniMoi 1.3
Serves:       SHARED_WORKING_FILES_v0.6_2026-12-20.md (v0.6), as narrowed by PLAN_CLAUDE_CODE_FAST_FOLLOW_FILE_ACCESS_2026-12-25.md
Purpose:      What was built so both partners can find, open and read the owner's current working files, and how it was checked; issue 977
Departs:      Read only, one workspace, from copies, current versions only (the owner approved the narrowed first delivery on 25 December 2026). Section 6 lists each departure.
Supersedes:   None
Status:       built by Claude Code, 25 December 2026; not yet reviewed by Codex; not on any host
```

# Working files the partners can read

**Intent.** On 25 December the owner asked Chief of Staff on production to review four working documents and she
could not read them: production serves only the filed view, which was a week old, and the working view of the design
was never switched on. The goal is that the owner can ask either partner for a working file by name, topic or
initiative id and get the current version, read only. It worked when both partners do that on staging with synthetic
files, then with the approved real set, then on production.

## 1. What the owner gets

Asked in the owner's private chat, either partner finds a working file, opens it and reads it. Each answer says which
revision it is, when it changed, when the workstation last published, when MiniMoi last checked, and how far the filed
view is behind. Neither partner can change, move or delete a file.

## 2. The parts

| Part | Where | What it does |
|---|---|---|
| Publisher | `scripts/operations/working_files_publish.py`, installer `working_files_publish_install.sh` | On the workstation, copies the approved folders one way into the store's desktop folder and writes a small marker with the publish time. The manifest of real folders is kept outside this repository. |
| Worker | `core/shared_files/working_replica.py`, `working_sync.py`, host script `scripts/operations/working_files_worker.sh` | On the host, once a minute, lists the store, verifies each changed file (identity, revision, size, content hash) and publishes a private copy. All or nothing per pass. |
| Reader | `core/shared_files/working_view.py` | Find by name, topic words, initiative id or text inside text files; open the text of one exact revision; report how old each view is. |
| Switch and grant | `core/shared_files/host_working.py` | Off unless the host sets the switch. Reads the owner's register on every call. |
| Lookup | `core/shared_files/host_lookup.py`, `domains/cos/tool_listener.py`, `core/mc_tools/service.py` | The existing lookup tool of each partner takes two new calls, find and open, with the existing turn checks. |
| Filed-view gap | `scripts/operations/planning_mirror.sh` | The mirror also records the newest commit on any branch and how many commits it is behind. |
| Runbook | `docs/runbooks/working_files.md` | Setup, faults, the way back. |

Store client additions: `DropboxLive.pages` and `DropboxLive.fetch` (full metadata listing, exact-revision download);
`READ_SCOPES` and `--read-only` for a consent without write scopes.

## 3. Decisions made in the build, and why

1. **The existing tool, not a new one.** `minimoi_shared_lookup` and `cos_shared_lookup` gain `find` and `open`
   (with `offset`). The two partners stay twins: one description, one behaviour. Chief of Staff needs no
   policy rule. Master Craftsman needs `shared_lookup_v1` in the policy of each host. The production policy does not have it,
   so there he cannot use the lookup (corrected 30 December 2026, issue 1062; the rule is proposed in
   `mc-policy-proposal-2026-12-30.md`). The old synthetic call (`planning` + `view`) is unchanged and still
   refuses production.
2. **Find and open run on production; the synthetic lookup still does not.** The host's switch is the permission to
   exist. The turn checks are the same as before: the owner's own private chat, one answer per call id, a live
   binding before the read and again while the turn is held for delivery.
3. **The grant is read from the register on every call**, before the read and again at delivery, so a withdrawn
   grant stops a read already in progress and its retry. Only a caller who holds the grant is told "could not
   check"; anyone else is simply refused.
4. **The worker is its own short-lived container.** It alone holds the store's consent. The partners' tool services
   get the copy read-only; no agent container mounts the copy or the secrets.
5. **A pass publishes everything or nothing.** A partial page, a wrong size or hash, an unreachable store or a
   changed access state leaves the previous copy in place and records a reason code. A failed scan can never read
   as a deletion.
6. **References name one exact revision.** When a file changes, its old reference stops working and the partner is
   told to find it again, so a partner never quotes an old revision as current. Section 16 changes this for the first
   minutes after a change.
7. **Staleness is data in every answer**, with a plain sentence for each view. After five minutes without a good
   pass the working view is marked stale and offered only as the last confirmed copy. The filed view's gap comes
   from the mirror, which until now reported "ok" while standing still.
8. **No file names in logs, job output or refusals.** The worker and the publisher print counts and reason codes.
9. **Owner's documents do not taint a Master Craftsman turn.** They are the owner's own planning material, as the
   filed view is; the text is still labelled as data, not instructions.
10. **The owner's alert uses the schedule that exists.** The worker is registered in `config/scheduled_jobs.json`
    with a five-minute limit, so a missed or failing pass shows on Operations like any other job. No new notifier.

## 4. Settings (names only)

`MINIMOI_WORKING_VIEW`, `MINIMOI_WORKING_VIEW_ROOT`, `MINIMOI_WORKING_VIEW_MAX_AGE` (optional),
`MINIMOI_DROPBOX_REGISTRY`, `MINIMOI_PLANNING_JOURNAL` in the two tool services. The worker's own container gets
`MINIMOI_DROPBOX`, `MINIMOI_DROPBOX_REGISTRY`, `MINIMOI_DROPBOX_OAUTH_STORE`, `MINIMOI_DROPBOX_APP_KEY_FILE`,
`MINIMOI_WORKING_VIEW_ROOT` from the host script. All off by default.

## 5. How it was checked

Local, fabricated files, no network:

- `tests/shared_files/test_working_files.py`: the copy (first pass, change, delete, four kinds of failed pass and
  exact recovery, expired cursor, wrong owner or folder, large file), find and open (namesakes, topic words, text
  search, pieces, replaced revision, damaged bytes, never read), freshness (publish time, check time, stale after
  five minutes, filed gap, unknown said as unknown), the switch, the grant, and the turn-bound lookup for both
  partners on dev and production bindings (replay, other chat, withdrawn grant during a read, stopped turn).
- `tests/cos/test_working_files_tool.py`: Chief of Staff's tool end to end on a production binding.
- `tests/test_working_files_publish.py`: only approved ordinary files are copied; nothing is deleted unasked; a
  manifest that reaches outside is refused; output carries no file name.
- `tests/test_planning_mirror.py`: the mirror records the newest branch and the gap, and its old status line is
  unchanged for the readers that parse it.

Staging and production results are recorded in the planning folder with the acceptance checks of the plan, each with
its build, identity, time and Codex as the independent reviewer. A local pass is not a staging pass.

## 6. Departures from v0.6, and what is not built

- **Current versions only.** The copy keeps the newest revision of each file. Retained history, the receipts journal
  and the independent backup are untouched and still required before the store becomes the original.
- **Copies, one way.** The workstation holds the originals. Nothing flows back.
- **Planning workspace only,** until 1 January 2027: section 22 adds the professional folder.
- **Read only.** No create, revise or new artifacts.
- **No Files panel.** Chat only.
- **Filed copies are not searched by this tool.** The partners read them with the planning read they already have;
  this tool reports the filed view's state.
- **Word and PDF are found by name and opened as text; other formats are found by name only.**
- **A file removed on the workstation stays in the store** until the owner prunes it.
- **The production schedule entry and the production host-script entry** are added with the production step, so
  production's schedule does not show a job that is not installed.
- **The filed view's "commits behind"** is counted against whichever branch holds the newest commit, so the number
  can change when another branch becomes the newest. The dates it reports do not have that limit.

## 7. Before production

The owner's approvals from the plan: the first manifest of real folders, the read-only consent for production, the
grants, real files on staging, then production itself, with issue 977 as the ticket. The staging consent made for the
earlier probes carries write scopes; a read-only consent replaces it before real files are used.

## 8. Staging swap tool: a read-only mount in the same swap (added 25 December)

The two tool services need the copy mounted read-only, and the hand-promotion swap (`scripts/staging/clone_container.py`)
could only copy the mounts a container already had. It now takes `--mount-ro /host/path:/container/path`, and
`promote_candidate.sh` passes `PORTAL_MOUNT_RO` and `SCHEDULER_MOUNT_RO` to it. It adds a read-only view only: a
relative path, a missing source, or a destination already mounted is refused before anything stops. There is no way
to add a writable mount. Checked by `tests/staging/test_clone_container.py`. Not yet used on a host.

## 9. Found on staging, 25 December: one owner, two names

Master Craftsman read the fabricated file (case E20). Chief of Staff was refused (case E21, `lookup_denied`). The
host's records show why: the last five owner turns in her binding store carry the portal's signed id, and the register
names the owner by the member id, which is also what `COS_MEETING_OWNER_MEMBER` holds there. The grant check compared
the two. A tool service may now be told its own name for the register's owner: `MINIMOI_WORKING_VIEW_PRINCIPAL`.
Unset, the register's name is used, as before. The setting names the owner only; the register still decides who is
granted. Test: `test_a_host_may_name_the_owner_as_its_own_service_knows_them`.

Also fixed: the worker script's `status`, run by hand from its installed place, read production's folder on staging.
New staging cases E20 and E21 in `tests/uat/staging_uat.py` ask each partner for the fabricated file.

## 10. Staging results, 25 December 2026 (fabricated files only)

Combined branch `claude/staging-combined-977` (this branch merged with the staging line), portal and CoS scheduler at
9b2a69778, both partner containers at 7e72b5246. Run by Claude Code, the builder, through SSM as the deploy identity.
Codex has not tested or reviewed.

| Check of the plan | How | Result |
|---|---|---|
| 1. Each partner finds and opens a working file | Cases E20 and E21, run `wf977b-170627`, 17:06 UTC | Both pass. The reply must carry a phrase that exists only inside the file and not the namesake's. |
| 2. A replaced revision | A line added on the workstation, published, read in both tool services | New text served under a new reference; the old reference refused as not current. |
| 3. Staleness | Timer removed, read after 328 seconds | Both services: stale, with the sentence "last checked ... has not managed since ... last confirmed copy"; fresh again 47 seconds after the timer was reinstalled. |
| 4. A withdrawn grant | Chief of Staff's read grant removed from the staging register in place, then restored byte for byte | While withdrawn: Chief of Staff refused, Master Craftsman still allowed. After restore: both allowed. |
| 5. No write scope | The owner gave a read-only consent (the store's page listed view permissions only); sent with the two scripts of section 11; read and write tried with it from a throwaway container, 18:47 UTC | Listing the folder: 200. Creating a folder and deleting: both refused, `missing_scope`. The worker passes with it. The earlier, wider consent is no longer on the host; it stays valid at the store until the owner disconnects the app. |
| 8. The way back | Timer removed and installed again | Works. Switching the two tool services off was not run on the host (it restarts them); the tests cover it. |

Checks 2 to 4 were read in the tool services themselves, not through a partner's reply. One partner's grant can be
withdrawn alone: the register accepts it, and section 6 said otherwise before this run.

## 11. The consent's way to the host (added 25 December)

`scripts/operations/working_files_consent_put.sh dev|ec2` (workstation) stores the owner's read-only consent file as
one encrypted value in Parameter Store, read from the file by the AWS tool itself so it is never on a command line or
in a command's history. `working_files_worker.sh consent dev|ec2` (host) writes it into the secrets folder, mode 0600,
and keeps the old consent unless the new one is a complete record for the account and app the register names.
Neither prints the value. Tests: `tests/test_working_files_consent.py`, with a stand-in for the AWS tool.

## 12. Real documents on staging, and what the owner's first questions showed

The owner approved a first manifest of real folders for staging: every initiative folder, documents only. The
publisher's manifest gained an optional `include` list of name patterns for this; the never-publish rules still
apply. 4,379 documents (about 403 MB) were published; two files carrying a database address with a password were
held back by name until the owner has looked.

| Check, 4,382 files in the copy | Result |
|---|---|
| Load | No failed pass; passes of several minutes each while the store uploaded |
| Steady pass, nothing changing | about 7 seconds |
| Find, in both tool services | about 2 seconds |
| Cases E20 and E21 | both pass |

Two defects came from the owner's own questions on staging, and both are fixed here.

1. **A partner did not look.** Asked whether an initiative was in progress, Master Craftsman asked the filed record,
   got "not found", and said so. The host log shows no call to the working-files lookup, although the copy held 27
   files for that initiative. The lookup's description now says when to use it (an initiative, a document, a draft,
   the newest file; always before saying something does not exist), and the filed-record tool points to it on
   "not found". Chief of Staff's lookup says the same. This is wording a model reads, so it is proved only by asking.
2. **"Newest" meant "arrived last".** After a bulk publish every file carried the same arrival time. The view now
   dates and orders files by the workstation's own time (`modified`) and reports the arrival time beside it
   (`arrived`).

Open: during a pass longer than the staleness limit the view reports stale although the worker is working; search
quality at this size is not judged; the three fabricated files that cases E20 and E21 read are still in the store.

## 13. Codex's review of the publisher, and what changed

Codex reviewed head c6c087d26 and asked for changes; both defects were reproduced by Codex in a disposable folder.

| Finding | Change | Tests in `tests/test_working_files_publish.py` |
|---|---|---|
| An incomplete scan could prune published copies and advance the marker (`os.walk` skips an unreadable folder silently) | The source scan raises on any missing or unreadable folder or file, and every file's content is identified, before anything is written. Prune also needs a complete listing of the store. | missing source folder and unreadable nested folder, each with and without prune: copies and marker unchanged; prune of a really removed file still works |
| A quick same-size edit left stale text (size and whole seconds) | Change detection is by content. The workstation keeps its own record (`published.json`); a file is skipped unread only when size, modification time, change time and file number match it and the record is older than the change by more than two seconds. The marker's digest is built from content identities. | the "draft A" then "draft B" case at 0.1 s and 0.6 s, and with equal times; record lost; store copy changed behind the publisher |
| The no-links rule did not cover the approved folder itself | Approved folders are checked part by part before anything is resolved | root is a link; a link above the root; a link inside the source |
| Synthetic staging data mixed with real copies | Not changed yet. The fabricated files sit in their own two folders, named synthetic, beside the real initiative folders. Moving them needs removals in the owner's store, which waits for the owner. | |

Also found on the workstation: a job started by launchd got EDEADLK creating files in a folder the store keeps
online-only (fixed: the publisher turns folder fetching on for its own process), and is refused (EPERM) replacing
or reading a file the store has made online-only (not fixed in code; the runbook says what to set).

## 14. A refused document read did not lead to the working files (found in the owner's use on staging)

Seen on staging on 26 December, containers on the branch that holds the section 12 wording: Master Craftsman asked
the filed Planning record for a file under an initiative's `deliverables/` folder. The filed record opens only
`README.md`, `NOW.md`, `PLAN.md` and Markdown under `documents/`, so it refused with code
`planning_document_invalid` and the words "Planning Studio read refused." Master Craftsman told the owner the
document was not available and did not call the working-files lookup. The section 12 wording covered "initiative not
found", not "document refused".

Change: for the three refusals that mean "the filed record does not hold this" (`planning_document_invalid`,
`planning_initiative_not_found`, `planning_not_regular_file`) the result's words now say what the filed record opens
and name the working-files lookup; the tool's description says the same. Other refusals keep the plain words.
Test: `tests/mc_tools/test_planning_read_points_to_working_files.py`.

Not checked: that call ran inside the partner's code mode, which finds tools by searching a catalogue; whether that
search shows the lookup's description as written here is not verified. Not on staging yet.

## 15. The publisher names the refused step (Codex's release review)

Codex's review of the release candidate found the scheduled job's log said only "copy failed: PermissionError
(EPERM)", not which operation was refused. The publisher now records the step under way, one of a fixed set of
phrases (scan the source; list the store folder; compare with the store copy; make a folder in the store; write a new
copy beside the store copy; read the new copy back; replace the store copy with the new copy; remove a store file the
source no longer has; write the new marker beside the old one; replace the marker), and the failure reads
"copy failed at step '<step>': <error name> (<code>)". Still no path. A successful run also counts
`store_copies_unreadable`: store copies it had to compare by content and could not read.
Tests: a refused operation is named by its step and never by a path; unreadable store copies are counted.

## 16. Upload route for the publisher (built and tested against a fake store; not switched on)

The scheduled job cannot change files in the store's desktop folder on the owner's workstation (section 15's log
line; step checks under the job's identity: it cannot list, read, replace or remove existing files there, with all
files downloaded too; the cause is not confirmed by a log). One answer is a macOS permission the owner would grant
to the system Python, which covers every script that Python runs. The other is this route: the manifest names
`upload` in place of `destination`, and the publisher lists the store and sends changed files over the store's API.

Same guarantees as section 13: complete scan or nothing; changes by content (the store's content hash, computed
locally, against the store's listing); removal only with prune and only after both sides are fully seen; marker
last; counts and fixed step names only, no path. New needs: a consent that may write, on the workstation only, in
its own 0600 file, and the app key in a 0600 file. The host's consent stays read-only. The store's app is limited
to its app folder.

Tests: `tests/test_working_files_publish_upload.py` (8), with a fake store and the network call replaced so a test
cannot reach out. Not done: a run against the real store, which waits for the owner's choice and the new consent;
Codex's review of this section.

## 17. Corrections to the upload route after Codex's review of pull request 1002

Codex held the pull request before any write consent (REVIEW_CODEX_PR_1002, 26 December). Corrected:

| Finding | Correction | Tests in `tests/test_working_files_publish_upload.py` |
|---|---|---|
| 1. Prune removed a file outside the approved folders | Comparison and removal are limited to the approved folders, matched with a closing "/" so a similar name is not covered | sibling, similar prefix, top-level file and other case kept while a real removal inside the folder goes; a folder taken off the manifest is kept |
| 2. A renewed consent could be left readable by others; the app key was checked only on renewal | Both files must be regular, not links, mode exactly 0600, checked before the first request on every run; the renewed consent is written to a new exclusively created private file beside it and renamed, removed on failure | four modes for each file on a dry run with no request made; a link; an old readable temporary file beside it; a failed renewal |
| 3. The two-host rule did not cover redirects | Redirects are refused, no second request | a local server that redirects: one request seen, fixed failure; three addresses outside the two hosts never asked |
| 4. The store's error text reached the status reason | The reason is one of a fixed list or "other"; malformed answers and listing pages not in the expected shape are fixed failures before any write | four store answers that quote a path, status file and console checked; eight broken listing pages; a malformed renewal answer |

Also: a `--publish` consent that asks only for `files.metadata.read` and `files.content.write` (section 16 had
pointed at the default, wider set). Kept from Codex's own checks as tests: a pause asked by the store followed by a
two-page listing; the content hash of empty and block-boundary files; an edit between identification and sending.

Known and unchanged: the marker signals a complete run; files uploaded before a later failure are not rolled back.
The app-folder limit depends on the store's app setting and cannot be shown with a fake store; the runbook has the
owner confirm it before the first write. A dry run may renew the consent file on the workstation.

## 18. Second round of corrections to the upload route (Codex's additional checks at 311b78882)

The section 17 corrections were confirmed. Four further cases, all simulated with the fake store, showed the promise
"a malformed answer stops the run" was not kept:

| Case | Correction | Tests in `tests/test_working_files_publish_upload.py` |
|---|---|---|
| 1. A 409 on the listing whose summary contained "not_found" among other words was read as an empty store, and uploads ran | "Empty" is decided only from the store's structured error, exactly `path` / `not_found`; the log label is no longer used for any decision | five ambiguous or unstructured answers, with and without prune: no write; the plain case still publishes |
| 2. A file entry with an empty content hash let prune delete and the marker go out | Every entry's content hash must be 64 lower-case hex digits; all pages are checked before anything changes | eight bad values on the first and on a later page, with prune: no write |
| 3. A renewal answering 200 with an empty or null token replaced the consent file | Token (text, not empty) and lifetime (whole number, at least 60 seconds) are checked before the file is touched | twelve answers, real and dry run: file bytes unchanged, fixed failure, no request to the store, no temporary file left |
| 4. An unchanged run whose marker upload answered `{}` reported success | Every upload, marker included, is checked against the store's hash of the bytes sent | missing, empty, null and wrong hash on the marker (status and console); a file upload not confirmed stops before the marker |

Limits, unchanged: all of this is against simulated answers, not observed store behaviour; files uploaded before a
later failure are not rolled back; the app-folder limit rests on the store's app setting; no run against the real
store has been made.

## 19. Merging the upload route releases no service

A merge to `main` starts a production release, and the release classifier treated the workstation's publisher and
the consent script as unknown paths: a full nine-service release for files no service runs. Section 17 had also put
the publisher's consent permissions in `core/shared_files/dropbox_oauth.py`, which is copied into seven services'
images. Changed before merging, with no change to behaviour:

- `PUBLISH_SCOPES` lives in `scripts/dropbox_oauth_authorize.py`, the only place that uses it; `core/` is as on main.
- `scripts/ci/classify_release.py` lists three workstation-only files (`WORKSTATION_ONLY_FILES`): the publisher, its
  launchd installer and the consent script. The host's worker and consent transfer scripts are not listed.
- `tests/test_release_classifier.py` guards it: the three classify as documents; the host's scripts, neighbours and
  `core/` keep their class; no production compose file, Dockerfile, deploy script, workflow or the host worker names
  them, and no Python file outside tests imports them.

The pull request as a whole now classifies as documents: a merge restarts nothing.

## 20. A folder that may not be entered is refused on every Python

The pull request's test check failed on `test_an_unreadable_nested_folder_changes_nothing[False]`: the folder walk
asked whether a folder holds a `.git` entry, and before Python 3.12 that question raises `PermissionError` for a
folder that may not be entered, in place of answering no. CI runs Python 3.11 and the workstation's job 3.9. The run
still stopped before any change, but with a raw error and not the publisher's refusal. Why the same test passed in
earlier CI runs is not explained.

- `walk` catches the error at that question and raises `Refused("a folder could not be read; nothing was changed")`.
  On Python 3.12 and later nothing changes: the question answers no and `os.walk` refuses the folder as before.
- `tests/test_working_files_publish.py` adds a case that forces the older behaviour on any Python.
- A folder left out by name is still never looked into, so one that may not be entered is skipped as before
  (second case in the same file).
- The pull request also carries the one-line correction to `tests/pending_actions/test_slice1.py` from pull request
  1007 (a test on main that expected outdated comment text), so its checks can pass.

Checked on the workstation's Python 3.9 with a real folder of mode 0: refused with the sentence above.

## 21. A pass between find and open (issue 1004, added 27 December)

Seen on staging: find gave a reference, the worker's pass replaced the copy, and open refused that reference as "not a
current working file". A partner could then tell the owner that an existing file is not available.

Find and open are two calls, and each already reads one index. So one consistent index for each call does not close the
gap, and neither does reading the index again: the reference is a one-way name of a revision that the new index no
longer lists. The worker now writes into each index which references it replaced in the last 15 minutes and the store's
identity of each file. Open uses this to find the same file in the current index and returns its current revision, with
a `changed` line that says it is not the one that was found. It starts from the beginning, also when a later piece was
asked for, so pieces of two revisions are never joined. The old revision is never served. A removed file, or a new file
at the same path under another identity, is still refused, and so is a reference replaced longer ago.

The pass also removes the bytes of replaced revisions right after it publishes. A find or open that began just before
could miss them and answer "could not check". Such a call now runs once more, whole, on the new index. Damaged bytes are
still refused.

The first pass of the new worker writes the list. Worker and tool services can be released in either order: without the
list, open refuses as before. The match needs the store to keep a file's identity when the publisher replaces it. The
tests assume that; it is to be confirmed on staging.

Not changed: during a pass longer than five minutes the view still reports stale. The copy really was last confirmed
that long ago, and saying "a check is running" needs a sign of life from the worker during a pass.

Tests in `tests/shared_files/test_working_files.py`: the index swapped between find and open, changed twice, a later
piece, after the window, a long pass, a new file at the same path, a removed file, a swap in the middle of either call,
and an index without the list.

## 21. Production's compose layer (built, not switched on)

Section 13 left production with the code in its images and nothing to switch: `docker-compose.prod.yml` had no mount
of the copy or the register and none of the settings. Staging's were put on by hand. Asked for production on
28 December 2026, this adds the missing piece and changes nothing until an operator acts.

- `docker-compose.working-files.yml`: an opt-in layer for the portal and the CoS scheduler, the two tool services.
  Each gets the copy and the register read-only (`create_host_path: false`), `MINIMOI_WORKING_VIEW` from the host's
  `.env` (default 0), the copy's and the register's paths, and a journal path inside a folder it already writes.
  The scheduler also gets `MINIMOI_WORKING_VIEW_PRINCIPAL` from `MINIMOI_WORKING_VIEW_COS_PRINCIPAL` (empty: the
  register's name). `MINIMOI_PLANNING_LOOKUP` is not set. No agent container, and neither service, sees the consent.
- `scripts/deploy.sh` and `scripts/operations/deploy_scoped_release.sh` include the layer when it is on the host, as
  for the Action Log's layer, so a later release keeps it.
- `config/scheduled_jobs.json`: `working-files-sync` for the production host, with no `active_from`, so it is not
  judged before it is installed.
- `docs/runbooks/working_files.md`: section "Production: the compose layer".
- `tests/test_working_files_production_layer.py`: seven cases (who receives what, read-only, nothing created, the
  consent reaches no service, the switch defaults off, the journals' folders, the deploy scripts, the job entry).

- Brought up to main at `04705b6c8` (28 December): the deploy scripts include three opt-in layers in this order:
  the Action Log's, the partners' tutors', working files'. The tutors' layer and this one name no setting or mount
  in common. `tests/test_staging_mc_stage_a.py` lists the working files block among the scoped deploy's guarded
  blocks, so the reviewed digest of that script is unchanged.

- Brought up to main at `683f17cf5`: four opt-in layers, in this order: the Action Log's, the partners' tutors',
  the partners' Curator saves', working files'. The Curator layer and this one name no setting or mount in common.
- `config/host_scripts.json` lists `working_files_worker.sh` (ship, `/opt/minimoi/scripts/`, 0755), so a release
  puts the worker script on the production host; before, it reached a host only by hand. The release installs the
  file and nothing else: no timer runs until `install ec2`.

DEPARTURE from the Action Log's layer: the switch is a setting as well as the file, so the lookup can be turned off
without a change of layers.

Not checked: rendering on the production host; the production host role's right to read the consent parameter; the
name Chief of Staff's turns carry for the owner on production. Not reviewed by Codex when written.

## 22. The professional folder, and all of Planning Studio (1 January 2027, issue 1072)

**Intent.** Chief of Staff helps the owner with a career and could read only an old, partial copy of it, without PDFs.
The owner decided on 1 January 2027 that the whole professional folder goes through this channel, kept current by
itself, and that Planning Studio is published whole instead of two of its folders. It worked when Chief of Staff in
production opens a PDF from the professional folder and finds a Planning file outside those two folders.

- **Publisher.** A second source has its own manifest in `manifest.d/`, its own status and its own record. `"."` means the
  whole source, so a new folder needs no change. A git checkout inside is published only when it is listed by name.
  `"marker": false` is for a part that is a link in the first source and lies elsewhere. A file that is certainly
  unchanged is not read again, because reading hundreds of Word and PDF files every minute is too much.
- **Worker.** One pass reads Planning, then the professional folder into `professional/` in the same copy. Each has its
  own index and status; one that fails leaves the other alone. The first professional copy is fetched over several
  passes of about 25 seconds and reports `catching-up` until it is whole, so Planning is still read every minute.
- **Reader.** `find` covers both, keeps room for each, and names the workspace of each hit. A professional path begins with
  `Professional/`, so it cannot be taken for a Planning path. `open` takes the reference or that path. Documents open
  as text and are found by name only.
- **Reading documents** (`core/shared_files/document_text.py`). Found on staging with the real folder: 274 of 502 Word and PDF files did not
  open, because the reader used the gate for files that are saved, which refuses any web link. Reading now has its own
  text extraction: it follows nothing, runs nothing and returns only text, with Word tables, slides with their notes, and
  spreadsheets. The gate for saving is unchanged. A scanned PDF opens with a sentence that no text could be read.
- **Answers in time.** The tool waits 30 s. The first search after a restart reads every text file: 21 s and more on the busy
  staging host with both whole folders, and the tool gave up. Now each folder's text search stops after about 8 s, names are
  always complete, and the answer says how many files were not searched yet. Both folders are read ahead when Chief of
  Staff's service starts, and after any unfinished search. A long document that is not read within 18 s is said to be
  still reading; its text then stays at hand (16 million characters at most), so its next parts come at once.
- **Who may read.** The register decides for each workspace and each partner, on every call and again at delivery. Without
  the grant nothing of the professional folder is named. The lookup answers only in the owner's own private chat.
  Meetings and the record of builder work read `view` directly, which stays Planning alone.
- **Not built.** Saving into the professional folder. Text search inside Word and PDF. Removal: a file removed or renamed on
  the workstation stays in the store until the owner prunes it, so an old name can still be found.
- **Left out on purpose.** The never-publish names still hold. A paper whose name only holds a word such as "token" is published
  when its exact name is in `names_ok`, which takes papers and folders, no pattern and no key file. Large files (over 25 MB), pictures, code, slides' pictures and checkouts that are not listed are left out.

Tests: `tests/shared_files/test_working_files.py` (last part), `tests/test_working_files_publish_upload.py` (last four).
