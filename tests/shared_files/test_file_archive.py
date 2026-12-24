from dataclasses import replace
from cryptography.fernet import Fernet, InvalidToken
import pytest
from test_file_receipts import case,send
from core.shared_files.archive import archive,recover
from core.shared_files.dropbox_adapter import Gap


class Vault:
    def __init__(self):
        self.objects={}
    def create(self,name,data):
        assert name not in self.objects
        self.objects[name]=data
        return 'v1'
    def read(self,name,version):
        assert version=='v1'
        return self.objects[name]


def populate(case):
    source,setup=case
    a=setup()
    for data in (b'first',b'second',b'third',None):
        send(source,a,data)
    a.receipts.seal('cursor-4',4)
    assert a.poll()==60
    return a


def test_offline_restore(case):
    a=populate(case)
    vault=Vault()
    key=Fernet.generate_key()
    receipt=archive(a,vault.create,vault.read,key)
    refs=[r[0] for r in a.db.execute('select ref from versions order by seq')]
    folder=a.folder
    a.db.close()
    a.receipts.db.close()
    a.transport=None
    doc=recover(vault.read,receipt,key,'fixture',folder)
    assert [r['ref'] for r in doc['rows']]==refs
    assert [r['bytes'] for r in doc['rows']]==['Zmlyc3Q=','c2Vjb25k','dGhpcmQ=',None]
    assert 'grants' not in doc
    with pytest.raises(Gap):recover(vault.read,receipt,key,'other',folder)
    with pytest.raises(Gap):recover(vault.read,receipt,key,'fixture',replace(folder,folder_id='other'))
    with pytest.raises(InvalidToken):recover(vault.read,receipt,Fernet.generate_key(),'fixture',folder)
    vault.objects[receipt.key]+=b'x'
    with pytest.raises(Gap):recover(vault.read,receipt,key,'fixture',folder)


@pytest.mark.parametrize('fault',['missing','tamper','unversioned','outage','readback','race'])
def test_no_false_receipt(case,fault):
    a=populate(case)
    v=Vault()
    if fault=='missing':a.db.execute('delete from versions where seq=2')
    if fault=='tamper':a.db.execute("update versions set payload=x'78' where seq=2")
    a.db.commit()
    def put(name,data):
        if fault=='unversioned':return 'null'
        if fault=='outage':raise OSError
        if fault=='race':send(a.transport,a,b'late')
        return v.create(name,data)
    def read(name,version):
        if fault=='readback':return b'damaged'
        return v.read(name,version)
    with pytest.raises((Gap,OSError)):archive(a,put,read,Fernet.generate_key())
    if fault in ('missing','tamper'):assert not v.objects


@pytest.mark.parametrize('fault',['owner','folder','both','late'])
def test_binding(case,fault):
    a=populate(case)
    v=Vault()
    if fault=='owner':a.broker.owner='other'
    if fault=='folder':a.folder=replace(a.folder,folder_id='other')
    if fault=='both':a.broker.owner=a.receipts.owner='other'
    def read(name,version):
        if fault=='late':a.broker.owner='other'
        return v.read(name,version)
    with pytest.raises(Gap):archive(a,v.create,read,Fernet.generate_key())
    if fault!='late':assert not v.objects
