"""Run in candidate image with --network=none; only unittest/installed runtime deps.

Creates disposable synthetic canonical data. Never accepts runtime paths or DSNs.
History is used only to PREPARE fixture data, then forbidden during startup.
"""
import json
from pathlib import Path
import socket
import sqlite3
import tempfile
import unittest
from unittest.mock import patch


class CandidateSmoke(unittest.TestCase):
    def test_factory_canonical_readback_restart_and_pending_preservation(self):
        from core.canonical_json import digest
        from domains.cos.history import History
        from domains.cos.binding import BindingStore
        from services.agent_terminal_return import startup
        from services.partnership_tasks.terminal_return import text
        from services.agent_terminal_return.__main__ import application
        with patch.dict('os.environ',{},clear=True):
            with self.assertRaisesRegex(ValueError,'disabled'):application()
        with tempfile.TemporaryDirectory(prefix='terminal-smoke-') as temp:
            root=Path(temp);history=History(root/'conversations','dev')
            cid=history.create('Synthetic smoke')['conversation_id'];tid='t-000000000001'
            def send(t):return dict(schema='minimoi.cos.send/1',conversation_id=cid,turn_id=t,text='Synthetic',channel='web')
            history.begin(send(tid));history.answer(cid,tid,'Synthetic result')
            (history.root/'notes').mkdir(exist_ok=True)
            lane=root/'lane';lane.mkdir();state=root/'attempts';state.mkdir()
            binding=root/'binding.sqlite'
            with sqlite3.connect(binding) as db:
                db.executescript('''CREATE TABLE bindings(principal,origin,source_ref,run_id,turn_id,runtime_instance);
                CREATE TABLE terminal_audit_runs(run_id,valid); CREATE TABLE terminal_runs(run_id,valid);
                CREATE TABLE return_runtime_settlements(instance_id);
                CREATE TABLE depth_continuations(turn_id,old_run,state,new_run);''')
                db.execute('INSERT INTO bindings VALUES(?,?,?,?,?,?)',('synthetic-owner','owner',json.dumps(dict(conversation_id=cid,turn_id=tid)),'run','turn','boot'))
                db.execute('INSERT INTO terminal_audit_runs VALUES(?,1)',('run',))
            source=dict(store='cos-history',id=cid+':'+tid,position=1)
            status=dict(task_id='TK-smoke',state='failed',revision=4,fence_generation=1,recorded_at='2026-11-11T01:00:00+00:00')
            bound=dict(status=status,source_event_id='SE-smoke',source_ref=source,principal='synthetic-owner',environment='dev',data_scope='personal')
            op='OB-publish-'+digest(bound)[7:47]
            packet=dict(bound,kind='task_terminal_status',task_id='TK-smoke',lead='cos',conversation_id=cid,source_turn_id=tid,
                store='cos-history',id='consult:'+op,created_at=status['recorded_at'],result_digest=digest(status),fence_generation=1,text=text(status))
            row=dict(operation_id=op,operation='publish_return',destination='lead_publication',packet=packet,bundle_digest=digest(packet),
                task_id='TK-smoke',state='attempted',attempts=[dict(observation='attempted')])
            env=dict(TERMINAL_RETURN_ENABLED='1',TERMINAL_RETURN_LEAD='cos',TERMINAL_RETURN_ENVIRONMENT='dev',
                TERMINAL_RETURN_PRINCIPAL='synthetic-owner',TERMINAL_RETURN_STATE_DIR=str(state),
                TERMINAL_RETURN_TASKS_URL='http://tasks.invalid',TERMINAL_RETURN_OWNER_ACCESS_URL='http://access.invalid',
                TERMINAL_RETURN_COS_CONVERSATIONS=str(history.base),TERMINAL_RETURN_COS_BINDINGS=str(binding),
                TERMINAL_RETURN_OWNER_ACCOUNTS='synthetic-owner',COS_LEAD_WAKE='1',COS_STORE_ENVIRONMENT='dev',COS_EXECUTION_LANE_DIR=str(lane))
            for name in ('INGRESS','READ','ACCESS'):
                path=root/name;path.write_text('synthetic-'+name);path.chmod(0o600)
                env['TERMINAL_RETURN_'+name+'_TOKEN_FILE']=str(path)
            class Reader:
                def __init__(self,url,token):
                    assert url=='http://tasks.invalid' and token()=='synthetic-READ'
                def get(self,kind,key):
                    if kind=='outbox' and key==op:return row
                    if kind=='source_event' and key=='SE-smoke':return dict(source=source,data_scope='personal',provenance=dict(origin='platform'))
                    raise AssertionError('unscoped read')
            def access(url,token):
                assert url=='http://access.invalid' and token()=='synthetic-ACCESS'
                return lambda:True
            def request(client,action):
                body=dict(operation_id=op,attempt=1)
                if action=='deliver':body.update(task_id='TK-smoke',kind='task_terminal_status',payload_digest=digest(packet))
                return client.post('/internal/lead-return/v1/publication/'+action,json=body,headers={'Authorization':'Bearer synthetic-INGRESS'})
            with patch.object(startup,'TaskClient',Reader),patch.object(startup,'AccessClient',access),patch.object(History,'_recover_locked',side_effect=AssertionError('recovery')),patch.object(BindingStore,'__init__',side_effect=AssertionError('binding lifecycle')):
                client=startup.build(env).test_client();self.assertEqual(client.get('/healthz').status_code,200)
                # Absence fences persist across app restart, using the real Inbox.
                self.assertEqual(request(client,'lookup').json,{'state':'absent'})
                client=startup.build(env).test_client();self.assertEqual(request(client,'deliver').status_code,409)
                row['attempts'].append(dict(observation='attempted'))
                # A new authorized attempt must use its own number.
                response=client.post('/internal/lead-return/v1/publication/deliver',json=dict(operation_id=op,attempt=2,
                    task_id='TK-smoke',kind='task_terminal_status',payload_digest=digest(packet)),headers={'Authorization':'Bearer synthetic-INGRESS'})
                self.assertEqual(response.status_code,200)
                client=startup.build(env).test_client()
                observed=client.post('/internal/lead-return/v1/publication/lookup',json=dict(operation_id=op,attempt=2),
                    headers={'Authorization':'Bearer synthetic-INGRESS'})
                self.assertEqual(observed.json,dict(state='applied',**response.json))
            notes=history.turns(cid)['notes'];self.assertEqual(len(notes),1);self.assertEqual(notes[0]['text'],text(status))
            history.begin(send('t-000000000002'))
            path=history.root/'turns'/(cid+'.jsonl');before=path.read_bytes()
            with patch.object(startup,'TaskClient',Reader),patch.object(startup,'AccessClient',access),patch.object(History,'_recover_locked',side_effect=AssertionError('recovery')):
                client=startup.build(env).test_client()
                self.assertEqual(client.get('/healthz').status_code,200)
                blocked=client.post('/internal/lead-return/v1/publication/deliver',json=dict(operation_id=op,attempt=2,
                    task_id='TK-smoke',kind='task_terminal_status',payload_digest=digest(packet)),headers={'Authorization':'Bearer synthetic-INGRESS'})
                self.assertEqual(blocked.status_code,503)
            self.assertEqual(path.read_bytes(),before)


if __name__=='__main__':
    # In-process guard supplements mandatory container --network=none.
    with patch.object(socket.socket,'connect',side_effect=AssertionError('network disabled')),patch.object(socket,'create_connection',side_effect=AssertionError('network disabled')):
        unittest.main()
