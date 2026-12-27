"""INIT-2026-0036 Language. Partner images must load the clients without specialist storage."""
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def test_scheduler_client_imports_without_either_specialist():
    """Reject any eager import of specialist-only files in a new scheduler process."""
    subprocess.run([sys.executable, "-IB", "-c", """
import sys
sys.path.insert(0,sys.argv[1])
sys.modules['domains.german'] = sys.modules['domains.portuguese'] = None
from core.domain_operations.tutor_sources import TutorSource
from core.domain_operations.partner_tutor import PartnerTutor
from core.domain_operations.tutor_api import TutorClient
""", str(ROOT)], check=True, timeout=15)


def test_tutor_inventory_needs_a_real_adapter():
    """A catalogue or policy entry alone gives neither a private tool nor a grant."""
    from core.mc_tools import availability
    from core.mc_tools.service import ToolService
    names = {"minimoi_tutor_save", "minimoi_tutor_read"}
    service = ToolService(lambda: None, principal="fixture", environment="staging")
    result = availability.snapshot(service, names, names)
    assert all(result[t]["state"] == "disabled" for t in names)
    manifest = json.loads((ROOT / "domains/guild/manifest.json").read_text())
    assert {c["mc_tool"] for c in manifest["capabilities"] if c["id"].startswith("tutor.")} == names


def test_mc_tutor_selection_is_operation_specific():
    import pytest
    from core.mc_tools.catalogue import validate, ArgumentsRefused
    ref = dict(installation="one", environment="staging", domain="german", kind="exc", platform_id="example")
    opening = dict(operation="open", language="german", reference=ref)
    saving = dict(operation="save", language="portuguese", turn_quotes=["Bom dia"], correction_quote="please correct")
    assert validate("minimoi_tutor_read", opening) == opening
    assert validate("minimoi_tutor_save", saving) == saving
    for args in (dict(opening, operation="find"), dict(opening, reference="example"),
                 dict(opening, query_quote="invoice"), dict(operation="practice", language="german")):
        with pytest.raises(ArgumentsRefused):
            validate("minimoi_tutor_read", args)
