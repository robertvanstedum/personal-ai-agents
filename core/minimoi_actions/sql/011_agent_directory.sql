-- Shared seat authority; installation alone activates no consumer.
BEGIN;
CREATE TABLE guild.mc_agent_seats (
 installation text NOT NULL, environment text NOT NULL, principal_id text NOT NULL,
 seat_id text NOT NULL, card_revision bigint NOT NULL CHECK(card_revision>0),
 version bigint NOT NULL CHECK(version>0), enabled boolean NOT NULL,
 PRIMARY KEY(installation,environment,principal_id,seat_id),
 FOREIGN KEY(installation,environment) REFERENCES guild.mc_installations(installation,environment)
);
CREATE TABLE guild.mc_agent_seat_cards (
 installation text NOT NULL, environment text NOT NULL, principal_id text NOT NULL,
 seat_id text NOT NULL, revision bigint NOT NULL CHECK(revision>0),
 card jsonb NOT NULL CHECK(jsonb_typeof(card)='object'), digest text NOT NULL,
 PRIMARY KEY(installation,environment,principal_id,seat_id,revision),
 FOREIGN KEY(installation,environment,principal_id,seat_id)
 REFERENCES guild.mc_agent_seats(installation,environment,principal_id,seat_id)
);
CREATE TABLE guild.mc_agent_directory_requests (
 installation text NOT NULL, environment text NOT NULL, principal_id text NOT NULL,
 request_id uuid NOT NULL, digest text NOT NULL, result jsonb NOT NULL,
 PRIMARY KEY(installation,environment,principal_id,request_id)
);
CREATE TABLE guild.mc_agent_directory_cutovers (
 installation text NOT NULL, environment text NOT NULL, activated_epoch uuid NOT NULL,
 activated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY(installation,environment),
 FOREIGN KEY(installation,environment,activated_epoch)
 REFERENCES guild.mc_installation_epochs(installation,environment,restore_epoch)
);
ALTER TABLE guild.mc_runtime_sessions
 ADD COLUMN enrollment_session_id uuid UNIQUE,
 ADD COLUMN installation text,
 ADD COLUMN restore_epoch uuid,
 ADD COLUMN seat_id text,
 ADD COLUMN card_revision bigint,
 ADD COLUMN instance_id text,
 ADD COLUMN host_reference text,
 ADD COLUMN enrollment_token_sha256 text UNIQUE,
 ADD COLUMN enrolled_at timestamptz,
 ADD COLUMN enrollment_expires_at timestamptz,
 ADD COLUMN enrollment_revoked_at timestamptz,
 ADD COLUMN enrollment_observation_only boolean,
 ADD CONSTRAINT mc_parent_session_card FOREIGN KEY(installation,environment,principal_id,seat_id,card_revision)
 REFERENCES guild.mc_agent_seat_cards(installation,environment,principal_id,seat_id,revision),
 ADD CONSTRAINT mc_parent_session_epoch FOREIGN KEY(installation,environment,restore_epoch)
 REFERENCES guild.mc_installation_epochs(installation,environment,restore_epoch),
 ADD CONSTRAINT mc_parent_session_complete CHECK (
   (enrollment_session_id IS NULL AND installation IS NULL AND restore_epoch IS NULL AND seat_id IS NULL
    AND card_revision IS NULL AND instance_id IS NULL AND host_reference IS NULL AND enrollment_token_sha256 IS NULL
    AND enrolled_at IS NULL AND enrollment_expires_at IS NULL AND enrollment_revoked_at IS NULL AND enrollment_observation_only IS NULL)
   OR (enrollment_session_id IS NOT NULL AND installation IS NOT NULL AND restore_epoch IS NOT NULL
    AND seat_id IS NOT NULL AND card_revision IS NOT NULL AND instance_id IS NOT NULL AND host_reference IS NOT NULL
    AND enrollment_token_sha256 ~ '^[0-9a-f]{64}$' AND enrollment_token_sha256 IS NOT NULL
    AND enrolled_at IS NOT NULL AND enrollment_expires_at>enrolled_at
    AND enrollment_expires_at IS NOT NULL AND enrollment_observation_only IS NOT NULL AND actor_id=seat_id));
CREATE FUNCTION guild.mc_agent_directory_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'agent_directory_immutable'; END $$;
CREATE TRIGGER mc_agent_cards_immutable BEFORE UPDATE OR DELETE ON guild.mc_agent_seat_cards
 FOR EACH ROW EXECUTE FUNCTION guild.mc_agent_directory_immutable();
CREATE TRIGGER mc_agent_cards_no_truncate BEFORE TRUNCATE ON guild.mc_agent_seat_cards
 FOR EACH STATEMENT EXECUTE FUNCTION guild.mc_agent_directory_immutable();
CREATE TRIGGER mc_agent_requests_immutable BEFORE UPDATE OR DELETE ON guild.mc_agent_directory_requests
 FOR EACH ROW EXECUTE FUNCTION guild.mc_agent_directory_immutable();
CREATE TRIGGER mc_agent_requests_no_truncate BEFORE TRUNCATE ON guild.mc_agent_directory_requests
 FOR EACH STATEMENT EXECUTE FUNCTION guild.mc_agent_directory_immutable();
CREATE TRIGGER mc_agent_cutover_immutable BEFORE UPDATE OR DELETE ON guild.mc_agent_directory_cutovers
 FOR EACH ROW EXECUTE FUNCTION guild.mc_agent_directory_immutable();
CREATE TRIGGER mc_agent_cutover_no_truncate BEFORE TRUNCATE ON guild.mc_agent_directory_cutovers
 FOR EACH STATEMENT EXECUTE FUNCTION guild.mc_agent_directory_immutable();
CREATE FUNCTION guild.mc_parent_session_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP='DELETE' THEN
  IF OLD.enrollment_session_id IS NOT NULL THEN RAISE EXCEPTION 'parent_session_immutable'; END IF;
  RETURN OLD;
 END IF;
 IF ROW(NEW.environment,NEW.runtime_id,NEW.session_key,NEW.principal_id,NEW.actor_id,
   NEW.enrollment_session_id,NEW.installation,NEW.restore_epoch,NEW.seat_id,NEW.card_revision,
   NEW.instance_id,NEW.host_reference,NEW.enrollment_token_sha256,NEW.enrolled_at,NEW.enrollment_observation_only)
 IS DISTINCT FROM ROW(OLD.environment,OLD.runtime_id,OLD.session_key,OLD.principal_id,OLD.actor_id,
   OLD.enrollment_session_id,OLD.installation,OLD.restore_epoch,OLD.seat_id,OLD.card_revision,
   OLD.instance_id,OLD.host_reference,OLD.enrollment_token_sha256,OLD.enrolled_at,OLD.enrollment_observation_only)
 AND (OLD.enrollment_session_id IS NOT NULL OR NEW.enrollment_session_id IS NOT NULL)
 THEN RAISE EXCEPTION 'parent_session_immutable'; END IF;
 IF OLD.enrollment_revoked_at IS NOT NULL AND NEW.enrollment_revoked_at IS DISTINCT FROM OLD.enrollment_revoked_at
 THEN RAISE EXCEPTION 'parent_session_revocation_irreversible'; END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER mc_parent_session_immutable BEFORE UPDATE OR DELETE ON guild.mc_runtime_sessions
 FOR EACH ROW EXECUTE FUNCTION guild.mc_parent_session_immutable();
CREATE TRIGGER mc_parent_session_no_truncate BEFORE TRUNCATE ON guild.mc_runtime_sessions
 FOR EACH STATEMENT EXECUTE FUNCTION guild.mc_agent_directory_immutable();
COMMIT;
