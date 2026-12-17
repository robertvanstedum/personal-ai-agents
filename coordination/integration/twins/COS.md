# CoS handoff evidence in staging

The owner should be able to ask CoS whether the staging portal changed, what the listener does, and what became of the last request to MC. CoS uses the verified portal receipt and its own delivery records. It retains its own signed sending route and all existing domain boundaries.

## Evidence and limits

- Only a signed owner turn in a matching, saved, non-private Dev conversation may receive the context. Meetings, relayed turns, read-only imports, mismatched chat references and production get none. The prompt is scoped to the current turn. The original message and existing tool policy stay unchanged.
- For staging questions, verify the operator receipt against the expected revision with the same validator as MC. Quote time and source. A static summary identifies the Package 43 flow specification. It cannot certify the full document or the current status of a laptop, a production deployment or a native trial.
- For handoff questions, query at most five recent delivery rows from this conversation through a read-only database connection. Resolve matching MC reply markers in the chat's recent 50-turn window. Show the original time, delivery ID and state. An accepted request with no visible answer remains accepted. Refusal, unknown outcome, explicit non-answer and recorded answer are distinct. This projection exposes no message or refusal text.
- CoS cannot infer a downstream worker's receipt from MC accepting the request. It should flag missing evidence and investigate before offering a resend or alternate. No extra routing, automatic retry, background poll or new approval right is introduced.

## Activation and checks

Use the Dev CoS scheduler with the existing Dev history and bindings, MINIMOI_COS_FLOW=1, MINIMOI_FLOW_SOURCE matching the expected portal revision, and a read-only dedicated release directory at /app/runtime/release containing coordination-43.json. Refresh or invalidate that receipt whenever the portal changes, including rollback. A missing or mismatched receipt means deployment unknown. Revert by disabling MINIMOI_COS_FLOW and restoring the prior scheduler image and mount set.

Run tests/cos/test_flow_context.py and tests/cos/test_cos_send_to_mc.py. Verify that an owner sees evidence for the current chat only, MC acceptance and a return note are distinguishable, and no policy or send side effects occur. In staging, ask CoS about Package 43 and the last delivery to MC, compare with the operator receipt and conversation, and confirm that meetings receive none of this added context.
