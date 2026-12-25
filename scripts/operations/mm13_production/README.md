```
Initiative:   INIT-2026-0026 MiniMoi 1.3
Serves:       specs/mm13-path2.md, section 19
Purpose:      How an operator prepares a production host for release 1.3, checks it, and goes back
Departs:      Kept beside the script and not in docs/runbooks, which is protected
Supersedes:   None
Status:       draft   Claude Code builder   24 December 2026
```

# Production setup for 1.3

`setup.py` does what the release itself does not do: the database, the login for work threads, the portal's seats file, and the
switches. Each change needs the owner's word. `check` and `rehearse` do not change the live database.

## What it needs

- Run it as root on the production host (`sudo`). Python 3.9 or later; nothing to install.
- It must reach the host **before** the release. No workflow brings it. On a workstation, in a clean checkout of the release commit:

  ```
  python3 scripts/operations/mm13_production/setup.py bundle /path/of/your/choice/mm13-setup.tgz
  sha256sum /path/of/your/choice/mm13-setup.tgz
  ```

  Bring the file to the host by the usual operator route, compare the digest, and unpack it in a new folder that only root can write
  (for example `/opt/minimoi/mm13-setup`). The bundle names its commit and a digest of each file. A changed file is refused.
- Free disk: about three times the size of the database during `rehearse`.

Below, `setup` stands for `sudo python3 /opt/minimoi/mm13-setup/scripts/operations/mm13_production/setup.py`, and `setup-approved` for the
same with the approval: `sudo MM13_SETUP_APPROVED=1 python3 ...`.

## Release with work threads off (recommended first)

| | Do | Expect |
|---|---|---|
| 1 | `setup check --without-threads` | `pause-both` is missing. Nothing says WRONG |
| 2 | `setup rehearse` | `rehearsal passed`. It shows how long each step takes on this data |
| 3 | `setup-approved apply pause-both` | `done`. The portal that runs keeps working |
| 4 | Release the portal | |
| 5 | `setup-approved apply pause-new`, at once | `done` |
| 6 | `setup check --without-threads` | Ready. "The agents' notes" stays missing until Master Craftsman's own release |

**Between 4 and 5** the new portal works, except for one case: if one chat is paused after a failed turn and a turn in another chat also
fails, the second pause can't be written. So don't leave time between them.

## Turn work threads on

Only with the 1.3 portal running.

| | Do | Expect |
|---|---|---|
| 1 | `setup-approved apply threads secret login seats` | Four times `done`. Nothing the portal uses has changed yet |
| 2 | `setup check` | Only the four switches are missing |
| 3 | `setup-approved apply switch` | It names the kept copy of `.env` |
| 4 | Recreate the portal, by the usual route for the portal alone | It reads `.env` only then |
| 5 | `setup check` | Ready |

`apply switch` is refused while anything it needs is missing: with the switch on and no login, every ask to an agent is refused.

## Go back

| What | Command | What "back" means |
|---|---|---|
| Work threads off | `setup-approved back switch`, then recreate the portal | Nothing is lost. The record stays. **This is the normal way back** |
| `pause-new` | `setup-approved back pause-new` | **Always before an older portal starts.** Of several paused chats of the owner, the oldest stays paused; the script says how many others are no longer paused |
| `pause-both` | leave it, or `back pause-both` once the older portal runs | The table as it was. No pause is lost |
| `seats`, `login`, `secret` | `setup-approved back login seats secret` | The file, the login and its password are gone. Applying them again makes a new password |
| `threads` | `setup-approved back threads login` | Only while the record is empty. **Once it holds a thread, it is refused.** Leave it: the older portal does not look at it |
| `joined-lines` | `setup-approved back joined-lines` | Only while no line was answered that way. Otherwise leave it: both portals work with it |

**To return to the earlier portal:** `back switch` (if it was on), `back pause-new`, then start the earlier portal.

**Restoring the database copy** is the last resort. It is the only way to remove a record that holds work, and **everything written since the
copy is lost, in every service**. Each `apply` and `back` with a database step first writes a full copy to
`/opt/minimoi/backups/mm13-setup-<time>.dump`. Remove those copies when the release is accepted: they hold all of production's data.

## What it does

The order is fixed, whatever order is typed.

| Step | What | Files |
|---|---|---|
| `pause-both` | The pause table works for both portals | `012_pause_per_chat_before.sql` |
| `joined-lines` | Optional. Lines held during a reply may be answered together | `015_joined_lines.sql` |
| `threads` | The work-thread record, in one transaction | `threads.sql`, then `threads_step2.sql` to `threads_step18.sql` |
| `secret` | A new random password in `/opt/minimoi/work-threads.env`, setting `MINIMOI_WORK_THREADS_DB_PASSWORD` | |
| `login` | `coordwork_lead`: 20 connections at most, no table, only the functions the portal calls | |
| `seats` | `/opt/minimoi/mc/portal/handoff-work.json`, from `seats.production.json` | |
| `pause-new` | One pause per chat | `012_pause_per_chat.sql` |
| `switch` | `MINIMOI_WORK_THREADS`, `MINIMOI_HANDOFF_WORK_CONFIG`, `MINIMOI_THREAD_DELEGATION`, `MINIMOI_THREAD_DELEGATION_SINCE` in `.env` | |

- **Never applied:** 011, 013, 014 and `chat_pair_trial`, a staging trial. 011 makes the database refuse production's portal. A database
  that holds any part of the trial is refused. 024 is not applied either: 1.3 on production
  does not grant the tool that needs it. It is in the list of `mc_prod_db_migrate.sh`, so it arrives if an operator runs that script.
- **The password has its own file** because every service on the host reads `.env`. It is not printed and never sent to the database: the
  script sends PostgreSQL's own check value for it.
- **What was done** stands in the table `minimoi_setup.step_log`. It stays when steps are taken back.

## Who takes part

`seats.production.json` says it. To change it, change that file, commit, and bring a new bundle.

| | | Why |
|---|---|---|
| Owner, Master Craftsman | available | Every ask goes from them |
| Claude Code | available | Its connection serves production |
| Codex | **not available** | Its seat is held. An ask to it is refused at once and nothing is sent. Asks to Claude Code are not affected |
| Grok | **not available** | No Grok connection serves production. An ask would wait for ever |
| Merge runner | **not available** | Merging from a thread is not in this release's plan |

**When Codex comes back:** set `available` to true and take out `why`, then `back switch`, `back seats`, `apply login seats switch`, and
recreate the portal.

Work threads use one of the four seats the portal's file must have: `lead`. The other three belong to an older route that stays off, so they
point to an address that does not exist.

## What `check` says

Exit 0: ready. 1: something is missing. 2: **something is wrong**, and the line says what. It prints names of settings, never values, and
looks in `.env` and in every running container.

It is wrong when any of these is on: work from a thread, named next steps, escalations to the phone, the staging trials, or a policy that lets
Master Craftsman read threads, ask in his own words or raise escalations. One session per thread is an option of the connection on the
Mac; it can't be seen from the host.
