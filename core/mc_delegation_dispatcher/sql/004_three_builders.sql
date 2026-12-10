-- Three builders (docs/specs/three_builders_2026-12-09.md, the owner's word of 10 Dec): a delegated job may name Grok
-- CLI as its agent, as well as Claude Code, Codex and the test worker. Widens one check; no row changes. Re-runnable:
-- it replaces the check only while the check does not yet allow 'grok'.
SET LOCAL lock_timeout = '5s';
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'guild.mc_delegations'::regclass
                 AND conname = 'mc_delegations_actor_check'
                 AND pg_get_constraintdef(oid) LIKE '%''grok''%') THEN
    ALTER TABLE guild.mc_delegations DROP CONSTRAINT IF EXISTS mc_delegations_actor_check;
    ALTER TABLE guild.mc_delegations ADD CONSTRAINT mc_delegations_actor_check
      CHECK (actor IN ('claude-code','codex','fakework','grok'));
  END IF;
END $$;
