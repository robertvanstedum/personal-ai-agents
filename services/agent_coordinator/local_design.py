"""Bounded read-only projection of the existing canonical working-document journal.

Uses the journal's validator and exact retained bytes; writes no cache or shadow
artifact store. Scope comes exclusively from trusted coordinator configuration.
"""
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path

from core.work_artifacts import ID, _rows, _ref, Store
from core.workshop_journal.journal import scan_bytes
from .job_start_resolver import bounded_read
from .local_gate import file_lock


@contextmanager
def design_guard(config, artifact_id, revision):
    if config.artifact_root is None or not ID.fullmatch(artifact_id) or type(revision) is not int:
        raise ValueError('local design source unavailable')
    partition = json.dumps([config.principal,config.environment,config.artifact_scope],separators=(',',':'))
    root = Path(config.artifact_root)/('wa-'+hashlib.sha256(partition.encode()).hexdigest()[:28])
    if root.resolve(strict=True) != root:
        raise ValueError('canonical artifact root required')
    # The same lock used by the canonical journal writer; no tail repair here.
    with file_lock(str(root/'.lock'),config.lock_timeout_s,create=False):
        scan = scan_bytes(bounded_read(root/'events.jsonl',2*1024*1024),deep=True)
        if scan.problems or scan.tail:
            raise ValueError('incomplete canonical design journal')
        rows = [e for e in _rows(scan.events) if e['item']=='spec:'+artifact_id]
        if not rows:
            yield {'status':'not_found'}
            return
        selected = next((e for e in rows if _ref(e)['edition']==revision),None)
        if selected is None:
            yield {'status':'revision_not_found'}
            return
        digest = _ref(selected)['sha256']
        retained = bounded_read(root/'artifacts'/'sha256'/digest,128*1024)
        if hashlib.sha256(retained).hexdigest()!=digest:
            raise ValueError('retained design mismatch')
        doc = json.loads(retained)
        if doc['binding'] != {'principal':config.principal,'environment':config.environment,'scope':config.artifact_scope}:
            raise PermissionError('design partition mismatch')
        current = _ref(rows[-1])['edition']
        yield {**Store._summary(selected),'status':'found','content':doc['content'],
                'superseded':revision!=current,'current_revision':current}


def read_design(config, artifact_id, revision):
    with design_guard(config,artifact_id,revision) as doc:
        return doc
