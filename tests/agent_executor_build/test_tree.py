"""Pure bounded task-tree fixtures, no repository tests or container execution."""
import os
import time
import pytest
from services.agent_executor_build.tree import Tree,Refused,parts,sha


def test_edits_require_exact_bytes_and_preserve_executable(tmp_path):
    p=tmp_path/'tool.py';p.write_bytes(b'old');p.chmod(0o755)
    with Tree(str(tmp_path)) as tree:
        assert tree.edit('tool.py',b'new',sha(b'old'))==sha(b'new')
        assert p.stat().st_mode&0o111
        with pytest.raises(Refused):tree.edit('tool.py',b'replace',sha(b'old'))
        assert tree.edit('added',b'added','absent')==sha(b'added')
        with pytest.raises(Refused):tree.edit('added',b'replace','absent')
        tree.delete('added',sha(b'added'));assert not (tmp_path/'added').exists()
        assert [(e.path,e.content) for e in tree.snapshot(deadline=time.monotonic()+2)]==[('tool.py',b'new')]


@pytest.mark.parametrize('path',['../outside','a/../outside','/outside','.git/config','a/.GiT/config','a//b','a\\b','a\x00b'])
def test_unsafe_paths_refused(path):
    with pytest.raises(Refused):parts(path)


def test_symlink_hardlink_fifo_and_root_swap_refused(tmp_path):
    root=tmp_path/'tree';root.mkdir();outside=tmp_path/'outside';outside.write_bytes(b'outside')
    (root/'link').symlink_to(outside)
    with Tree(str(root)) as tree:
        with pytest.raises((Refused,OSError)):tree.read('link')
        with pytest.raises((Refused,OSError)):tree.edit('link',b'bad','absent')
        (root/'link').unlink();os.link(outside,root/'hard')
        with pytest.raises(Refused):tree.read('hard')
        (root/'hard').unlink();os.mkfifo(root/'fifo')
        with pytest.raises(Refused):tree.read('fifo')
        (root/'fifo').unlink();identity=tree.identity
    root.rename(tmp_path/'original');root.mkdir()
    with pytest.raises(Refused):Tree(str(root),identity=identity)
    assert outside.read_bytes()==b'outside'


def test_only_installer_declared_internal_symlinks_survive_snapshot(tmp_path):
    (tmp_path/'real').write_bytes(b'fixture');(tmp_path/'alias').symlink_to('real')
    with Tree(str(tmp_path)) as tree:
        with pytest.raises(Refused):tree.snapshot(deadline=time.monotonic()+2)
        entries=tree.snapshot(deadline=time.monotonic()+2,symlinks=(('alias','real'),))
        assert entries[0].mode==0o120000 and entries[0].content==b'real'
        (tmp_path/'alias').unlink();(tmp_path/'alias').symlink_to('../outside')
        with pytest.raises(Refused):tree.snapshot(deadline=time.monotonic()+2,symlinks=(('alias','../outside'),))


def test_deadline_and_git_metadata_refused(tmp_path):
    with Tree(str(tmp_path)) as tree:
        with pytest.raises(Refused):tree.snapshot(deadline=time.monotonic()-1)
        (tmp_path/'.git').mkdir()
        with pytest.raises(Refused):tree.snapshot(deadline=time.monotonic()+2)
