-- Explicit immutable parent links; no inference/backfill and no activation.
BEGIN;
ALTER TABLE guild.mc_runtime_enrollments ADD COLUMN parent_enrollment_session_id uuid
 REFERENCES guild.mc_runtime_sessions(enrollment_session_id);
ALTER TABLE guild.mc_runtime_bindings
 ADD COLUMN parent_enrollment_session_id uuid REFERENCES guild.mc_runtime_sessions(enrollment_session_id),
 ADD COLUMN work_kind text,
 ADD COLUMN observation_only boolean NOT NULL DEFAULT false,
 ADD CONSTRAINT mc_binding_observer_parent CHECK (NOT observation_only OR parent_enrollment_session_id IS NOT NULL),
 ADD CONSTRAINT mc_binding_parent_complete CHECK (
  (parent_enrollment_session_id IS NULL AND work_kind IS NULL) OR
  (parent_enrollment_session_id IS NOT NULL AND work_kind IS NOT NULL AND work_kind IN ('agent_request','task')));
CREATE FUNCTION guild.mc_parent_link_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF NEW.parent_enrollment_session_id IS DISTINCT FROM OLD.parent_enrollment_session_id
 THEN RAISE EXCEPTION 'parent_link_immutable'; END IF;
 IF TG_TABLE_NAME='mc_runtime_bindings' THEN
  IF NEW.work_kind IS DISTINCT FROM OLD.work_kind OR NEW.observation_only IS DISTINCT FROM OLD.observation_only THEN RAISE EXCEPTION 'parent_link_immutable'; END IF;
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER mc_enrollment_parent_immutable BEFORE UPDATE ON guild.mc_runtime_enrollments
 FOR EACH ROW EXECUTE FUNCTION guild.mc_parent_link_immutable();
CREATE TRIGGER mc_binding_parent_immutable BEFORE UPDATE ON guild.mc_runtime_bindings
 FOR EACH ROW EXECUTE FUNCTION guild.mc_parent_link_immutable();
COMMIT;
