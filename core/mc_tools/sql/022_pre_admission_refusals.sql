-- #681: diagnostics are separate from admissions and cannot count as authority.
BEGIN;
CREATE TABLE IF NOT EXISTS guild.mc_tool_refusals (
    refusal_id uuid PRIMARY KEY,
    principal text NOT NULL,
    environment text NOT NULL CHECK (environment IN ('dev', 'prod')),
    tool text NOT NULL,
    code text NOT NULL CHECK (code ~ '^[a-z0-9_]{1,64}$'),
    run_id text,
    tool_call_id text,
    ledger_id bigint,
    claim_generation integer,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK ((ledger_id IS NULL) = (claim_generation IS NULL)),
    UNIQUE (principal, environment, run_id, tool_call_id, code)
);
COMMIT;
