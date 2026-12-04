-- Explicit additive migration, disabled unless trusted qualified route is wired.
-- A requirement on the existing proposal, not a second task/effect authority.
ALTER TABLE guild.mc_tool_proposals ADD COLUMN IF NOT EXISTS qualified_admission jsonb;
