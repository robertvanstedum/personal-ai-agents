"""Run with Python containing python-pptx, python-docx, openpyxl and reportlab."""
from pathlib import Path
from tempfile import TemporaryDirectory
from cryptography.fernet import Fernet
from core.shared_files.broker import Broker, Context, uid
from core.shared_files.providers import snapshot, restore


def test_f10():
    try:
        from core.shared_files.artifacts import generate, reopen
    except ImportError:
        if __name__=="__main__":
            raise
        import pytest
        pytest.skip("Use the separate Office runtime for this test")
    broker = Broker(owner="fixture")
    mc, cos = Context("MC", owner='fixture'), Context("CoS", owner='fixture')
    refs = (broker.draft.ref,broker.private.ref)
    text = " / ".join(broker.read(mc,ref).text().split()[0] for ref in refs)
    try:
        broker.save(mc,uid(),b"restricted",space="Planning",name="test.md",sources=refs)
    except PermissionError:
        pass
    else:
        raise AssertionError("Broader output accepted")
    checks = []
    for extension in ("pptx","docx","xlsx","pdf"):
        output = broker.save(mc,uid(),generate(extension,text),space="Professional",
                             name="Brief."+extension,sources=refs)
        checks.append((output.ref,extension,text))
        if extension == "pptx":
            revised = broker.save(cos,uid(),generate(extension,text+" revised"),base=output.ref)
            assert revised.sources==refs and revised.parent==output.ref
            checks.append((revised.ref,extension,text+" revised"))
    broker.grant("MC","Planning",set())
    for ref,_,_ in checks:
        assert not broker.search(mc,ref)
        assert not broker.search(Context("CoS", owner='fixture',private=False),ref)
    with TemporaryDirectory() as directory:
        key=Fernet.generate_key()
        path=Path(directory)/"history"
        snapshot(broker,key,path)
        del broker
        recovered=restore(key,path)
        for ref,extension,expected in checks:
            assert reopen(extension,recovered[ref].data)==expected


if __name__=="__main__":
    test_f10()
    print("F10 synthetic pass. PPTX v1/v2, DOCX, XLSX and PDF reopened from independent snapshot.")
