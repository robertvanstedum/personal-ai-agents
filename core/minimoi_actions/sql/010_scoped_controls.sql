-- Additive control authority. Task meaning and effect outcomes remain elsewhere.
-- Desired controls survive restore epochs; every command retains its own epoch.
CREATE TABLE IF NOT EXISTS guild.mc_scoped_controls (
 installation text NOT NULL, environment text NOT NULL,
 principal_id text NOT NULL, scope_kind text NOT NULL
 CHECK(scope_kind IN ('task','subtree','seat','installation')),
 scope_id text NOT NULL, version bigint NOT NULL CHECK(version > 0),
 desired text NOT NULL CHECK(desired IN ('stopped','enabled')),
 request_id uuid NOT NULL, updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY(installation,environment,principal_id,scope_kind,scope_id),
 FOREIGN KEY(installation,environment) REFERENCES guild.mc_installations,
 CHECK((scope_kind='installation') = (principal_id='*'))
);
CREATE TABLE IF NOT EXISTS guild.mc_scoped_control_requests (
 installation text NOT NULL, environment text NOT NULL, principal_id text NOT NULL,
 request_id uuid NOT NULL, restore_epoch uuid NOT NULL,
 request_digest text NOT NULL CHECK(request_digest ~ '^[0-9a-f]{64}$'),
 receipt jsonb NOT NULL CHECK(jsonb_typeof(receipt)='object'),
 PRIMARY KEY(installation,environment,principal_id,request_id),
 FOREIGN KEY(installation,environment,restore_epoch) REFERENCES guild.mc_installation_epochs
);
