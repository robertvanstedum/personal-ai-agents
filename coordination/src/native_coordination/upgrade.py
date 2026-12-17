"""Replace functions transactionally. No automatic migration at service startup."""
from hashlib import md5, sha256
from importlib.resources import files
from pathlib import Path
import re

from . import transaction

V1_SHA = "0312f7fff24f678160f6da5ef2e94b7382d0c4fc4155e732c95bcee96e13bb56"
V11_SHA = "c0b3c35493ae7596638fcdce7d3710d36fd150e1b4003d4a5e321cefa9eb64dd"
V2_SHA = "a59439fb19bef1af0ebd26fc18e5f61ebce19a32b5ffe5d04e2235e919d4a42a"
V21_SHA = "a28098f8164a56e7ea83767b504418e97ed15177bfc61c9b78f03689f8647456"
BASELINES = {V1_SHA: "1.0.0", V11_SHA: "1.1.0rc1", V2_SHA: "2.0.0", V21_SHA: "2.1.0"}

# What 1.x functions would misread. An outcome alone is not here: the accepted phase already carries it.
NEWER_DATA = """SELECT EXISTS (SELECT FROM coordination.addition)
    OR EXISTS (SELECT FROM coordination.work WHERE piece IS NOT NULL OR correction IS NOT NULL)
    OR EXISTS (SELECT FROM coordination.event WHERE action='send_back')"""


def _functions(source):
    return {m[1]: (m[0], m[2]) for m in re.finditer(
        r"CREATE FUNCTION coordination\.(\w+)\(.*?AS \$\$(.*?)\$\$;", source, re.S)}


def _additive(source):
    return source.split("-- upgrade:additive:begin\n", 1)[1].split("-- upgrade:additive:end", 1)[0]


def script(baseline, *, rollback=False):
    """The same step as one SQL script, for an owner who can reach the database only through psql. Run it in a
    single transaction with ON_ERROR_STOP. It refuses unless the installed functions are exactly the expected ones."""
    raw = Path(baseline).read_bytes()
    if BASELINES.get(sha256(raw).hexdigest()) not in ("2.0.0", "2.1.0"):
        raise ValueError("A script is offered from 2.x only")
    source = files(__package__).joinpath("schema.sql").read_text(encoding="utf8")
    original, candidate = _functions(raw.decode()), _functions(source)
    before, after = (candidate, original) if rollback else (original, candidate)
    expected = ",".join(f"('{name}','{md5(body.encode()).hexdigest()}')" for name, (_, body) in sorted(before.items()))
    parts = [f"""DO $check$ BEGIN
    IF (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON p.pronamespace=n.oid
        WHERE n.nspname='coordination' AND p.proowner=current_user::regrole AND p.prosecdef
          AND (p.proname::text, md5(p.prosrc)) IN ({expected})) <> {len(before)}
    THEN RAISE EXCEPTION 'Wrong version, changed functions or wrong installer'; END IF;
END $check$;""", "LOCK TABLE coordination.route, coordination.work, coordination.event IN ACCESS EXCLUSIVE MODE;"]
    if not rollback:
        parts.append(_additive(source))
    parts += [definition.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1) for definition, _ in after.values()]
    return "\n".join(parts) + "\n"


def migrate(dsn, baseline, *, rollback=False):
    """Move between an installed earlier version and this one. The baseline file names the installed version."""
    raw = Path(baseline).read_bytes()
    if sha256(raw).hexdigest() not in BASELINES:
        raise ValueError("Expected the schema.sql of an earlier version")
    original = _functions(raw.decode())
    source = files(__package__).joinpath("schema.sql").read_text(encoding="utf8")
    candidate = _functions(source)
    if set(original) != {"apply_v1", "read_v1", "inbox_v1"} or set(original) != set(candidate):
        raise ValueError("Unexpected function set")
    before, after = (candidate, original) if rollback else (original, candidate)
    with transaction(dsn) as cur:
        cur.execute("LOCK TABLE coordination.route, coordination.work, coordination.event IN ACCESS EXCLUSIVE MODE")
        cur.execute("""SELECT p.proname,p.prosrc FROM pg_proc p JOIN pg_namespace n ON p.pronamespace=n.oid
            WHERE n.nspname='coordination' AND p.proowner=current_user::regrole AND p.prosecdef""")
        installed = cur.fetchall()
        if len(installed) != len(before) or dict(installed) != {k:v[1] for k,v in before.items()}:
            raise ValueError("Wrong version, changed functions or wrong installer")
        if rollback and BASELINES[sha256(raw).hexdigest()].startswith("1."):
            cur.execute(NEWER_DATA)
            if cur.fetchone()[0]:
                raise ValueError("Data written by 2.0 exists; an older version would misread it")
        if not rollback:
            cur.execute(_additive(source))  # new columns and table only; idempotent, kept on rollback
        for definition, _ in after.values():
            cur.execute(definition.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1))
