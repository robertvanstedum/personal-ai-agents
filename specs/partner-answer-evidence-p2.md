```
Initiative:   INIT-2026-0038 MiniMoi product · Pillar 2
Serves:       P2_WORKING_TOGETHER_v0.1.md · parts 2–4
Purpose:      Check the original answer and the observations behind two assessments without sending the request again.
Departs:      Nothing
Supersedes:   None
Status:       first private implementation · Codex · 30 December 2026
```

# Did the original answer arrive, and did the partners see the same evidence?

The partner learning tool can now examine a permitted, already collected set of receipts for one turn per partner. It never calls a partner or searches for a similar conversation. It separates completion from delivery and counts overlapping sources so a reviewer can challenge an apparent consensus.

Run `python -m scripts.partner_learning PRIVATE_FOLDER answer-evidence PACKET --permitted`. Use the existing owner-only folder outside repositories. The flag confirms permission to compare every included record now. Use trusted receipts and current access checks. The checker cannot authenticate a supplied assertion of permission or detect an omitted record. Do not include original message text or restricted material.

## Preparing the private packet

Supply one JSON object. Use schema partner-returns/1, assessment_permitted true, a cutoff, and three arrays named turns, receipts and evidence. Times include a timezone and at most six fractional digits. All three arrays use the same identifying fields.

- installation, environment (staging or production), role (MC or CoS), conversation and turn identify the exact exchange. Supply request_sha256 from the exact original request bytes. Every row needs access_current and evaluation_allowed true. A private, revoked, off_record or withdrawn flag blocks use. Keep separate installations and environments apart.
- turns contains one or both roles. Two turns must concern the same request bytes. Each declares started and deadline, the end of the observation window. A deadline does not cancel work.
- receipts contains the matching events with at and kind. Use working, failed, completed or delivered. A completion or delivery requires answer_sha256 from the actual answer bytes. Do not infer a delivery receipt from a completed answer. Use the original receipt time, never the time of a later query.
- evidence contains only sources that reached the specified turn. Supply observed for the original observation, reached for exposure, complete as a boolean, and route as briefing, search, colleague or owner. origin_sha256 identifies the underlying observation across copies. revision_sha256 identifies the particular edition. Preserve the original identity when something was quoted. If the underlying identity cannot be established, leave it out and the comparison incomplete. A source arriving after the answer is excluded.

## Interpreting the result

The tool writes new private JSON and Markdown files. The JSON retains the packet fingerprint and, for a unique completed answer, its fingerprint and time. The reviewer can locate the original with that fingerprint. The report repeats no message text, raw identifiers or document names. No file is sent or published.

Only matching turn receipts at or before the cutoff are considered. Two completions, even identical ones, or failure alongside completion require investigation. A single matching completion after the deadline is late. A delivery is matched only for one corresponding fingerprint at or after completion. A working receipt at or after a reported failure is ambiguous. A missing receipt leaves delivery unknown. Conflicting delivery evidence remains ambiguous. The checker never authorises another attempt or infers that a consequential action succeeded.

For each completed turn the report counts distinct supplied observations and their routes. Repeated copies of an observation do not add independent support. One edition through two routes counts once per route. Incomplete views remain visible. The same observation and edition must agree about its original observation time across roles. The shared count is unknown unless both roles have supplied observations. Zero shared observations describes the supplied subset only. It cannot prove independence. Compare source dates, ask what fact would change the recommendation and keep any material dissent. Neither source exposure nor agreement demonstrates understanding, coaching or retention.
