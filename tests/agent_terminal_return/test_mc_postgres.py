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


class CompanionMC(fixture.ReturnPublication):
    def test_companion_mc_http_restart_and_current_access(self):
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
        def scoped_read(kind,key):
            if (kind,key)==('outbox',op):return row
            if (kind,key)==('source_event','SE-terminal'):
                return dict(source=source,data_scope='personal',provenance={'origin':'platform'})
            raise AssertionError('unscoped fixture read')
        reader=SimpleNamespace(get=scoped_read)
        from services.agent_terminal_return.startup import build
        from unittest.mock import patch
        state=Path(self.tmp.name)/'receiver';state.mkdir()
        env=dict(TERMINAL_RETURN_ENABLED='1',TERMINAL_RETURN_LEAD='mc',TERMINAL_RETURN_ENVIRONMENT='dev',
            TERMINAL_RETURN_PRINCIPAL=fixture.OWNER,TERMINAL_RETURN_STATE_DIR=str(state),
            TERMINAL_RETURN_TASKS_URL='http://tasks.invalid',TERMINAL_RETURN_OWNER_ACCESS_URL='http://access.invalid',
            TERMINAL_RETURN_MC_GUILD_DIR=self.tmp.name,TERMINAL_RETURN_MC_BASE_FLOOR='return-test')
        for key,value in [('INGRESS_TOKEN','synthetic-terminal'),('READ_TOKEN','synthetic-read'),
                          ('ACCESS_TOKEN','synthetic-access'),('MC_DSN',fixture.DSN)]:
            path=state/key;path.write_text(value);path.chmod(0o600)
            env['TERMINAL_RETURN_'+key+'_FILE']=str(path)
        allowed=[True]
        def tasks(url,token):
            self.assertEqual(url,'http://tasks.invalid');self.assertEqual(token(),'synthetic-read')
            return reader
        def access(url,token):
            self.assertEqual(url,'http://access.invalid');self.assertEqual(token(),'synthetic-access')
            return lambda:allowed[0]
        def client():
            with patch('services.agent_terminal_return.startup.TaskClient',tasks),patch('services.agent_terminal_return.startup.AccessClient',access):
                return build(env).test_client()
        headers={'Authorization':'Bearer synthetic-terminal'}
        body=dict(operation_id=op,payload_digest=row['bundle_digest'],task_id=status['task_id'],kind='task_terminal_status',attempt=1)
        c=client();first=c.post('/internal/lead-return/v1/publication/deliver',json=body,headers=headers)
        self.assertEqual(first.status_code,200)
        c=client()
        self.assertEqual(c.post('/internal/lead-return/v1/publication/deliver',json=body,headers=headers).json,first.json)
        lookup=dict(operation_id=op,attempt=1)
        self.assertEqual(c.post('/internal/lead-return/v1/publication/lookup',json=lookup,headers=headers).json,dict(state='applied',**first.json))
        self.assertEqual(self.notes.get_note(packet['id'])['text'],packet['text'])
        self.assertEqual(self.one('SELECT count(*) FROM guild.floor_messages WHERE request_id=%s',(packet['id'],))[0],1)
        allowed[0]=False
        self.assertEqual(c.post('/internal/lead-return/v1/publication/lookup',json=lookup,headers=headers).status_code,503)
