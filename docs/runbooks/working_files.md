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
   read-only into both, and set the settings in the table above. Recreate those two services.
5. Check:
   ```bash
   bash <base>/scripts/working_files_worker.sh status
   ```
   A healthy pass prints `"ok": true`. The line under it is the filed view's state.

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

What it needs, each the owner's step:
1. A consent on the workstation that may write, in its own file, separate from the host's read-only consent:
   ```
   MINIMOI_DROPBOX_OAUTH_STORE="$HOME/minimoi-runtime/secrets/working-files-publish-oauth.json" PYTHONPATH=. venv/bin/python scripts/dropbox_oauth_authorize.py
   ```
   The store's app is limited to its own app folder, so this consent can write there and nowhere else in the
   owner's store. The host keeps its read-only consent.
2. The app key in a file only the owner can read (`chmod 600`), for example
   `~/minimoi-runtime/secrets/working-files-app-key`. The system Python that runs the job cannot read the Keychain
   entry the other scripts use.
3. In `~/minimoi-runtime/working-files/manifest.json`, replace `destination` with
   `"upload": {"consent": "<file from 1>", "app_key_file": "<file from 2>", "path": "/MiniMoi/planning-studio"}`.
   A manifest with both is refused.
4. Dry run from a terminal, then the installed job as before:
   `/usr/bin/python3 ~/minimoi-runtime/working-files/working_files_publish.py --dry-run`

How it decides: the whole source is scanned and every file's content identified first, then the store is listed; if
either fails, nothing is changed. A file is uploaded only when the store's own content hash differs from the
source's, so quick same-size edits are seen and no record on the workstation is needed. Removal only with
`--prune`. The marker is uploaded last. A failure reads `upload failed at step '<step>': HTTP <code> <reason>`, no
path. One file per call, at most 25 MB (the publisher's existing limit).

To go back: put `destination` back in the manifest and remove `upload`.
