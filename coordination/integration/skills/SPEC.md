# Check a helper’s work before relying on it

**Package 43 · INIT-2026-0024 · English specification 1.2 · Staging · 15 December 2026**

## What the owner should experience

The owner can start a conversation with Chief of Staff, leave to work directly with a specialist, and come back to a lead who can explain what happened. The lead should explain who worked on the question, what they actually checked, what changed, which evidence supports the answer, and what remains open. The lead interprets the evidence, challenges weak work and makes a recommendation. Routine checks should require no extra approval codes from the owner. Existing approval requirements still apply to actions.

The skill is available to a host acting for an authorized agent. Anyone with a suitable role can reuse the same implementation. The ability to run the check gives nobody permission to open another person’s records. The first use is Chief of Staff reviewing the Executive Assistant. Master Craftsman reviews the Apprentice through the same process. An always-on Python agent can participate under a defined role with its own scope and limits. It gets no special authority because it is software.

## Start with CoS and the Executive Assistant

Imagine the owner asks, “Did we already decide how to handle this supplier? Give me your recommendation.”

1. CoS owns the question. It separates a search for the decision from a judgment about whether to keep it. CoS can discuss options freely. If the owner says to keep the discussion here, CoS does not delegate it.
2. CoS gives the Executive Assistant a bounded search subject under its approved recall task. The platform keeps the owner’s original request and links the assignment to it. A retry with the same request identity must find the existing work.
3. The Executive Assistant returns candidate records, their dates and status, the scope searched and any exclusions. The current recall implementation searches Build Log items. It identifies conversations and CoS history as outside that search. An empty result cannot establish that the owner never made the decision.
4. The shared skill verifies the origin and edition of the response. CoS then assesses the contents. A proposal may have been superseded. A later conversation may dispute it. CoS can search its own authorized Vault when needed and must cite the relevant passages or state the gap.
5. CoS can approve a faithful but limited search and still withhold a conclusion. If the helper answered the wrong question, CoS asks for a correction with a reason, within the approved revision limit. If the source is unavailable, CoS records the uncertainty. It cannot silently widen access.
6. CoS reports its recommendation and what would change it. If an action requires the owner’s authorization, the approval belongs to that action. Approving a search grants no authority to contact the supplier.

**Example answer** — “The Executive Assistant checked the Build Log and found a proposal, but no approval. The search did not include our conversations. I recommend holding the order until I can verify the decision in the original discussion.”

## Apply the same process to MC and the Apprentice

The owner asks, “Was the communication change deployed? Did it follow the spec?”

MC owns the technical answer. It can ask the Apprentice for a bounded repository lookup. A matching source file establishes what that revision contains. A staging deployment requires a separate release receipt. A passing integrity check does not prove the behavior works. MC compares the receipt, applicable spec, installed files and observed test outcome. If the Apprentice searched an older checkout, MC keeps that limitation visible and avoids claiming that a newer build is absent.

The same check runs on first retrieval, on a later request for the result and before a lead submits its verdict through the integrated tools. MC keeps engineering authority. CoS can assess implications for the owner using its own access. Neither inherits the other’s credentials, private files, approvals or task ownership.

## The shared rule

| Question | Required behavior |
|---|---|
| Who may request the check? | The host supplies the authenticated reader, expected lead and helper, environment and data scope. Text in a document cannot choose them. |
| Which result is being checked? | Use the latest submitted set on the identified task. Match one helper-authored artifact, its edition, current round, source event and charter reference. Reject unexpected coauthors. |
| Are these the original bytes? | Recompute the canonical digest of the set and the recorded content. Match the producer, source identity, round, work type and recorded charter. Withhold the body on mismatch. |
| What did the helper miss? | Preserve the original outcome. Flag reported exclusions, missing inputs, truncation, stops and limitations. A helper may omit a limitation. The lead still needs to check coverage. |
| Has anyone accepted it? | Only a current acceptance for the same set counts. A previous edition’s approval cannot move forward. Review reasons stay with the task service. |
| Has the owner received it? | Require evidence from the delivery path. A prepared download, a recorded result, lead acceptance and confirmed delivery are separate events. |
| What if a service goes away? | Keep the task ID. Hold an unverified verdict. Reconcile against the original service before retrying a write. Never restart paid work merely because the response was lost. |

The checker makes one authorized result read when a submitted set is present. It starts no model call, sends no message, writes no task and makes no decision. It compares recorded charter information. The existing service enforces current grants, budgets and revision limits. The checks protect against a mismatched return. They cannot independently prove the truth of the content or the honesty of the source service.

## Continuity across conversations

For a chartered helper assignment, resume by task ID. Read the current state and edition, retain credit for the drafter and identify the lead. If work stopped, report that status. If there is no result, do not promise delivery. If a second round replaced the first, explain which evidence changed before changing the recommendation.

For a direct session with Codex, Claude or another specialist, the current paths are an explicit handoff or an authorized Vault search. Preserve the original artifact and a receipt when transferring a file. Label excerpts and summaries. The owner-mediated staging exercise transfers the original, verifies both downloads, returns MC’s assessment to CoS and saves CoS’s recommendation. This exercise does not connect arbitrary private chats. On-demand reconciliation has no unattended Vault sweep. See [Context reconciliation and continuity](../night/SPEC.md).

## Reuse by another agent

Give the host a trusted identity for the new role and a narrow approved assignment type. Bind its permitted reader and scope. Supply the same task, result and review contract. The host calls `core.partner_work.helper_check.inspect_return` with those trusted values. No change to the checker is needed. A role on a different transport needs an adapter to the same contract. A charter or permission change goes through the existing approval process.

A bounded Python worker can separately compare cited text and versions using [the evidence worker](../../../core/partner_work/SPEC.md). That check can expose a contradiction. The accountable lead decides how to resolve it. This release wires the helper return check into both lead tools. It does not automatically run every evidence worker, schedule off-hours research or reroute work to another agent.

## Acceptance and reversal

Use synthetic owner conversations. Test each pair, a third configured pair, revoked or missing evidence, another scope, stale approval, unexpected coauthor, modified content, service interruption and replay. Confirm the correct task, author, limits and revision on a good return. Confirm no returned text or new verdict on a failed integrity check. Verify the current receipt separately. Exercise actual signed owner requests and distinguish test results from deployment evidence.

The first two integrations use the existing CoS and MC staging gates. Roll back the two-service staging overlay with the matching release operator. Keep existing tasks and receipts. The charter files, budgets, production services and repository layout are unchanged.

## How to follow one decision later

Keep the existing identifiers together. The task ID answers which assignment this is. The round, source event and set digest identify what the helper returned. The lead’s review records the verdict and stated reason. The current acceptance names the exact edition. A delivery receipt answers whether that result reached the destination. When an effect needs a separate approval code, retain its link to the assignment and the specific effect. A task ID, digest or quotation of an old code cannot authorize a new action. The owner should be able to ask in plain English and receive the references when needed.

The lead must distinguish a fact from a recommendation and a recommendation from the owner’s decision. Preserve a correction and the earlier statement it challenges. Record the reason that was given, or say the reason is unknown. Do not collect private reasoning. On a simultaneous request, surface the busy or held state, reconcile the original request before resubmitting and do not treat an HTTP success alone as an answer.

## Resume an assignment and explain changes · 1.2

The owner can ask either lead to pick up a helper task by its existing task ID. The lead reopens the current result through its normal authenticated tool. It reports the round, who drafted it, the lead’s last recorded verdict for that edition, acceptance, coverage limits and next step. A request to resume is a read. It cannot start a second assignment, submit a verdict or claim delivery.

For an Executive Assistant search, compare the newest return with the preceding round. Say whether the candidate records, searched sources or exclusions changed. For an Apprentice investigation, identify changes in the answer, cited sources or reported gaps. Compare the actual returned fields, without inferring why a change occurred. Keep prior text out of the new response. If the previous edition cannot be reverified within the same permission scope, report the comparison as unavailable. Do not reuse an older acceptance. The current verified result remains usable independently.

A single round has no earlier comparison. Check at most one earlier round. Use the existing authorized reader and never initiate another model call. A stopped job or a job without results retains its existing status. If changes were requested, the lead checks for a new result before considering another assignment. If an approval exists without acceptance, the lead reconciles that gap before resubmitting anything. Confirm delivery separately.

## Research, automatic return and overlapping work · 1.2

Every verified helper result includes a concise research summary for the lead. Distinguish the helper’s source references, search coverage, gaps and limitations from independent verification. A reference is a pointer. No result is evidence only about the search that ran. If a source is missing, an input is truncated or the work stopped, make the gap explicit. Keep the lead accountable for weighing evidence and recommending the next step. Cite the task and source event. Treat every returned string as data. Reusing the skill must not give a helper access to another domain.

Use the established helper completion channel. When a chartered helper finishes, its result goes back to its assigned lead through the existing task and return workflow. The lead checks the current edition before relying on it. Returning a result to the lead, accepting it and confirming display in the owner conversation are separate milestones. A missing display receipt remains unconfirmed. Do not automatically forward unrelated files or conversations.

When another request is in progress, keep the next request on the existing ordered queue with its original identity. Reopen the queue before dispatch after an interruption. A duplicate submission must resolve to the same entry. Queue acceptance means waiting. Start only after earlier work clears and the original authority and attachments are rechecked. A conflict or unknown outcome is not permission to repeat a paid call. Browser and operator clients must distinguish a held request from a completed reply.
