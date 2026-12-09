# The Mac's Vault jobs (#848)

One command installs them, one checks them, one undoes the last install. The code is `scripts/vault/mac_install.py`.

| Job | When (the Mac's clock) | What it does |
|---|---|---|
| capture (`memory-watch`) | 00:15 | Files new conversations in the Vault |
| index (`memory-index`) | 02:30 | Updates the Mac's search index |
| backup (`vault-backup`) | 04:30 | Encrypted backup |
| sync (`vault-sync`) | every 2 hours | Sends new records to production |
| mc_pull, cos_pull | every 2 hours | Fetch Master Craftsman's and Chief of Staff's conversations from production |
| canary (`canary-emit`) | Sundays 12:00 | Writes the test record that production's Monday check looks for |
| ask (`vault-ask`) | always on | Answers local questions |
| watchdog (`jobs-watchdog`) | 09:00 | Tells the owner on Telegram when a Mac job failed or did not run |

**One at a time.** `sync`, `mc_pull` and `cos_pull` share a lock and often start together, after a login, a wake or an `apply`. Each waits up to 10 minutes for its turn. Only then does it log `busy` and try again two hours later. Before 8 December 2026 they did not wait, and 81 of 272 Chief of Staff pulls were skipped. The time is `WAIT_S` in `core/memory_sync/batch_lock.py`.

## The command

Run it in the checkout. The checkout's branch does not matter: it uses the merged code in `origin/main` and leaves the checkout as it is.

```bash
cd ~/Projects/personal-ai-agents && git fetch -q origin main && git show origin/main:scripts/vault/mac_install.sh | bash -s -- plan
```

Change the last word:
- `plan` shows what would change and what is missing. It changes nothing.
- `apply` installs or updates every job from that one commit, then checks them. If any job does not load, it puts all of them back.
- `verify` checks that every job it installed is loaded and unchanged, and lists every watched job whose last run was not healthy. It fails if a job was changed, is not loaded, failed or missed its run; a job that is only late or has a warning is listed. It changes nothing.
- `undo` puts the jobs back as they were before the last `apply`. Each `undo` goes back one more.

`apply` and `undo` refuse to start while a Vault job is running. Try again a few minutes later. The Ask service always runs, so it is restarted; that takes a few seconds. A job you had switched off shows as `turn on` in `plan`.

**When to run `apply`:** after a merge that changes the Vault's code or a Mac job. Nothing on the Mac updates by itself.

## The first time on the current Mac

Two jobs were installed another way, and `apply` stops until it is told what to do with them:
- **backup** writes to the external drive, with a script outside this repository: keep it.
- **watchdog** runs through a wrapper that only supplied its own job list: replace it. The list now comes from the repository.

```bash
cd ~/Projects/personal-ai-agents && git fetch -q origin main && git show origin/main:scripts/vault/mac_install.sh | bash -s -- apply --keep backup --replace watchdog
```

The settings are copied from the installed jobs to `~/minimoi-runtime/vault-mac/profile.json`, and the choice to keep the backup is remembered. From then on, `apply` needs no options. Keep the older folders in `~/minimoi-runtime`: the backup still runs from one, and `undo` needs them.

## A new Mac

The complete installer is issue 540 and is not built. This command does the jobs. Before it, the Mac needs:

1. **The checkout** with a Python environment at `venv` that has `requirements-vault.txt` installed, `age`, the AWS command line, and Ollama with `nomic-embed-text`. The index job refuses any other version of that model.
2. **The profile.** Copy `config/vault_runtime.example.json` to `~/minimoi-runtime/vault-mac/profile.json` and fill it in, or use the copy kept in the private planning repository (`operations/OPS-2026-12-08-mac-vault-setup`). It holds paths and names, never a key. The optional settings are explained at the top of `scripts/vault/runtime_install.py`.
3. **Two secrets in the Keychain,** typed by the owner: the Vault's AWS keys (`scripts/vault/aws_keychain_credentials.py` names the two entries) and the identity named by `mc_pull_identity` and `cos_pull_identity`.
4. **The Vault itself,** restored from the encrypted backup. `apply` refuses an empty Vault, because the jobs would carry on from it. A restore needs the backup's private key, so a copy of that key must exist somewhere other than the old Mac.
5. **The old Mac stopped.** Two Macs must not sync the same Vault: run `launchctl bootout gui/$(id -u)/com.vanstedum.minimoi-vault-sync` there first, and the same for `vault-mc-pull` and `vault-cos-pull`.

Then `plan`, `apply`, and each source's approval (`moi approve-source`). The external-drive backup is not part of this: a new Mac gets the repository's own backup job, which writes to the Vault's storage in AWS.

## The watchdog's list

It is the repository's list (`config/scheduled_jobs.json`). A Mac job that belongs to another tool and has never run on this Mac is left out, so it raises no false alarm. Once a job has been on the list it stays, even if it goes quiet.
