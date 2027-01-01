# How the cube holds

What protects the shared record, the partners and the actions taken in the owner's name: how each protection works, the test
that attacks it, and what it does not cover. INIT-2026-0038, Pillar 2, Phase 1. Written 31 December 2026.

Status: built and tested on throwaway databases. What runs on staging, and which switches are on, is in the handoff of the
day. Production switches everything on with the release of 1 January 2027 (`docker-compose.prod.yml`), except writer keys;
the stop file and the witness follow as soon as their files are made there.

## The rules underneath

1. **Unknown is said, never silence.** A check that could not be made is "cannot say". It is never "well" or "nothing waiting".
2. **When in doubt, closed.** A stop file, a witness file or a history that cannot be understood bars new work and new actions.
3. **Nothing is overwritten.** What comes in twice with different content is kept as a conflict, and the first stays.
4. **A partner's view is made for that partner.** What they may not see is not counted, named or hinted at.
5. **Running work is never killed on a guess.** Doubt bars what is new. Only a stop that can be read ends what runs.

## Each protection

| Threat | What happens | Attacked by |
|---|---|---|
| A role that may only withdraw access tries to rewrite the record of it | The mark is made for it by the database; it can neither write nor delete one | `tests/cube/test_probes.py` |
| A database is restored from a backup, and access withdrawn since then works again | Every change of access is numbered and sealed to the one before, and copied to a file outside the database, the witness. A database without the witness's last change, or with another seal, stays closed: no partner reads from it and no approved action goes out | `tests/cube/test_restore.py` (a real dump and restore), `tests/cube/test_probes.py` |
| The lost withdrawals must be put back | `scripts/operations/access_witness.py replay` makes them again in one transaction and proves the result by the seal, or changes nothing | same |
| An entry that was hidden or deleted comes back through the sync | It gets the readers it was last given | same |
| The witness file is missing, damaged, or changed in the middle | Closed. A database that is behind can never overwrite it | same |
| Queued work during the closed state | It waits in the queue and goes out when the state is confirmed. Running work is not killed; its lease is not renewed | `tests/mc_delegation_dispatcher/test_dispatcher_v2_postgres.py` |
| Everything must stop now | One file on the host stops the installation, one agent or one piece of work, with the database down too. A missing or unreadable file stops everything new | `tests/cube/test_stop.py` |
| A partner reaches for an entry hidden from them | Eleven ways in were tried: search, numbers, links, lists, the owner's own words, the picture on each turn. None shows it, and "not allowed" looks the same as "not there" | `tests/cube/test_probes.py` |
| Text in an entry pretends to be the platform or the owner | It is quoted on one line between marks it cannot write. Characters nobody sees, or that reverse the text, are removed; in an opened original each is shown as � | `tests/cube/test_probes.py` |
| The same note, exchange or file comes again saying something else | The first stays, and what differs is on record | `tests/cube/test_probes.py`, `tests/cube/test_judgments.py` |
| A writer claims to be someone else | With writer keys on, an entry carries a seal that is checked. Off today: the writer is shown as not proved | `tests/caller_identity` |
| A backup is damaged or incomplete | The database piece's digest and size are in the job's status, to compare before a restore. Any volume that is missing fails the night, except the running database's own folder when its dump of the same night was kept; the status then says so | `tests/staging/test_backup_staging.py` |
| The host's own job report stops arriving, and old news passes for health | A report older than three hours does not count as heard from, and the status says so. A report from another host does not stand in for it | `tests/occurrences/test_producers.py` |
| A private chat leaves a second copy | The turn record keeps no words of what a tool was asked or answered, and nothing at all of a private chat | `tests/cube/test_turns.py` |
| A hand-over file holds words its reader may not see, or the right to read those files is withdrawn | Only partners who hold read on the planning files get its entries; a withdrawn read ends here within about a minute and is numbered like every other withdrawal. An entry is a dated claim, never an approval. Gap: until that minute has passed the entry is still found | `tests/cube/test_handoffs.py` |
| An agent claims a request was accepted, or promises an impossible date | Only the party that owes it can accept, in one fixed first line; the first acceptance stands, and a date that does not exist is dropped without stopping the check | `tests/cube/test_obligations_and_status.py`, `tests/agent_requests/test_ledger.py` |
| Withdrawals made at the same moment, or a cut while the witness is written | No number is skipped, and the last good file stays | `tests/cube/test_probes.py` |

## Switching on the stop and the witness

On staging, `scripts/staging/cube_guards.sh prepare` makes both files and a stop command for the host. It can be run again and
never replaces a file that is there. Then the portal is swapped first and Chief of Staff's scheduler after it, with what
`cube_guards.sh options NAME` prints. Both read the stop file and cannot write it. Only the portal can write the witness.

- To stop everything: `sudo /opt/minimoi-staging/cube-tools/stop set installation --by owner`. To lift it: the same with `lift`.
- To see both: `sudo scripts/staging/cube_guards.sh check`.

## After a restore

1. Do not delete or recreate the witness. That is the one thing that opens a database which should stay closed.
2. Compare the backup's digest and size with the backup job's status.
3. Restore. The partners now say that the record could not be read, and approved actions wait.
4. `access_witness.py check` says why it is closed.
5. `access_witness.py replay` puts the lost withdrawals back. If it refuses, the histories differ and a person looks at both.
6. `access_witness.py check` again: open. What was asked or answered after the backup shows as missed work.

## The drill

`scripts/staging/restore_drill.sh <image>` does all of the above on a copy of the host's own database: it dumps it, withdraws
access after the backup, restores the backup, and checks that nothing opens until the withdrawals are back. The live database
is only read. Each step prints HOLDS or FAILED with its time. Run it after a change to the record or its migrations, and
before a release to production.

## What it does not cover

These are open and known. The first two have a test that fails on the day they are closed, so this page is corrected with it.

- **The whole host is put back from one night.** The database and the witness are then equally old and agree. Only a copy of
  the witness kept off the host shows it. That needs storage access the staging role does not have: the owner's decision.
- **Someone who can write files on the host** can shorten the witness, or lift a stop. The seals show damage and mistakes. They
  do not stop an administrator.
- **The last minute.** The witness is renewed about once a minute. A withdrawal made just before a loss can be missing from it.
- **An opened original keeps its own line breaks.** It is marked as data, not instructions, and grants nothing. A model could
  still be misled by it, which is why an action needs its own approval and never a text's word.
- **The task service has a database of its own.** Its approvals and effects are not under this witness.
- **Writer keys, the witness and the stop file are off until they are set on a host.** Then nothing is asked and nothing changes.
- **The delegation service runs from its own bundle on the host.** It asks the stop file only once its bundle holds this code
  and its own setting names the file. `cube_guards.sh` does not do that, so until then a stop does not reach delegated jobs.
- **A witness with no change in it yet cannot show a loss.** It starts to protect with the first withdrawal it copies.
- **Outside monitoring is not built.** If the whole host is down, nothing here can say so.
