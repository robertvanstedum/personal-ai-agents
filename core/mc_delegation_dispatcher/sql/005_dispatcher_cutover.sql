-- Operator-activated, durable cutover; installing this migration activates nothing.
CREATE TABLE IF NOT EXISTS guild.mc_dispatcher_cutovers (
 principal_id text NOT NULL, environment text NOT NULL,
 installation text NOT NULL, activated_epoch uuid NOT NULL,
 activated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY (principal_id,environment),
 FOREIGN KEY (installation,environment,activated_epoch)
 REFERENCES guild.mc_installation_epochs(installation,environment,restore_epoch)
);
-- Marker cannot silently change installation or be removed to regain legacy execution.
CREATE OR REPLACE FUNCTION guild.mc_dispatcher_cutover_immutable() RETURNS trigger
LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'dispatcher_cutover_immutable'; END $$;
DROP TRIGGER IF EXISTS mc_dispatcher_cutover_immutable ON guild.mc_dispatcher_cutovers;
CREATE TRIGGER mc_dispatcher_cutover_immutable BEFORE UPDATE OR DELETE
ON guild.mc_dispatcher_cutovers FOR EACH ROW EXECUTE FUNCTION guild.mc_dispatcher_cutover_immutable();

DROP TRIGGER IF EXISTS mc_dispatcher_cutover_no_truncate ON guild.mc_dispatcher_cutovers;
CREATE TRIGGER mc_dispatcher_cutover_no_truncate BEFORE TRUNCATE
ON guild.mc_dispatcher_cutovers FOR EACH STATEMENT EXECUTE FUNCTION guild.mc_dispatcher_cutover_immutable();

-- Every dispatcher store reads this marker first, so the partnership worker's own role must be able to.
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='partnership_worker') THEN
        GRANT SELECT ON guild.mc_dispatcher_cutovers TO partnership_worker;
    END IF;
END $$;
