-- GitHub issue 950: Master Craftsman may propose one Build Log item's status as cancelled, superseded or deferred
-- (proposal kind build_log_status); the change is made only on the owner's yes that names the proposal's code.
-- This widens the proposal-kind list by that one kind and changes no row. Safe to run again.
BEGIN;
ALTER TABLE guild.mc_tool_proposals DROP CONSTRAINT IF EXISTS mc_tool_proposals_kind_check;
ALTER TABLE guild.mc_tool_proposals ADD CONSTRAINT mc_tool_proposals_kind_check
    CHECK (kind IN ('lesson', 'guest_reject', 'guest_reject_batch', 'issue_comment', 'data_repair',
                    'delegate_research', 'access_invite', 'delegate_build', 'issue_create', 'issue_update',
                    'build_log_status'));
COMMIT;
