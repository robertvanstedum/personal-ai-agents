"""Replace functions transactionally. No automatic migration at service startup."""
from hashlib import sha256
from importlib.resources import files
from pathlib import Path
import re

from . import transaction

V1_SHA = "0312f7fff24f678160f6da5ef2e94b7382d0c4fc4155e732c95bcee96e13bb56"


def _functions(source):
    return {m[1]: (m[0], m[2]) for m in re.finditer(
        r"CREATE FUNCTION coordination\.(\w+)\(.*?AS \$\$(.*?)\$\$;", source, re.S)}


def migrate(dsn, baseline, *, rollback=False):
    raw = Path(baseline).read_bytes()
    if sha256(raw).hexdigest() != V1_SHA:
        raise ValueError("Expected the original 1.0.0 schema.sql")
    original = _functions(raw.decode())
    candidate = _functions(files(__package__).joinpath("schema.sql").read_text())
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
        for definition, _ in after.values():
            cur.execute(definition.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1))
