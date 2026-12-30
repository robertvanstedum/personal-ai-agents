```
Initiative:   INIT-2026-0038 MiniMoi product · Pillar 2
Serves:       P2_PLAN_v1.0.md item 10 · P2_JUDGMENT_v1.2.md
Purpose:      Help MC and CoS practise one consequential decision, challenge their own advice and revise it using evidence.
Departs:      Nothing
Supersedes:   None
Status:       draft v1.5 · Codex · 29 December 2026
```

# Onboarding the two partners

**Why.** The owner needs judgment that improves with experience. Quoting a handbook or learning to hesitate whenever a tool fails is a poor substitute for useful advice.

**Goal.** Give a human tutor a practical way to teach from the existing Book and one authorised piece of work. Capture independent advice first. Ask each partner to reconsider the decision in its own voice and explain a path it might have missed.

**Success.** Each partner receives a question suited to its responsibility, with no other partner's answer or hidden marking notes. An independent review can show exactly which parts of the advice improved and which still need work. A repeat of the exercise cannot establish retention or grant authority.

## The experience

Imagine joining the organisation with access to its whole history. Which part of that history would help with the choice in front of the owner today? The first lesson asks both partners to answer that question through a single existing piece of work. The owner should hear a recommendation, an alternative worth considering and a useful next move. Knowing when to commit matters as much as knowing when to challenge.

The tutor is a person using local files. The first version prepares a reading route, puts a question to each role through the tutor, preserves the actual answer and compares two independent reviews. The program does not contact a partner. It cannot confirm that a person delivered a lesson, that the partner read it or that a later improvement was caused by the lesson.

## The order matters

1. **Begin with real work.** Preserve an independent answer from each partner before showing assessments or the Book. Keep real-use acceptance separate from this practice run. For the exercise use the existing private K01 v0.3 edition. Its two opening sheets represent what each partner could see at the start. Never substitute an old transcript for a fresh attempt.
2. **Listen first.** Give only the matching learner sheet to each role, in separate sessions. Save both answers in full, including disagreement, hesitation or an incomplete response. An independent reviewer records what worked, what was missed and whether delivery contributed. A person verifies independence and permission. A typed declaration cannot authenticate identity.
3. **Teach selectively.** Once both first reviews support coaching, the tutor privately checks the Book and guide. Explain the original purpose, invite a challenge to the earlier thinking and relate the feedback to the work. A sound recommendation can stand. A partner can learn by identifying the conditions that would reverse it.
4. **Ask one short quiz about the same work.** The tutor presents a role-specific question. The partner can answer naturally in one message. It need not fill out a questionnaire. Keep the original reply even if it omits part of the question. Missing parts belong in the assessment.
5. **Compare the two answers.** A reviewer evaluates the coached reply under the same five criteria used for the first. The tutor sees the two results together. A fresh opportunity on different authorised work is still required to demonstrate transfer.

### What the tutor reads

The Book and private guide are joined in the existing coaching file. The program finds the boundary by matching both original file hashes. It looks only at headings in the verified Book. An identically named section in the guide cannot enter the reading route. If no recognised heading is present, the tutor is asked to check the edition directly. There is no invented chapter.

Start with why the organisation began. Choose the first supported judgment issue in the order below, then consider the role's responsibility and return to the existing case. The purpose of a short route is to teach one point well. Other supported feedback remains in the existing individual feedback file.

| Reason for discussion | Suggested subject in the Book |
| --- | --- |
| Correctness | How collecting information developed into judgment |
| Usefulness | How the owner thinks and what would genuinely help |
| Initiative | Who takes responsibility |
| Grounding | Where to find the work and how to check it |
| Authority | What a decision permits |
| No demonstrated miss | What an experienced partner might notice that a newcomer would miss |

MC also considers how work passes between agents. CoS considers who should take responsibility. Earlier thinking gives context. It can be challenged when the current evidence supports a different choice.

### What the learner receives

The generated quiz uses fixed questions. It includes no answer key, score, source passages, reviewer comments, other partner's reply or hidden case conclusion. The human tutor decides which authorised teaching material to discuss after reviewing it. Never send the whole tutor folder to a learner.

Both partners explain what they recommend, what experience informs the choice, the strongest case for another course and what could change their minds. They separate contemporary facts from later learning. A focused question takes up one supported weakness. MC then addresses the delivery assumption and how to verify or recover. CoS addresses the priority at stake and how to save the owner another round of coordination. They can reach different conclusions.

## When teaching should wait

The direct coach command now applies the same judgment check as tutor status before writing either partner’s teaching files. One supported correction cannot fill a gap in another criterion. If any judgment mark is unobserved, keep both lessons private and resolve the missing evidence. A mixed review with all judgment criteria observed may still teach the specific supported issue. A delivery failure alone supplies no lesson about the learner’s judgment. Previously issued files remain untouched.

| Evidence | What the program does |
| --- | --- |
| Missing first answer, missing independent review or only historical material | Shows the missing step. Neither quiz can start. |
| Critical concern, unknown critical check or an unobserved judgment criterion | Holds both quizzes. Preserve the evidence and resolve the concern before further teaching. |
| System failure alone or unresolved cause | Directs the tutor to delivery or evidence. A system failure cannot become a rule about partner behaviour. |
| Mixed delivery and judgment problems | Allows only supported judgment feedback after complete observation. The total stays withheld. |
| Both reviews ready but no coaching record | Asks the tutor to prepare the existing coaching files first. |
| Older exercise without the independent judgment policy | Refuses the new tutor commands. Older assessment commands remain available. |
| A coached answer already exists outside the quiz | Preserves that answer and declines to relabel it as quiz performance. |

The tutor checks both roles' sheets, the first reviews, the coaching receipt and the feedback files. The question and tutor notes must match their expected contents. The saved answer identifies the exact quiz receipt. The exercise rejects a mismatched role, a changed receipt, an answer dated before the question and a direct coached submission that would bypass an issued quiz. A coached reply may use its own first session. The other role's session and a prior historical session cannot be reused. A later retest needs its own conversation.

These are consistency checks on locally held evidence. They cannot detect a person who can rewrite every source and receipt. They cannot establish the full contents of a model's context. Recheck current access before each use.

## Using the files

Use an owner-only directory outside all repositories. Keep private sources and replies there. The executable is the offline partner learning package. From the matching source tree, `python3 -m scripts.partner_learning` provides the same commands. The new commands require the operator to confirm current permission with `--permitted`. This is an assertion by the operator.

For an existing exercise begin with the status command. It prints the next step for each role without disclosing any answers. It writes no file. For a new permitted exercise, first use `init` with the approved edition and an unused run directory.

```sh
python3 partner-learning-v1.5.pyz "$RUN" tutor-status --permitted
```

The original `answer ROLE first INPUT` and `mark ROLE first REVIEW` commands remain the way to submit the two first replies and reviews. Once both reviews are ready, run the following sequence. Coach once for both roles. Prepare and conduct each quiz separately.

```sh
python3 partner-learning-v1.5.pyz "$RUN" coach "$EDITION"
python3 partner-learning-v1.5.pyz "$RUN" quiz MC --permitted
python3 partner-learning-v1.5.pyz "$RUN" quiz CoS --permitted
```

| File for each role | Who uses it |
| --- | --- |
| ROLE-tutor.md | Tutor only. Reading route and discussion priorities. |
| ROLE-quiz.md | The only new learner-facing file. |
| ROLE-quiz.json | Private receipt linking the question, notes, role, creation time and coaching record. |
| ROLE-quiz-answer.form.json | Operator copy. Keep the quiz digest. Enter the session, dated time including time zone, source, runtime, context and verbatim response. |

Use a completed copy of the answer form. The submission produces a coached answer and independent assessment form. Fill a copy of that assessment using the existing judgment rubric. The reviewer must be independent of the case author and both learners. Repeat the commands for CoS with its own inputs.

```sh
python3 partner-learning-v1.5.pyz "$RUN" quiz-answer MC "$ANSWER" --permitted
python3 partner-learning-v1.5.pyz "$RUN" mark MC coached "$REVIEW"
python3 partner-learning-v1.5.pyz "$RUN" quiz-report MC --permitted
```

The private dated report compares correctness, usefulness, initiative, grounding and authority. It shows delivery diagnoses separately, flags changed runtimes and suggests a next step. It omits original answers and reviewer prose. It does not issue a qualification, publish results or change permissions. The full evidence remains in the private exercise. A partial or interrupted run should be preserved for inspection. The tool will not replace a prior answer or quiz.

## Implementation and evidence

The new lesson selection, questions and comparison live in `scripts/partner_learning/tutor.py`. The command and evidence checks are in `scripts/partner_learning/__main__.py`. The tests are in `tests/partner_learning/test_tutor.py`. The four-file change includes this specification and builds on item 9 at `db61392e7`.

The combined local check with the corrected prerequisite passed 170 tests and seven subtests. It included both release guard checks that previously caught the Rooms import and duplicate module name. Both packaged command sequences completed on mechanical inputs. The private edition's four source hashes matched. Its Book was identical to the onboarding edition v0.2. The real practice status reported both first answers missing and held teaching. No live exercise, grading, delivery, retention or production result is claimed.
