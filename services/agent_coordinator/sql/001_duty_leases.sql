-- Apply explicitly under a migration role. Never reset/delete generations on restart.
CREATE SCHEMA IF NOT EXISTS agent_coordinator;
CREATE TABLE IF NOT EXISTS agent_coordinator.duty_leases (
    installation text NOT NULL,
    environment text NOT NULL,
    duty text NOT NULL,
    instance text NOT NULL,
    session uuid NOT NULL,
    generation bigint NOT NULL CHECK (generation > 0),
    expires_at timestamptz NOT NULL,
    mutation_gate text,
    PRIMARY KEY (installation, environment, duty)
);

-- Existing transaction-only duties remain NULL. Never retrofit an active duty.
ALTER TABLE agent_coordinator.duty_leases ADD COLUMN IF NOT EXISTS mutation_gate text;
