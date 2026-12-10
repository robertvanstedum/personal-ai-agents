-- Scheduling references only. Proposal/grant/receipt owns authority and outcome.
CREATE TABLE IF NOT EXISTS agent_coordinator.job_start_schedule (
    installation text NOT NULL,
    environment text NOT NULL,
    principal text NOT NULL,
    proposal_id uuid NOT NULL,
    operation_id uuid NOT NULL,
    duty text NOT NULL,
    generation bigint NOT NULL CHECK (generation > 0),
    next_attempt_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    attempts bigint NOT NULL DEFAULT 0,
    PRIMARY KEY (installation, environment, principal, proposal_id),
    UNIQUE (installation, environment, principal, operation_id)
);
CREATE INDEX IF NOT EXISTS job_start_schedule_due
    ON agent_coordinator.job_start_schedule (installation, environment, principal, next_attempt_at);
-- Exclusive mapping of the legacy principal/environment partition to an installation.
-- Register only after draining old inline starts; never overwrite at runtime.
CREATE TABLE IF NOT EXISTS agent_coordinator.job_start_scopes (
    environment text NOT NULL,
    principal text NOT NULL,
    installation text NOT NULL,
    duty text NOT NULL,
    mutation_gate text NOT NULL,
    PRIMARY KEY (environment, principal)
);
