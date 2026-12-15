# CoS private documents and executive continuity in Dev

The point is to preserve the original, distinguish an analysis from a receipt, and give the owner an accountable lead through pauses and handoffs. A signed, typed owner turn in a saved Dev chat can create and inspect working documents. The scheduler keeps its own revision store alongside the conversation history. The existing inbox remains the source of original upload bytes. The agent outbox stays read-only for the scheduler.

## Try the document path

1. Attach the original transcript and say “Save the attached file as transcript.txt” or use `/file keep transcript.txt`. For exact bytes, attach the file. A typed message may already have been changed by the browser. The operation reads the intact original, verifies size and SHA-256 and never uses the shortened preview.
2. Ask CoS to lead the review. Give the objective, evidence, constraints and desired decision. Ask for a recommendation and a challenge to its strongest assumption. CoS can delegate through existing signed tools under their current authority. Keep the request and receipt distinct. Say “Save your last reply as recommendation.md” to preserve the recorded answer, or use `/file save recommendation.md`.
3. For a new typed document, enter `/file write plan.md` followed by a newline and the text. To revise it, use `/file write plan.md@1` followed by a newline and the replacement. A suffix on a write names the revision expected to be current. Without one, only creation succeeds. Revisions are immutable.
4. Use `/file list`, `/file read plan.md@1 1`, `/file find plan.md budget`, `/file compare plan.md@1 plan.md@2`, `/file download plan.md@1`, or `/file handoff plan.md@2`. A handoff prepares a verified original for the owner. It never claims to have shared a file or sent a message. The existing signed CoS-to-MC route remains separate. Explicitly check that the recipient can use the evidence. A quoted or summarized message cannot certify exact file delivery.
5. Return to the same conversation and ask “Resume the assignment”. CoS gets relevant document revision metadata and recent MC delivery milestones. Ask what was verified, what is disputed, what needs a decision and who owns the next action.

## Acceptance

Keep documents scoped to the current owner and conversation. Suppress private chats, unbound turns, relays, meetings, production and mismatched sessions. A write must survive a lost response, reject stale revisions, and verify data again on download. Show the first, middle and last page of a long text. Detect changed bytes and refuse malformed or oversized input. No automatic publication, delegation, worker retries, scheduled progress or unattended model call. Changing the Dev switch disables this path without deleting its data.
