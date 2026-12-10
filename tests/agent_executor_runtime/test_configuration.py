"""Private installation input tests, no credential/provider or host operations."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import pytest
from services.agent_executor_runtime.configuration import private_bytes,reference,decode,RuntimeRefused
from tests.agent_executor_runtime.test_reviewer_install import trusted_directory


@pytest.fixture
def private():
    """Not tmp_path: on Linux it is under /tmp, which anyone can write to, so the loaders rightly refuse it."""
    path=trusted_directory();yield path;shutil.rmtree(path)


def test_private_file_bounds_permissions_and_exact_digest(private):
    path=private/'input';path.write_bytes(b'private fixture');path.chmod(0o400)
    ref={'path':str(path),'sha256':hashlib.sha256(path.read_bytes()).hexdigest()}
    assert reference(ref)==b'private fixture'
    with pytest.raises(RuntimeRefused):private_bytes(str(path),limit=2)
    path.chmod(0o644)
    with pytest.raises(RuntimeRefused):reference(ref)


def test_symlink_hardlink_and_fifo_never_read(private):
    target=private/'target';target.write_bytes(b'fixture');target.chmod(0o400)
    alias=private/'alias';alias.symlink_to(target)
    with pytest.raises(OSError):private_bytes(str(alias))
    alias.unlink();os.link(target,alias)
    with pytest.raises(RuntimeRefused):private_bytes(str(alias))
    fifo=private/'fifo';os.mkfifo(fifo,0o600)
    with pytest.raises(RuntimeRefused):private_bytes(str(fifo))


def test_duplicate_keys_and_nonfinite_numbers_refuse():
    for data in (b'{"role":1,"role":2}',b'{"limit":NaN}'):
        with pytest.raises(RuntimeRefused):decode(data)


def test_changed_file_digest_refuses(private):
    path=private/'input';path.write_bytes(b'original');path.chmod(0o600)
    ref={'path':str(path),'sha256':hashlib.sha256(b'original').hexdigest()}
    path.write_bytes(b'changed')
    with pytest.raises(RuntimeRefused):reference(ref)


def test_full_configuration_pins_existing_canonical_journal_and_each_file(private):
    from uuid import uuid4
    from services.agent_executor_runtime.configuration import FILES,SCHEMA,OPERATION,TRANSPORT,load
    root=private
    journal=root/'canonical';journal.mkdir(mode=0o700);(journal/'journal').mkdir(mode=0o700)
    st=journal.stat();files={}
    for name in FILES:
        p=root/(name+'.json');p.write_bytes(b'{}');p.chmod(0o400)
        files[name]={'path':str(p),'sha256':hashlib.sha256(b'{}').hexdigest()}
    doc=dict(schema=SCHEMA,installation='installation',environment='dev',restore_epoch=str(uuid4()),
        principal='principal',data_scope='personal',host_id='host',operator_id='operator',
        database_dsn_file=str(root/'private-dsn'),journal={'path':str(journal),'device':st.st_dev,'inode':st.st_ino},
        files=files,operation=OPERATION,transport_ref=TRANSPORT,output_limit_bytes=1024,clock_bound_s=.1)
    p=root/'runtime.json';p.write_text(json.dumps(doc));p.chmod(0o400)
    config=load(str(p));assert config.path('host')==str(root/'host.json')
    journal.rename(root/'original');journal.mkdir(mode=0o700);(journal/'journal').mkdir(mode=0o700)
    with pytest.raises(RuntimeRefused):config.verify()


@pytest.mark.parametrize('mode',[0o777,0o770,0o1777])
def test_writable_ancestor_refused_even_when_final_directory_and_file_are_private(private,mode):
    ancestor=private/'replaceable';ancestor.mkdir(mode=0o700);ancestor.chmod(mode)
    final=ancestor/'private-root';final.mkdir(mode=0o700)
    p=final/'configuration';p.write_bytes(b'private fixture');p.chmod(0o400)
    with pytest.raises(RuntimeRefused,match='runtime_untrusted_path_ancestor'):
        private_bytes(str(p))
