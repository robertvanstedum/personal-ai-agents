"""Actual canonical MC status delivery through existing host and disposable PG."""
import sys
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'mc_tools'))
import test_lead_return_host_postgres as fixture
from core.canonical_json import digest
from core.lead_wake.publication import Publication
from core.lead_wake.inbox import Inbox
from services.partnership_tasks.terminal_return import text


class TerminalMC(fixture.ReturnPublication):
    def test_terminal_status_exact_canonical_delivery(self):
        status=dict(task_id='TK-terminal-mc',state='failed',revision=4,fence_generation=1,
                    recorded_at='2026-11-11T01:00:00+00:00')
        source=self.packet['source_ref']
        binding=dict(status=status,source_event_id='SE-terminal',source_ref=source,principal=fixture.OWNER,
                     environment='dev',data_scope='personal')
        op='OB-publish-'+digest(binding)[7:47]
        cid,tid=source['id'].split(':')
        packet=dict(binding,kind='task_terminal_status',task_id=status['task_id'],lead='mc',conversation_id=cid,
            source_turn_id=tid,store='mc-floor',id='consult:'+op,created_at=status['recorded_at'],
            result_digest=digest(status),fence_generation=1,text=text(status))
        row=dict(operation_id=op,operation='publish_return',destination='lead_publication',packet=packet,
                 bundle_digest=digest(packet),task_id=status['task_id'],state='attempted',attempts=[{'observation':'attempted'}])
        reader=SimpleNamespace(get=lambda kind,key:row if kind=='outbox' else
            dict(source=source,data_scope='personal',provenance={'origin':'platform'}))
        inbox=Inbox(Path(self.tmp.name)/'terminal.sqlite',lambda _:None)
        dest=Publication(journal=inbox,reader=reader,host=self.host,principal=fixture.OWNER,lead='mc',environment='dev')
        args=dict(task_id=status['task_id'],kind='task_terminal_status',attempt=1)
        first=dest.deliver(op,row['bundle_digest'],**args)
        self.assertEqual(dest.deliver(op,row['bundle_digest'],**args),first)
        self.assertEqual(dest.lookup(op,attempt=1),dict(state='applied',**first))
        self.assertEqual(self.notes.get_note(packet['id'])['text'],packet['text'])
        self.assertEqual(self.one('SELECT count(*) FROM guild.floor_messages WHERE request_id=%s',(packet['id'],))[0],1)
        self.host.access=lambda _:False
        with self.assertRaises(PermissionError):dest.lookup(op,attempt=1)
