"""Production's compose file switches the whole Agent Cube on (the owner, 1 January 2027)."""
import re
from pathlib import Path

import yaml

SERVICES = yaml.safe_load((Path(__file__).resolve().parents[2] / "docker-compose.prod.yml").read_text())["services"]
BOTH = {"OCCURRENCES", "CUBE_WHERE", "CUBE_TURNS", "CUBE_JUDGMENTS"}


def defaults(service):
    found = {}
    for line in SERVICES[service]["environment"]:
        name, _, value = line.partition("=")
        if m := re.fullmatch(r"\$\{" + name + r":-(.*)\}", value):
            found[name.removeprefix("MINIMOI_")] = m.group(1)
    return found


def test_everything_is_on_and_a_protection_waits_for_its_file():
    portal, cos = defaults("portal"), defaults("cos-scheduler")
    assert {n for n in portal if n.startswith("CUBE_") and portal[n] == "1"} | {"OCCURRENCES"} == BOTH | {
        "CUBE_PRODUCERS", "CUBE_OBLIGATIONS", "CUBE_STATUS", "CUBE_HANDOFFS", "CUBE_NOTIFY"}
    assert all(portal[n] == cos[n] == "1" for n in BOTH) and not {n for n in cos if n.startswith("CUBE_")} - BOTH
    assert portal["MEETING_WORK"] == portal["MEETING_FILES"] == "1"
    # A named file that is missing stops all work (core/stop.py), so a host names them only once they are made.
    assert all(d[n] == "" for d in (portal, cos) for n in ("STOP_FILE", "GRANT_WITNESS_FILE"))


def test_only_the_portal_may_write_the_witness_and_nobody_the_stop_file():
    writes = {(name, v.split(":")[-2 if v.endswith(":ro") else -1]) for name, s in SERVICES.items()
              for v in s.get("volumes", []) if isinstance(v, str) and "/cube-" in v and not v.endswith(":ro")}
    assert writes == {("portal", "/run/cube-witness")}


def test_recall_only_for_partners():
    """P2-01. Only the two kept owner paths get the production reader. The record switch stays independent."""
    assert {n for n, spec in SERVICES.items() if isinstance(spec.get("environment"), list)
            and defaults(n).get("P2_RECALL") == "1"} == {"portal", "cos-scheduler"}
