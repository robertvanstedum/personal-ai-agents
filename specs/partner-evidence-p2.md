```
Initiative:   INIT-2026-0038 MiniMoi product · Pillar 2
Serves:       PLAN.md v1.0 · Institutional learning v0.2 · judgment v1.2
Purpose:      Let another reader check what a transcript records and what a partner could have known.
Departs:      A shared publication date no longer establishes arrival for two recipients.
Supersedes:   Historical evidence handling in v1.0 for new runs. Existing reports are left intact.
Status:       Detailed build specification v1.3.1 · Codex · 29 December 2026 · local candidate
```

# How much of an earlier decision can we reconstruct?

The owner should be able to ask why a partner recommended a course of action, what else it considered and which facts it had at the time. This build verifies part of that evidence. A message recorded by the platform can establish the wording in a transcript. It cannot establish that the model received that wording, used a tool, understood a decision or took an action.

## Checking the first exchange from the files

An authorised reader checks permission to use the material now, then supplies the private practice directory, role, cutoff with time zone, private reference file and retained edition. Work locally. Keep the output with the reviewer. The learner sees only its separate approved sheet. The edition path is supplied explicitly. The program never follows a path in the reference file.

```sh
python3 partner-learning-v1.3.1.pyz "$RUN" opening "$ROLE" "$CUTOFF" "$REFERENCE" "$EDITION"
python3 partner-learning-v1.3.1.pyz "$RUN" opening "$ROLE" "$CUTOFF" "$REFERENCE" "$EDITION" --source "$EXPORT" --include-reply
```

The reference is keyed by role. Each entry supplies the exact edition digest, the source digest recorded in the edition, the ordered input row numbers and text digests, and the first reply's row, timestamp and text digest. By default the program uses the retained edition alone. The optional source check compares the exact bytes of the on-record MiniMoi export. This cannot establish that the export contains every part of the original runtime. A match establishes consistency with the supplied reference. Keep the reference under independent control. It is neither signed nor proof of consent.

The check is deliberately narrow. It accepts the retained session format used by this exercise. It refuses reported redactions, omissions, malformed input, the wrong provider, a changed edition, changed row text, an unexpected speaker, a different turn for CoS, a gap in MC's sequence, a backwards timestamp and a changed learner sheet. MC's platform messages must stay in order. The opening starts at the first owner row and ends at the first answer. It compares the reconstructed exercise byte for byte with the sheet in the private run. The command checks the whole opening even when asked to display an earlier point. This is retrospective verification.

### Which time did the evidence reach the record?

The retained edition drops fractions of a second. Without a source file the command excludes the second containing the cutoff because a message in that second could still be in the future. With a matched source export, a row is eligible beginning at its exact recorded timestamp. Provide a date and time separated by T, seconds, up to six fractional digits and Z or a signed hour and minute offset. Greater precision is refused. The answer still requires an explicit request.

The optional `--source` check is for these on-record text formats only. It hashes the entire export and checks its identifier. For MC it compares note numbers, speakers, text and times in order. Legacy, alternate scope and voice formats are unsupported. For CoS it requires a personal, on-record conversation and a pending event followed by an answered event with the same turn, sequence, owner text and creation time. A pending event alone cannot establish an answer. Both paths reject a timestamp that disagrees with the retained second or reverses order. Failures do not fall back silently. Supply only material whose current permitted use has been checked.

The output lists only row numbers, source categories, times and text digests within the cutoff. It omits the response by default, even when both sides have the same timestamp. A reviewer can include the reply at or after its recorded time. No answer text, later filenames, model answer or subsequent exchange appears. Digests and timings can themselves be identifying. Keep them private.

## Comparing what two partners could have known

The existing `reconcile` command works from separately supplied, permitted evidence. A person still chooses the rows, their meaning and the lineage. The opening check does not turn transcript statements into verified facts or feed them automatically into this command.

- Keep each claim specific. Use a separate identifier for a statement, delivery, read, decision or effect. The field `scope` defaults to `statement`. Combining scopes for one claim stops the comparison. A receipt cannot establish agreement or authority.
- For a single recipient, `available_at` may be one timestamp. For multiple recipients supply a mapping from each role to its own arrival timestamp. Unknown or missing arrivals remain out. A single time for both is refused. If supplied, `recorded_at` cannot be later than arrival. All times require a time zone.
- An entry must allow evaluation, include the role and have arrived by the cutoff. The field `material` defaults to `work`. Explicit `book`, `assessment` and `tutor` entries stay out. Use neutral source identifiers. The program cannot recognise hints hidden in free text or repair incorrect labels.
- `distinct_originals` counts different source, revision and value combinations. It is a count of versions. `declared_origins` counts different direct origin identifiers the operator has checked and marked with `origin_verified` set to true. Several versions can share one origin. Unknown lineage adds zero. See `unattributed_direct_rows` for the unresolved entries. Conflicting origins for one source or contradictory extractions of the same claim from the same revision stop the run.
- A copy alone is reported only. A conflicting copy is flagged when direct evidence exists. Conflicting direct versions remain contested. No number of summaries adds independent support. The saved view digest covers only the admitted view. A change to excluded rows cannot alter that digest.

A direct record of what someone said establishes that statement alone. Separate evidence is required for the underlying claim. The program never selects the winning account, initiates a write on a partner's behalf or changes permissions.

## Acceptance and outstanding evidence

The private K01 check reproduced each learner sheet. Before the respective answers one role has an owner row and the other has an owner row followed by three platform messages. At a cutoff between the opening timestamps only the earlier opening appears. Including the response adds exactly one row per role at the corresponding export time. The source comparison matched all seven texts through the two initial replies. The retained seconds are about nine seconds apart for the two opening messages. The check establishes when the records say the messages appeared. Neither the role instructions nor the raw tool results can be established from those rows.

An independent reader still needs to check existing host records for the served model and rules, what was actually supplied, tool calls and exact results including denials, and delivery. If that record is sufficient, no extra capture is needed. Otherwise limit any separately authorised capture to missing facts that cannot be recovered later. The offline tool makes no host changes.
