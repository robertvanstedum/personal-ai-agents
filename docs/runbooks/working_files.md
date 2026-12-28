# Working files the partners can read

Issue 977. Build spec: `specs/working-files-read-977.md`. Design: SHARED_WORKING_FILES v0.6 (planning repository).

Master Craftsman and Chief of Staff find and open the owner's working files through one lookup tool. The files travel
one way: workstation, working store, server copy, partner. Nothing here writes to the store from the server, and
nothing commits to git.

```
workstation folder --(publisher, every minute)--> store's desktop folder --(store's own client)--> working store
working store --(worker on the host, every minute, read-only consent)--> private copy on the host
private copy --(read-only mount)--> the two tool services --> the partners' lookup tool
```

## The three switches

| Where | Switch | Off means |
|---|---|---|
| Workstation | the launchd job `ai.minimoi.working-files-publish` and its manifest | nothing new reaches the store |
| Host | the timer `minimoi-working-files.timer` | the copy stops moving; after five minutes the partners call it stale |
| Tool services (portal for Master Craftsman, CoS scheduler for Chief of Staff) | `MINIMOI_WORKING_VIEW=1` | the lookup answers "not connected here" for find and open |

Setting names only; values live on the host and are never printed.

| Setting | Service | Meaning |
|---|---|---|
| `MINIMOI_WORKING_VIEW` | both tool services | `1` switches find and open on |
| `MINIMOI_WORKING_VIEW_ROOT` | both tool services | the copy, mounted read-only |
| `MINIMOI_DROPBOX_REGISTRY` | both tool services | the owner's folder register: who may read what |
| `MINIMOI_PLANNING_JOURNAL` | both tool services | a writable file; each tool call is answered once |
| `MINIMOI_WORKING_VIEW_MAX_AGE` | both tool services, optional | seconds before the view is called stale; 300 when unset |
| `MINIMOI_WORKING_VIEW_PRINCIPAL` | a tool service, optional | this service's own name for the register's owner, where the two differ (staging: Chief of Staff's scheduler carries the portal's signed id). Unset: the register's name |
| `MINIMOI_PLANNING_LOOKUP` | staging only | the older synthetic lookup; leave unset on production |

No agent container mounts the copy or the secrets folder.

## Host setup (staging: `dev`, production: `ec2`)

Production needs the owner's explicit word and the ticket first. Staging is covered for synthetic files.

1. Secrets folder, mode 0700, owned by the user the worker will run as: `<base>/working-files/secrets/` with
   - `registry.json`: the owner's folder register (`core/shared_files/register.py` says what it must hold).
   - `app_key` (0600): the store app's public key.
   - `oauth.json` (0600): written by the consent step below.
   `<base>` is `/opt/minimoi-staging` on staging and `/opt/minimoi` on production. A different folder can be named
   with `MINIMOI_WF_SECRETS` when installing.
2. Consent, read only. The owner runs this on the workstation, opens the address it prints and allows it in the
   browser; the page must list view permissions only. No agent sees the password, and no token is printed.
   ```bash
   MINIMOI_DROPBOX_OAUTH_STORE="$HOME/minimoi-runtime/secrets/working-files-oauth.json" PYTHONPATH=. venv/bin/python scripts/dropbox_oauth_authorize.py --read-only
   ```
   Then send it to the host, encrypted, as one value in Parameter Store (`/minimoi/staging/working_files_consent`
   or `/minimoi/production/working_files_consent`):
   ```bash
   bash scripts/operations/working_files_consent_put.sh dev
   ```
   and on the host, as root, take it into the secrets folder (the old consent stays unless the new one is a
   complete record for the store account the register names):
   ```bash
   bash <base>/scripts/working_files_worker.sh consent dev
   ```
   The host's role must be allowed to read that one parameter. An earlier consent with wider permissions stays
   valid at the store until the owner disconnects the app there; disconnecting also ends this one, so do it before
   a new consent, not after.
3. Install the timer on the host (as root):
   ```bash
   bash scripts/operations/working_files_worker.sh install dev
   ```
4. Mount `<base>/working-files/replica` read-only into the portal and the CoS scheduler, mount `registry.json`
   read-only into both, and set the settings in the table above. Recreate those two services. On production this
   is the compose layer described under "Production" below; on staging it was done by hand.
5. Check:
   ```bash
   bash <base>/scripts/working_files_worker.sh status
   ```
   A healthy pass prints `"ok": true`. The line under it is the filed view's state.

## Production: the compose layer

Production's own compose file names nothing of working files. The mounts and settings are in an opt-in layer,
`docker-compose.working-files.yml`. Both deploy scripts include `/opt/minimoi/docker-compose.working-files.yml` when
that file is on the host, on every later release. Needs the owner's explicit word and the ticket.

1. The release puts the worker script at `/opt/minimoi/scripts/working_files_worker.sh`; it installs no timer.
   Do the host setup above with `ec2`: the secrets folder with the register and the app key, the consent, the timer.
   Wait for a pass with `"ok": true`. Until step 3 no partner can read the copy.
2. The register's `owner` is the name production's tool services carry for the owner. Where Chief of Staff's turns
   carry another name (staging's did), set `MINIMOI_WORKING_VIEW_COS_PRINCIPAL` in `/opt/minimoi/.env` to that name.
   The register file must be readable by the two services' users.
3. Copy `docker-compose.working-files.yml` from the release to `/opt/minimoi/`, set `MINIMOI_WORKING_VIEW=1` in
   `/opt/minimoi/.env`, and release the portal and the CoS scheduler. A missing copy folder or register stops the
   start of those two services; nothing is made by Docker.
4. Check in each of the two containers: the copy is listed and read-only, the register is there. Then ask each
   partner for a document under `initiatives/`; the answer carries its text and the three facts below.

The journal of answered calls is a folder each service already writes: `data/guild/working-files-journal` for the
portal, `cos_reminders/working-files-journal` for the scheduler. The register is a single-file mount: change it in
place, or recreate both services after replacing it.

The quick way back: `MINIMOI_WORKING_VIEW=0` in `/opt/minimoi/.env` and recreate the two services. The full way
back: also remove the layer file and release the two services, then `working_files_worker.sh remove ec2`.

## Workstation setup

Only after the owner approves the first manifest of real folders.

1. Write the manifest (outside this repository) at `~/minimoi-runtime/working-files/manifest.json`:
   ```json
   {"source": "/absolute/path/to/the/planning/folder",
    "destination": "/absolute/path/to/the/store/folder/Apps/MiniMoi Working Files/MiniMoi/planning-studio",
    "folders": ["initiatives/<the approved initiative folder>"],
    "include": ["*.md", "*.txt", "*.docx", "*.pdf"],
    "exclude": []}
   ```
   `include` is optional: with it, only file names that match are published (documents only). Without it,
   every ordinary file in the approved folders is.
2. Count what would be copied, without writing:
   ```bash
   python3 scripts/operations/working_files_publish.py --dry-run
   ```
3. Install the job:
   ```bash
   bash scripts/operations/working_files_publish_install.sh install
   ```
4. If macOS asks whether Python may reach the store's folder, allow it. If the log
   (`~/minimoi-runtime/working-files/publish.log`) shows `ok=False`, read its `reason`.

The publisher never publishes: git data, nested checkouts, links, dot-files, credentials and keys by name, temporary
files, databases, or files over 25 MB. It never deletes in the store. A file removed on the workstation stays in the
store until the owner runs:

```bash
python3 scripts/operations/working_files_publish.py --prune
```

How the publisher decides, and what can stop it:

- **A complete scan or nothing.** If an approved folder is missing, or any folder or file in it cannot be read,
  the run stops with `ok=False` and changes nothing: no copy, no removal, no new marker. `--prune` also needs
  the store folder to be listable; without `--prune` an unlistable store is reported as `store_listed=False`.
- **Changes are found by content.** The publisher keeps its own record of what it last published, by content,
  in `~/minimoi-runtime/working-files/published.json`. A file is skipped without reading only when its size,
  times and file number all match that record. If the record is lost, every file is read and compared once.
- **Online-only store folders on macOS.** The background job cannot replace or read a file the store's client
  has made online-only (`reason=copy failed: PermissionError (EPERM)`). Set the app folder to stay on the disk
  in the store's client, or run the publisher from a terminal.
- **Links.** An approved folder that is a link, or lies behind one, is refused, like links inside it.

## What the partners say

Every answer carries three facts, and the tool's description tells the partner to pass them on:

- when the workstation last published;
- when MiniMoi last checked the store (stale after five minutes without a successful check: "I could not check");
- which commit the filed view is, and how far it is behind the newest planning work on any branch.

A partner never says a file does not exist when the view is stale or was never read.

## Faults

| Sign | Meaning | Do |
|---|---|---|
| `reason=not-configured` | switch, register, consent or copy folder missing | check step 1 and the unit's environment |
| `reason=access-unverified` | the store's account, folder identity or privacy no longer matches the register (for example the folder was shared), or the copy belongs to another owner or folder | stop; find out what changed before anything else |
| `reason=listing-incomplete` | a page, a size or a content hash did not verify | it retries next minute; the old copy stays |
| `reason=refresh-failed` | the store could not be reached | it retries next minute |
| partner says "not a current working file" | the reference is of a replaced revision, or the format is not readable | find it again |
| Operations shows the job red | no good pass in five minutes | `status`, then the host's journal for `minimoi-working-files.service` |

## The way back

```bash
bash scripts/operations/working_files_worker.sh remove dev
```

```bash
bash scripts/operations/working_files_publish_install.sh remove
```

Then unset `MINIMOI_WORKING_VIEW` in the two tool services and recreate them. The partners return to the behaviour
before this change; the filed view is untouched. To end all server access, withdraw the app's consent in the store's
console. The copy on the host and the copies in the store are copies: delete them or keep them on the owner's word.
No original is touched and there is nothing to migrate back.

## The upload route for the workstation's publisher (built, not switched on)

Why it exists: on the owner's workstation the scheduled publish job cannot replace, read or list files in the
store's desktop folder (`copy failed at step 'replace the store copy with the new copy': PermissionError (EPERM)`),
while the same script in a terminal can. With the upload route the publisher sends files to the store over the
store's API and does not touch that folder, so no macOS permission is involved.

What it needs, each the owner's step. Pause the scheduled job first
(`bash scripts/operations/working_files_publish_install.sh remove`) and keep it paused until step 5 has passed, so
the first write cannot come before the dry run.
1. Confirm in the store's app console that the app named in `core/shared_files/register.py` (`ALLOWED_APP`) has
   access type "App folder", and that the store path in step 4 is the staging destination. The app-folder limit
   comes from that setting and from nothing in this code.
2. A consent on the workstation for the publisher alone, in its own file, separate from the host's read-only one:
   ```
   MINIMOI_DROPBOX_OAUTH_STORE="$HOME/minimoi-runtime/secrets/working-files-publish-oauth.json" PYTHONPATH=. venv/bin/python scripts/dropbox_oauth_authorize.py --publish
   ```
   `--publish` asks for two permissions and no others: `files.metadata.read` (list the files and their content
   hashes) and `files.content.write` (upload and remove files). It cannot read file content, account details or
   sharing settings. The host keeps its read-only consent.
3. The app key in its own file, for example `~/minimoi-runtime/secrets/working-files-app-key`. The system Python
   that runs the job cannot read the Keychain entry the other scripts use.
   Both files must be regular files, not links, with mode exactly 0600 (`chmod 600`); the publisher checks both
   before its first request, on a dry run too, and refuses otherwise.
4. In `~/minimoi-runtime/working-files/manifest.json`, replace `destination` with
   `"upload": {"consent": "<file from 2>", "app_key_file": "<file from 3>", "path": "/MiniMoi/planning-studio"}`.
   A manifest with both is refused.
5. Dry run from a terminal, with the script from the reviewed checkout and the job still unloaded:
   ```
   /usr/bin/python3 <reviewed checkout>/scripts/operations/working_files_publish.py --manifest ~/minimoi-runtime/working-files/manifest.json --dry-run
   ```
   Do not use the copy under `~/minimoi-runtime/working-files/` for this: the installer refreshes that copy only
   when it starts the job, so it may be an older script without this route or its corrections.
   A dry run uploads and removes nothing, but it does renew the consent file on the workstation when the consent
   is due. Then one real run the same way, then install the job again from the reviewed checkout
   (`bash scripts/operations/working_files_publish_install.sh install`), which copies the script and starts it.

How it decides: the whole source is scanned and every file's content identified first, both private files are
checked, then the store is listed; if any of that fails, nothing is changed. A listing page or file entry that is
not in the expected shape stops the run, a content hash that is not 64 hex digits included. The store counts as
empty only when it answers that the store path itself does not exist, in its structured error and exactly so; any
other refusal of the listing stops the run. A consent renewal whose answer lacks a text token or a lifetime of at
least a minute leaves the consent file untouched and nothing is asked of the store. Every upload, the marker
included, counts only when the store answers with the hash of the bytes sent, so a run reports success only with
the new marker confirmed. A file is uploaded only when the store's own content hash differs from the source's,
so quick same-size edits are seen and no record on the workstation is needed. The marker is uploaded last and
signals a complete run; files uploaded before a later failure stay in the store and the next run carries on.

Removal: only with `--prune`, and only inside the approved folders. A file elsewhere under the same store path, a
folder with a similar name, and a folder taken off the manifest are never compared and never removed.

Requests go to the store's two API hosts only; a redirect is refused and no second request is made. A failure
reads `upload failed at step '<step>': HTTP <code> <reason>`, where the reason is one of a fixed list or `other`;
the store's own error text is never copied, because it can quote a path. One file per call, at most 25 MB.

To go back: put `destination` back in the manifest and remove `upload`.
