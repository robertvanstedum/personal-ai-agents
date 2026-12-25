from base64 import b64decode
from cryptography.fernet import Fernet
from core.shared_files.archive import archive,recover
from test_file_archive import Vault
from test_resolver import case


def test_resolve_then_recover(case):
    a,emit,bind,active,restart,clock=case
    refs=[]
    for i,value in enumerate((b'one',b'two',b'three')):
        if i:
            emit(value)
            assert a.poll()==60
        lead=bind('MC',restart())
        other=bind('CoS',restart())
        hit,=lead.find('brief')
        assert other.find('brief')==(hit,)
        assert lead.read(hit.reference)==other.read(hit.reference)==value
        refs.append(hit.reference)
    emit(None)
    assert a.poll()==60
    assert not lead.find('brief') and not other.find('brief')
    vault=Vault()
    key=Fernet.generate_key()
    receipt=archive(a,vault.create,vault.read,key)
    folder=a.folder
    a.transport.content.clear()
    a.transport.events.clear()
    a.db.close()
    a.receipts.db.close()
    rows=recover(vault.read,receipt,key,'fixture',folder)['rows']
    assert [r['ref'] for r in rows[:-1]]==refs
    assert [b64decode(r['bytes']) for r in rows[:-1]]==[b'one',b'two',b'three']
    assert rows[-1]['metadata']['deleted'] and rows[-1]['bytes'] is None
