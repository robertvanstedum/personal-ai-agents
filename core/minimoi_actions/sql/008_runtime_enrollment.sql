-- Authenticated session authority only. Trusted issuer role only may INSERT;
-- workers must never receive direct DB write credentials. No plaintext tokens.
CREATE TABLE IF NOT EXISTS guild.mc_runtime_enrollments (
    credential_id uuid PRIMARY KEY,
    installation text NOT NULL,
    environment text NOT NULL CHECK (environment IN ('dev','prod')),
    restore_epoch uuid NOT NULL,
    principal text NOT NULL,
    task_id text NOT NULL,
    role text NOT NULL CHECK (role IN ('executor','author','reviewer','publisher','verifier')),
    runtime_id text NOT NULL,
    instance_id text NOT NULL,
    session_key text NOT NULL,
    token_sha256 text NOT NULL UNIQUE CHECK (token_sha256 ~ '^[0-9a-f]{64}$'),
    subject jsonb NOT NULL CHECK (jsonb_typeof(subject) = 'object'),
    expires_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    revoked_at timestamptz,
    observation_only boolean NOT NULL DEFAULT false,
    CHECK (NOT observation_only OR role = 'verifier'),
    FOREIGN KEY (installation,environment,restore_epoch)
        REFERENCES guild.mc_installation_epochs (installation,environment,restore_epoch),
    UNIQUE (installation,environment,restore_epoch,principal,task_id,role,
            runtime_id,instance_id,session_key)
);
