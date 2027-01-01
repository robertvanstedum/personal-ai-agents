```
Initiative:   INIT-2026-0038 MiniMoi product · Pillar 2
Serves:       P2_FOLLOW_THROUGH_v0.1.md · items 1–3 · partner-request-evidence-p2.md
Purpose:      Find later evidence for one request even when the words change or the first eight links omit it.
Departs:      Nothing
Supersedes:   None
Status:       first implementation · Codex · 30 December 2026
```

# Follow a request past the first eight links

A partner can find the original conversation and still miss what happened afterwards. The original lookup shows up to eight selected references, favouring the request and reported results. A change of direction can be buried among the other updates. A word search can miss it altogether.

## What changed for MC and CoS

Opening an exchange on its first page now gives the partner a way to read the history of that particular request. Either can also start directly with the number of an exchange returned in a search. There is no need to ask Robert for another identifier or for the wording of a later reply.

MC uses the existing agent notes tool with note set to `o-follow:NUMBER`. CoS uses shared lookup with operation lookup and open set to the same reference. Replace NUMBER with the digits after the exchange's `o-`. The prefix requires one to twelve ASCII digits, starting with a nonzero digit. A literal search for those words stays a literal search.

The result lists up to eight visible events per page, including the original event when it falls on that page. Each preview gives a reference, entry type, participants, event and arrival times and up to 280 characters. A trailing ellipsis warns when the body exceeds that preview. A partial record warning means even the stored copy is incomplete. Opening the relevant o-number still reads that original under its own access check. Existing character continuation and original access recording remain intact.

The partners see a reminder to check the goal, real effect and any changed conditions that might reopen a path. A receipt can establish pickup. A result can report failure or a belief about success. Neither grants permission. MC is prompted to check delivery and recovery. CoS considers priorities, risk and remaining choices. The reader judges what the evidence means.

## Which evidence is eligible

One database statement checks that this partner can see the starting exchange and resolves the full request identifier. It accepts only exchange keys beginning with that exact identifier and a colon. It selects siblings with the same request identifier, matching key prefix and current reader access. Similar titles, quoted text, notes and files cannot connect records. A hidden, unknown or unsuitable starting reference gives the same empty preview. Database failure follows the existing unavailable route.

For each event key, prefer a complete visible copy, then the greatest occurrence number. Order the selected events by event time, falling back to arrival time when absent, then occurrence number, newest first. The ninth eligible event signals another page. MC continues at start 9 and CoS at offset 8 for the second page. These are row positions. There is no frozen snapshot between calls. New arrivals, changed visibility and new editions can move rows. Recheck the beginning before relying on a changing history. There is no continuation past zero-based position 999999.

A preview does not mark entries opened or handed over. It uses the existing occurrence switch, tool permissions, call limits and source freshness notice. No migration, background job, new grant, independent verification of an outcome or automatic change to memory occurs. Existing owner-turn restrictions on CoS remain in place.

## How to check it

Run tests/occurrences with an isolated PostgreSQL fixture. The long-request test checks both pages against the expected visible event numbers, excludes a separate request, prefers the full revision, checks access again after revocation and compares invisible and unknown references. The tool tests check each position convention, owner access and malformed selectors.

For real acceptance, preserve the first recommendation from each partner about the next eligible operational decision. Establish which original and later records were visible and actually reached the partner. A response based on a supplied summary is a different observation from recovering events through this route. This change alone cannot establish retention, access to operational receipts outside the request or successful execution.
