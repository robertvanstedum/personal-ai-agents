# How a MiniMoi request reaches Codex on the Mac

14 December 2026 • Owner guide • Package 43 staging revision

The listener connects a saved request to a particular agent session. Having Codex open on the Mac does not mean that session is connected. A working Mac runner, a recent room heartbeat and a pickup receipt answer different questions.

## Follow a request

1. **Draft.** The S-code identifies the proposed message. Text suggested in a chat reply can differ from the actual draft. An attachment needs to be included separately. The code has a path for recent pasted text in the same conversation. It looks for explicit paste, handoff or attachment language and a matching file added within one hour. It does not automatically collect the whole chat.
2. **Recorded.** After approval, the request ledger keeps the action, recipient and request ID. The saved request determines what the agent can retrieve. A reference to a notebook helps only if that agent can read it.
3. **Listening.** The Mac connection manager probes the configured session. An idle or busy session can show recent availability. A busy session waits. When idle, the manager offers one notice with the request ID and instructions for retrieving the work. It does not put the conversation itself in that notice.
4. **Picked up.** The recipient reads the request and records a receipt. A transport accepting the notice is insufficient. A ledger event called delivery alone cannot prove pickup.
5. **Working and returned.** The agent can record progress, ask for input or return a report. The portal syncs those events into the originating conversation. A returned report still needs review. Opening a separate Codex chat and pasting the conversation there bypasses this route and creates no receipt for the queued work.

## When work stops

The manager can monitor an existing session or be configured to start and restart one. The operator entry point can print a launchd configuration. Generating it does not install it. A separate production connector constructs manager commands. Check the actual Mac service and its status before assuming that an installation is missing.

The manager checks the configured executable before launch. An update can change its fingerprint. A mismatch stops launch and the new manager holds launches after three pin refusals pending operator review. This can produce many launch attempts without sending that many requests. A request that might already have been accepted is held against blind resending. Definite delivery failures have a separate bounded retry policy.

The separate Dev Codex listener uses its own session and request folder. The manager records an initial failure, a reminder after 15 minutes, and reminders six hours apart until recovery. Acknowledgement alone does not clear the condition. A deployment receipt does not prove that the listener works. Check the actual recipient receipt and report. Never reassign silently.

## Source guide

- scripts/agent_connection.py handles operator setup and startup.
- core/agent_requests/connection.py handles delivery, leases, alarms and retries.
- scripts/agent_requests.py and core/agent_requests/ledger.py handle reading, pickup, progress and reports.
- scripts/mc_host/supervision_sync.py carries requests and replies between the portal and Mac.
- minimoi_portal/guild_ui/card_context.py handles revisions and approved pasted chat attachments.
- domains/cos/flow_context.py explains CoS handoffs to MC through the existing CoS route.
