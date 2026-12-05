-- init_db.sql — Bootstrap personal_agents database
-- Run as superuser (postgres) on a fresh container.
-- Safe to re-run: all CREATE statements use IF NOT EXISTS / DO $$ idioms.
-- Usage (the passwords travel as environment variables, so no command line shows them):
--   printf 'minimoi: '; read -rs MINIMOI_PASSWORD; echo; printf 'robert_ro: '; read -rs ROBERT_RO_PASSWORD; echo
--   export MINIMOI_PASSWORD ROBERT_RO_PASSWORD
--   docker exec -i -e MINIMOI_PASSWORD -e ROBERT_RO_PASSWORD postgres-ai-agents \
--     psql -U postgres -d personal_agents < domains/guild/db/init_db.sql
-- psql variables still work and win over the environment: -v minimoi_password=... -v robert_ro_password=...
-- Both passwords are required; the script stops before creating anything if either is missing or empty (issue #42).

-- ── Required passwords ───────────────────────────────────────────────────────
-- Passwords come from psql variables or the environment (MINIMOI_PASSWORD, ROBERT_RO_PASSWORD; \getenv, psql 15+), never this file.
\set ON_ERROR_STOP on
\if :{?minimoi_password}
\else
    \getenv minimoi_password MINIMOI_PASSWORD
\endif
\if :{?robert_ro_password}
\else
    \getenv robert_ro_password ROBERT_RO_PASSWORD
\endif
\if :{?minimoi_password}
\else
    \echo 'init_db.sql: missing minimoi_password (MINIMOI_PASSWORD or -v minimoi_password=...)'
    DO $$ BEGIN RAISE EXCEPTION 'init_db.sql needs psql variable minimoi_password'; END $$;
\endif
\if :{?robert_ro_password}
\else
    \echo 'init_db.sql: missing robert_ro_password (ROBERT_RO_PASSWORD or -v robert_ro_password=...)'
    DO $$ BEGIN RAISE EXCEPTION 'init_db.sql needs psql variable robert_ro_password'; END $$;
\endif
-- An unset shell variable reaches psql as a defined but empty value ("-v x=$UNSET"). PostgreSQL treats an empty
-- password as NULL, so the role would be created unable to log in by password while the bootstrap reports success.
-- Blank values (empty or only spaces) stop here too, before any schema or role exists (Codex's #792 review).
SELECT btrim(:'minimoi_password') = '' AS init_db_minimoi_password_blank,
       btrim(:'robert_ro_password') = '' AS init_db_robert_ro_password_blank \gset
\if :init_db_minimoi_password_blank
    \echo 'init_db.sql: minimoi_password is empty'
    DO $$ BEGIN RAISE EXCEPTION 'init_db.sql needs a non-empty minimoi_password'; END $$;
\endif
\if :init_db_robert_ro_password_blank
    \echo 'init_db.sql: robert_ro_password is empty'
    DO $$ BEGIN RAISE EXCEPTION 'init_db.sql needs a non-empty robert_ro_password'; END $$;
\endif

-- ── Schemas ───────────────────────────────────────────────────────────────────
CREATE SCHEMA IF NOT EXISTS guild;
CREATE SCHEMA IF NOT EXISTS jobs;

-- ── App user ──────────────────────────────────────────────────────────────────
SELECT format('CREATE USER minimoi WITH PASSWORD %L', :'minimoi_password')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'minimoi') \gexec

GRANT ALL PRIVILEGES ON DATABASE personal_agents TO minimoi;
GRANT ALL ON SCHEMA guild TO minimoi;
GRANT ALL ON SCHEMA jobs  TO minimoi;
ALTER DEFAULT PRIVILEGES IN SCHEMA guild GRANT ALL ON TABLES    TO minimoi;
ALTER DEFAULT PRIVILEGES IN SCHEMA guild GRANT ALL ON SEQUENCES TO minimoi;
ALTER DEFAULT PRIVILEGES IN SCHEMA jobs  GRANT ALL ON TABLES    TO minimoi;
ALTER DEFAULT PRIVILEGES IN SCHEMA jobs  GRANT ALL ON SEQUENCES TO minimoi;

-- ── Read-only user ────────────────────────────────────────────────────────────
SELECT format('CREATE USER robert_ro WITH PASSWORD %L', :'robert_ro_password')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'robert_ro') \gexec

GRANT USAGE ON SCHEMA research TO robert_ro;
GRANT USAGE ON SCHEMA guild    TO robert_ro;
GRANT USAGE ON SCHEMA jobs     TO robert_ro;
GRANT SELECT ON ALL TABLES IN SCHEMA research TO robert_ro;
GRANT SELECT ON ALL TABLES IN SCHEMA guild    TO robert_ro;
GRANT SELECT ON ALL TABLES IN SCHEMA jobs     TO robert_ro;
ALTER DEFAULT PRIVILEGES IN SCHEMA research GRANT SELECT ON TABLES TO robert_ro;
ALTER DEFAULT PRIVILEGES IN SCHEMA guild    GRANT SELECT ON TABLES TO robert_ro;
ALTER DEFAULT PRIVILEGES IN SCHEMA jobs     GRANT SELECT ON TABLES TO robert_ro;

\echo 'init_db.sql complete — users and schemas created'
