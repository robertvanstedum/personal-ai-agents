# The cube, Phase 1: what was built

INIT-2026-0038, Pillar 2. This is the build specification of what exists in the code. The design is the planning document
Architecture: Intelligent Partnership v0.3; the interfaces are CONTRACTS_P2_CUBE. It grows as each slice lands.
Nothing here is switched on on any host.

## Slice 1 · Who wrote it

**Why.** The Mac's sync is one authenticated caller that carries items several sessions wrote. Its token says who
delivered an item. The author was whatever the item said.

**What.** A writer signs an item with its own Ed25519 key as it writes it. A host holds public keys only and checks the
signature as the item enters the record.

| Part | Where |
|---|---|
| Sign, check, public-key registry | `core/caller_identity/seals.py` |
| What is signed for a note | `core/caller_identity/items.py`: its words, id, time, author, who said it, purpose, topic, reference, what it replaces |
| Where keys are found | `core/caller_identity/keys.py`: `MINIMOI_CALLER_KEYS_FILE` (public), `MINIMOI_CALLER_KEY_<CALLER>` or the Mac's Keychain (private). `MINIMOI_CALLER` says which caller a session is: the Keychain is asked for that one only |
| Signing a note | `scripts/mc_notes.py add`. A note that should be signed and cannot be is still written, unsigned, and stderr says why |
| Signing an ask or a reply | `core/agent_requests/ledger.py` `_sealed`: its words, ids, time, author, recipient, kind, work thread |
| Carrying it | `scripts/mc_host/supervision_sync.py`, only with `MINIMOI_SUPERVISION_SEALS=1` and whole exchanges |
| Checking | `core/occurrences/told.py` `note_judge` and `exchange_judge`; `Occurrences.ingest_notes` and `ingest_exchanges` |
| Kept beside the record | `core/occurrences/sql/002_callers.sql`: `guild.occurrence_callers`, `guild.intake_refused` |
| Making a key | `scripts/operations/caller_keys.py` |

| Answer | Meaning |
|---|---|
| verified | Signed by the caller the item names as author |
| relayed | Signed by another known caller, which vouches for delivery only |
| claimed | Not signed. The author is what the item says |
| refused | Signed wrongly, by a caller that may not write this source, or unsigned after that author's `sealed_from`. Not taken in; counted in `guild.intake_refused`, without its words |

**Switching on, in this order.** 1. Apply migration 002. 2. Make a key per writer. 3. Put the public-key file on the host
and set `MINIMOI_CALLER_KEYS_FILE` for the portal and Chief of Staff's scheduler. 4. On the Mac set it, with
`MINIMOI_CALLER`, in each tool's own configuration. 5. Tell the sync to carry seals, after the host runs this code: an
older door refuses the whole report. 6. When
`guild.occurrence_callers` shows a writer verified, add its `sealed_from`. Off: unset the setting.
With the setting on and the file unusable, or 002 missing, notes wait and nothing is taken in unchecked.

**Chief of Staff's writes.** `POST /event` was the one write route with no caller identity. It now takes only Guild's
Design/Dev agent, signed with its own key (`COS_EVENT_ASSERTION_KEY_FILE`, on both sides, with `COS_OWNER_ASSERTION_ENV`).
With no key it is closed and that agent writes its notice to the agenda file. `POST /chat` already needed a signature.

**Limits.**
- Sessions under one account on one workstation can read each other's keys: attribution, not isolation.
- An unsigned item dated before `sealed_from` is a claim, so a backdated forgery shows as unchecked, never as verified.
- `said_by` is signed by the writer; it is still the writer's word for what someone said.
- Signing needs the `cryptography` package in the Python that runs `scripts/mc_notes.py`.
- The partners are not yet shown the answer. That belongs to `where` and `read` (slice 3).
