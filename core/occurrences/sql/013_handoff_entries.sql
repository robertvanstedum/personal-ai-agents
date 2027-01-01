-- Pillar 2 cube, Phase 1 (INIT-2026-0038; contracts section 2): a dated entry of a handoff file is an entry of the record, so a
-- clearance written only there can be found (core/occurrences/handoffs.py). Widens two lists of allowed words. Safe to re-run.
BEGIN;
ALTER TABLE guild.occurrences DROP CONSTRAINT IF EXISTS occurrences_source_check;
ALTER TABLE guild.occurrences ADD CONSTRAINT occurrences_source_check CHECK (source IN
    ('exchange', 'note', 'file', 'presence', 'release', 'job', 'guard', 'backup', 'session-note', 'status', 'handoff'));
ALTER TABLE guild.occurrences DROP CONSTRAINT IF EXISTS occurrences_sort_check;
ALTER TABLE guild.occurrences ADD CONSTRAINT occurrences_sort_check CHECK (sort IN
    ('message', 'note', 'file revision', 'run result', 'presence', 'release', 'job health', 'guard result',
     'backup result', 'status', 'handoff entry'));
COMMIT;
