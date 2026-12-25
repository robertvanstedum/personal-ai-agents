# Slice 1: fault to notification, local

A scripted fleet reports an overheat; one case is assigned to a supervisor, who is told once by an emulated text. She acknowledges, or the case escalates to the alternate and then the duty manager. When the fault clears, those told hear so, and the case closes by itself after a quiet interval. A fault that returns quickly reopens the same case with one combined message; one that chatters or stands raises a single work order. Duplicates and 300 repeats change nothing, guard rails cap what a demo can do (a held alarm still raises its work order, and a summary text lists what was held: `ms status` prints the list), and the whole trail is readable on one HTML page.

Invented names and synthetic data only. Everything runs on loopback, in the dedicated `machine-signals` Colima profile. No real messages leave the machine.

## Run

From the project folder (one level up):

```bash
make slice1-up        # VM, Kafka 3.9.1, PostgreSQL 16; waits until both answer
make slice1-test      # all 33 scenarios against their expected ledgers (realistic profile, virtual clock); evidence in evidence/slice1
make slice1-probes    # Codex's independent probes (D-27), 15 of them; each resets the lab
make slice1-realtime  # T-21: the demo profile on the real clock, three scenarios, about 5 minutes
make slice1-latency   # T-01: 1,000 critical reports at 5 per second, real speed, about 200 seconds
make ms ARGS="begin"  # manual mode: clean start (add --profile realistic for the guide's minutes; the default is the demo profile, D-28), then emit / acknowledge / assign / complete-work-order / advance / resend / trail / status
make slice1-down
```

First time only, if `.venv` is missing: `make slice1-venv`.

## Shape

| Piece | File | What it does |
|---|---|---|
| Gateway | `ms/gateway.py` | Validates, checks the device may speak for the machine, stores to Kafka, then acknowledges |
| Evaluator | `ms/evaluator.py` | One PostgreSQL transaction per event: event, condition, case, timers, intent, outbox, progress. Kafka offset committed after |
| Timers | `ms/timers.py` | Virtual clock (or the real one for T-21); each step rechecks the case before it acts; escalation, automatic close, standing alarm, message summary |
| Commands | `ms/commands.py` | Acknowledge, assign, complete a work order. A command id belongs to one exact request; a different request under the same id is refused |
| Relay and notifier | `ms/relay.py`, `ms/notifier.py` | Outbox to an outbound topic; the attempt is stored before the send |
| Provider | `ms/provider.py` | Emulated; accepts everything; keeps its own ledger in its own schema |
| Runner | `ms/runner.py`, `scenarios/` | Scripts, a fixed seed and roster, expected ledgers in `expected/` written before the code |
| Case trail | `ms/trailpage.py` | One static HTML page per run |
| Expected results | `tools/gen_expected.py` | Writes every scenario and its expected ledger as plain data; never imports the application |
| Probes | `tests/codex_probes.py` | Codex's fifteen independent probes from the Step 6 retest, adopted under D-27. They are no longer unseen by the builder, so each retest needs fresh ones |
| Real-time run | `ms/realtime.py`, `scenarios_realtime/` | T-21: outcomes equal the virtual-clock scenario with times masked; the demo profile's gaps are measured |

Settings are in `policy.toml`; their names match PRD v0.4 section 8. One switch, `policy_profile`, chooses `demo` (default: artificial short times) or `realistic`; the guard rails are in `[limits]`. The fleet, roster and illustrative fault codes are in `fleet.toml`.

## What is not here

Provider rejection and second channel, uncertain delivery, leases and fencing, outbound priority split, quarantine, platform alarm, flood control, crash barriers, clock-skew cases, the Unknown condition, offline upload, Overdue follow-up, database restore, any HTTP API. Those are slices 2 and 3.

## Honest limits

- The expected ledgers were written by the same author as the code, from the stories, before the code existed (own commit, ahead of the code). CR-01 asks for independent expected results for the new stories; none have been supplied, so those are builder-written and unreviewed.
- The emulator caps are checked as launch inputs only. Slice 1 has no running emulator, so nothing here proves a live run stops at 15 minutes.
- A message is claimed (attempt stored), handed off (provider call made) and recorded. Until the hand-off it can be withdrawn; after it, never. Concurrent commands and several notifiers are not exercised.
- Three guards are defence in depth and no scenario exercises them alone, because the timer is cancelled first: the close-check recheck, the escalation recheck and the evaluator's return comparison at exactly the quiet interval.
- T-01 lifts three guard rails (fleet size, open cases, messages per recipient) for that benchmark only, and says so in its result.
- Fault codes (110/0 coolant, 100/1 oil pressure) are illustrative and have not been checked against the licensed J1939 standard.
- Latency numbers come from one process on one machine; they say the path is not slow, not what production will do.
- In the real-speed run the three stages run as threads of one process.
