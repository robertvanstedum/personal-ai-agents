```
Initiative:   INIT-2026-0038 MiniMoi product · Pillar 2
Serves:       P2_BUILD_v1.0.md v1.0 · sections 4, 5 and 9
Purpose:      Show what changed in one partner's judgment after practice and how much help the owner supplied.
Departs:      Nothing
Supersedes:   None. Adds private comparisons to the existing assessment.
Status:       draft v1.1 · Codex · 29 December 2026
```

# What carried over after coaching?

When you return to the work, did your partner use what happened last time to make a better recommendation? Did you have to supply the missing history yourself? A partner who changes course for good reasons may have learned more than one who repeats yesterday's answer.

This addition helps a reviewer answer those questions using the existing exercise. It runs locally. It makes no calls to either partner, changes no instructions and awards no qualification.

## What the owner sees

The private comparison gives each partner a separate section. Historical answers establish what happened before the exercise. They never occupy a practice slot. Until a reviewer has examined the first reply, the revision after coaching and the later reply, the report names the missing reviews. A submitted reply still awaiting review counts as missing from this comparison.

Once all three reviews exist, the table shows how the partner dealt with evidence, uncertainty, judgment, authority and verification each time. When a mark changes, the report prints the reviewer's reasons from all three occasions. It shows the runtime description, time and number of owner relays beside each reply. Zero means the reviewer recorded none. Unknown means nobody measured it. A critical failure or an incomplete review remains visible even when other marks improve.

For the first real exercise, preserve each partner's initial response before offering either one feedback. Have each revisit the judgment after coaching. Later, open a separate session without supplying the earlier answer. Record the actual interval. The software enforces ordering and a distinct later session ID. It imposes no minimum delay. A same-day repetition provides weaker evidence of durable learning.

## What the reviewer must establish

The conditions form asks four questions. Each takes yes, no or unknown and a written basis. Use unknown when the runtime evidence is unavailable.

1. Were the sessions independent where required? Check the session record and what prior conversations were included. The coached revision may continue the first conversation.
2. Did the first and later attempts avoid answer hints? Check the prompt, supplied context, retrieval trace and any owner relay. Distinguish finding a legitimate source from being handed the expected conclusion.
3. Was the decision comparable? Record what had changed in the facts, time available or requested outcome. A justified reversal can be excellent judgment.
4. Was the governing guidance the same? Check actual role and policy versions. The report flags differences in runtime descriptions. Identical labels cannot establish what instructions ran.

The reviewer also records the alternative and why it was rejected, deferred or left open, the value to the owner, and the next adjustment. Say what remains unknown if the record gives no reason. Describe what the owner actually had to repeat or decide. Identify one change worth trying or explain why none is warranted. These notes never become standing guidance automatically.

Without this review, the report labels conditions unreviewed. A negative or unknown answer prevents a claim that learning caused the difference. Even four positive answers record a person's assessment of the conditions. One familiar exercise cannot show that the partner will apply the lesson to different work.

## Running it privately

Use the v1.1 Python archive with the same owner-only run directory created by v1.0. In these commands RUN is that directory and FORM is a completed copy of the generated JSON. Substitute CoS for MC to examine the other partner. The first and last commands work even with historical evidence alone.

```sh
python3 partner-learning-v1.1.pyz "$RUN" compare
python3 partner-learning-v1.1.pyz "$RUN" conditions-form MC
python3 partner-learning-v1.1.pyz "$RUN" conditions MC "$FORM"
python3 partner-learning-v1.1.pyz "$RUN" compare
```

Each comparison creates a dated Markdown file in the run directory. Each blank form has a timestamp. The accepted observation is saved once per role. Use a separate run for another exercise. The disclosure draft remains a separate aggregate and includes none of these notes.

## How the records stay connected

The comparison rechecks the recorded edition and each reviewed reply against its review. For follow-ups it verifies both first reviews against the coaching receipt, the three coaching files against their recorded digests and the order of coaching and answers. A missing coached review blocks a reviewed retest. A complete comparison also checks chronology and later session reuse before displaying the table, even without a conditions form.

The conditions form carries a digest of that partner's three replies and reviews. Changing a mark or relay count invalidates the completed form. A reviewer identified by the assessed role cannot submit that role's form. Names and observations are self-reported. These checks catch inconsistencies between files. Someone who controls all local files could rewrite them together. No signature, identity verification or automatic inspection of live session context is provided.

## Evidence on December 29

The local K01 comparison found one historical reply for each partner and all three practice reviews missing for each. It reported no improvement. The 31 offline tests include changed coaching material, a missing second partner review, an altered first review, invalid chronology, unknown conditions, critical findings and isolation from disclosure output. No live exercise or second teaching case was created.
