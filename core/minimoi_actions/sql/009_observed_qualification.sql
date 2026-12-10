-- Trusted observer records only; no worker DB access or task/outcome authority.
CREATE TABLE IF NOT EXISTS guild.mc_observed_qualifications (
 qualification_ref text PRIMARY KEY,
 installation text NOT NULL,
 environment text NOT NULL CHECK(environment IN ('dev','prod')),
 restore_epoch uuid NOT NULL,
 subject jsonb NOT NULL CHECK(jsonb_typeof(subject)='object'),
 profile text NOT NULL,
 runtime_digest text NOT NULL CHECK(runtime_digest ~ '^[0-9a-f]{64}$'),
 observer text NOT NULL,
 evidence_ref text NOT NULL,
 evidence_sha256 text NOT NULL CHECK(evidence_sha256 ~ '^[0-9a-f]{64}$'),
 observed_at timestamptz NOT NULL,
 expires_at timestamptz NOT NULL,
 observation_only boolean NOT NULL,
 revoked_at timestamptz,
 CHECK(expires_at>observed_at),
 FOREIGN KEY(installation,environment,restore_epoch)
 REFERENCES guild.mc_installation_epochs(installation,environment,restore_epoch)
);
