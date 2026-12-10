"""Linked parent lifecycle and legacy cutover, actual isolated PostgreSQL."""
from dataclasses import replace
from datetime import timedelta
from uuid import uuid4
import test_agent_directory_postgres as base
from core.minimoi_actions.binding_store import BindingStore
from core.minimoi_actions.bindings import RuntimeIdentity, RuntimeCall
from core.minimoi_actions.context import ActionContext, ActionContractError
from core.minimoi_actions.enrollment import EnrollmentStore, Subject
from core.minimoi_actions.installation import EpochPin, InstallationAuthority


class HookTests(base.DirectoryTests):
    migrations=base.DirectoryTests.migrations+('core/minimoi_actions/sql/008_runtime_enrollment.sql',
                                               'core/minimoi_actions/sql/012_parent_session_links.sql')

    def linked(self):
        parent=self.issue();i=parent.identity
        subject=Subject(self.principal,'task-'+uuid4().hex,'author',i.runtime_id,i.instance_id,i.seat_id,
            i.session_key,'run-a','dispatch-'+uuid4().hex,1,'qual-a','assign-a','policy-a','claude','host-a')
        store=EnrollmentStore(directory=self.d,pin=self.pin)
        with self.connect() as c:
            credential=store.issue(c,self.pin,subject,expires_at=parent.expires_at,
                                   parent_session_id=i.enrollment_session_id)
        return parent,subject,store,credential

    def checked(self,store,credential,subject):
        with self.connect() as c:
            return store.authenticate(c,self.pin,credential.token,principal=subject.principal,
                task_id=subject.task_id,role=subject.role,assignment_ref=subject.assignment_ref,
                policy_version=subject.policy_version)

    def test_parent_linked_task_no_default_bypass_or_revoked_parent(self):
        p,s,store,cred=self.linked();self.assertEqual(self.checked(store,cred,s),s)
        with self.assertRaisesRegex(ActionContractError,'directory_required'):
            self.checked(EnrollmentStore(),cred,s)
        with self.connect() as c:self.d.revoke(c,self.pin,self.principal,p.identity.enrollment_session_id)
        with self.assertRaisesRegex(ActionContractError,'session_unavailable'):self.checked(store,cred,s)
        with self.connect() as c:
            self.assertEqual(EnrollmentStore().read_provenance(c,self.pin,cred.credential_id,
                principal=s.principal,task_id=s.task_id),s)
            EnrollmentStore().revoke(c,self.pin,cred.credential_id)

    def test_parent_scope_expiry_and_immutable_link(self):
        p,s,store,cred=self.linked()
        for who,expiry in ((replace(s,instance_id='different'),p.expires_at),
                           (replace(s,task_id='task-other'),p.expires_at+timedelta(seconds=1))):
            with self.assertRaises(ActionContractError),self.connect() as c:
                store.issue(c,self.pin,who,expires_at=expiry,parent_session_id=p.identity.enrollment_session_id)
        with self.assertRaisesRegex(Exception,'parent_link_immutable'),self.connect() as c,c.cursor() as q:
            q.execute('UPDATE guild.mc_runtime_enrollments SET parent_enrollment_session_id=NULL WHERE credential_id=%s',
                      (cred.credential_id,))

    def test_cutover_refuses_old_unlinked_task_credentials(self):
        p,s,store,cred=self.linked();legacy=EnrollmentStore();other=replace(s,task_id='legacy-'+uuid4().hex)
        with self.connect() as c:old=legacy.issue(c,self.pin,other,expires_at=p.expires_at)
        with self.connect() as c:self.d.activate_cutover(c,self.pin,legacy_drained=True)
        with self.assertRaisesRegex(ActionContractError,'parent_required'):self.checked(legacy,old,other)
        with self.assertRaisesRegex(ActionContractError,'parent_required'),self.connect() as c:
            legacy.issue(c,self.pin,replace(other,task_id='new'),expires_at=p.expires_at)
        self.assertEqual(self.checked(store,cred,s),s)

    def bound(self):
        p,s,_,_=self.linked();i=p.identity
        b=BindingStore(self.connect,directory=self.d,pin=self.pin,principal=self.principal,
            parent_session_id=i.enrollment_session_id,work_kind='task')
        context=ActionContext(self.principal,self.seat,'dev','conversation','turn',s.dispatch_id,
            1,p.expires_at,'policy-a','role-a','private','budget',work_id=s.task_id)
        identity=RuntimeIdentity(i.runtime_id,i.instance_id,i.seat_id,'dev')
        call=RuntimeCall(identity,i.session_key,s.run_id,s.dispatch_id,1)
        registered=b.admit(context,identity,i.session_key);b.bind(registered.context_reference,call)
        return p,b,context,call,registered.context_reference

    def test_binding_parent_lifecycle_no_legacy_escape_closeout_survives(self):
        p,b,context,call,ref=self.bound()
        with b.locked_context(ref,call) as (_,actual):self.assertEqual(actual,context)
        with self.assertRaisesRegex(ActionContractError,'directory_required'):
            with BindingStore(self.connect).locked_context(ref,call):pass
        with self.connect() as c:self.d.revoke(c,self.pin,self.principal,p.identity.enrollment_session_id)
        with self.assertRaisesRegex(ActionContractError,'session_unavailable'):
            with b.locked_context(ref,call):pass
        self.assertTrue(b.end(call.identity,call.session_key,call.dispatch_id,call.generation,cancelled=True))

    def test_binding_explicit_work_kind_cannot_relabel_retained_binding(self):
        p,b,context,call,ref=self.bound()
        alternate=BindingStore(self.connect,directory=self.d,pin=self.pin,principal=self.principal,
            parent_session_id=p.identity.enrollment_session_id,work_kind='agent_request')
        with self.assertRaisesRegex(ActionContractError,'parent_scope'):
            with alternate.locked_context(ref,call):pass

    def test_observation_parent_only_verifier_task_after_restore(self):
        successor=EpochPin(self.pin.installation,self.pin.environment,str(uuid4()))
        with self.connect() as c:InstallationAuthority().rotate(c,self.pin,successor)
        with self.connect() as c:
            p=self.d.enroll(c,successor,self.principal,self.seat,1,session_id=str(uuid4()),runtime_id='observe-'+uuid4().hex,
                instance_id='boot-o',session_key='session-o',host_reference='host-a',expires_at=self.now()+timedelta(seconds=120),observation_only=True)
        i=p.identity
        s=Subject(self.principal,'observe-task','verifier',i.runtime_id,i.instance_id,i.seat_id,
            i.session_key,'run-o','dispatch-o',1,'qual-o','assign-o','policy-a','claude','host-a')
        store=EnrollmentStore(directory=self.d,pin=successor)
        with self.connect() as c:
            cred=store.issue(c,successor,s,expires_at=p.expires_at,parent_session_id=i.enrollment_session_id,observation_only=True)
            self.assertEqual(store.authenticate(c,successor,cred.token,principal=s.principal,task_id=s.task_id,
                role=s.role,assignment_ref=s.assignment_ref,policy_version=s.policy_version,mode='reconcile'),s)
        with self.connect() as c:InstallationAuthority().activate(c,successor)
        with self.assertRaisesRegex(ActionContractError,'observation_only'),self.connect() as c:
            store.authenticate(c,successor,cred.token,principal=s.principal,task_id=s.task_id,
                role=s.role,assignment_ref=s.assignment_ref,policy_version=s.policy_version)

    def test_old_unlinked_binding_denied_after_explicit_drained_cutover(self):
        legacy=BindingStore(self.connect)
        identity=RuntimeIdentity('legacy-'+uuid4().hex,'boot-l','legacy-seat','dev')
        dispatch='legacy-'+uuid4().hex
        context=ActionContext(self.principal,'legacy-seat','dev','conversation','turn',dispatch,1,
            self.now()+timedelta(seconds=120),'policy-a','role-a','private','budget')
        call=RuntimeCall(identity,'legacy-session','run-l',dispatch,1)
        # No other installation may have activated an environment-wide cutover
        # in this test database: use prod for this independent legacy scenario.
        prod=EpochPin('prod-'+uuid4().hex,'prod',str(uuid4()))
        identity=replace(identity,environment='prod');call=replace(call,identity=identity)
        context=replace(context,environment='prod')
        with self.connect() as c:
            InstallationAuthority().initialize(c,prod);InstallationAuthority().activate(c,prod)
        ref=legacy.admit(context,identity,call.session_key).context_reference
        legacy.bind(ref,call)
        with self.connect() as c:self.d.activate_cutover(c,prod,legacy_drained=True)
        with self.assertRaisesRegex(ActionContractError,'directory_required'):
            with legacy.locked_context(ref,call):pass
        with self.assertRaisesRegex(ActionContractError,'directory_required'),self.connect() as c:
            BindingStore(None).borrowed_context(c,ref,call)
        self.assertTrue(legacy.end(identity,call.session_key,dispatch,1,cancelled=True))

    def test_checked_snapshot_exact_parent_and_expiry_without_token(self):
        p,s,store,cred=self.linked()
        args=dict(principal=s.principal,task_id=s.task_id,role=s.role,
                  assignment_ref=s.assignment_ref,policy_version=s.policy_version)
        with self.connect() as c:
            snapshot=store.authenticate_snapshot(c,self.pin,cred.token,**args)
            retained=store.check_snapshot(c,self.pin,cred.credential_id,**args)
        self.assertEqual(snapshot.credential_id,cred.credential_id)
        self.assertEqual(snapshot.subject,s);self.assertEqual(snapshot.parent,p.identity)
        self.assertEqual(snapshot.credential_expires_at,p.expires_at)
        self.assertEqual(snapshot.parent_expires_at,p.expires_at)
        self.assertLess(snapshot.checked_at,p.expires_at)
        self.assertEqual(retained.parent,snapshot.parent)
        self.assertNotIn(cred.token,repr(snapshot));self.assertNotIn(p.token,repr(snapshot))

    def test_fresh_observation_binding_in_quarantine_never_executes(self):
        from core.minimoi_actions.directory_admission import DirectoryAdmission
        from core.mc_tools.qualified_admission import AdmissionTarget,QualifiedAdmission,Qualification
        successor=EpochPin(self.pin.installation,self.pin.environment,str(uuid4()))
        with self.connect() as c:InstallationAuthority().rotate(c,self.pin,successor)
        with self.connect() as c:
            p=self.d.enroll(c,successor,self.principal,self.seat,1,session_id=str(uuid4()),runtime_id='observer-'+uuid4().hex,
                instance_id='boot-o',session_key='session-o',host_reference='host-a',expires_at=self.now()+timedelta(seconds=120),observation_only=True)
        i=p.identity
        who=Subject(self.principal,'observe-task','verifier',i.runtime_id,i.instance_id,i.seat_id,
            i.session_key,'run-o','dispatch-'+uuid4().hex,1,'qual-o','assign-o','policy-a','claude','host-a')
        binding=BindingStore(self.connect,directory=self.d,pin=successor,principal=self.principal,
            parent_session_id=i.enrollment_session_id,work_kind='task',observation_only=True)
        context=ActionContext(self.principal,self.seat,'dev','conversation-o','turn-o',who.dispatch_id,1,
            p.expires_at,'policy-a','role-a','private','budget',work_id='observe-task')
        call=who.runtime_call('dev');ref=binding.admit(context,call.identity,call.session_key).context_reference
        binding.bind(ref,call)
        route=DirectoryAdmission(self.principal,who.task_id,'verifier','reconcile',i.enrollment_session_id,
            'task','task.research','research-v1','rpc-v1','host-a',ref,'conversation-o','observe-task')
        store=EnrollmentStore(directory=self.d,pin=successor)
        with self.connect() as c:
            cred=store.issue(c,successor,who,expires_at=p.expires_at,parent_session_id=i.enrollment_session_id,observation_only=True)
            self.assertEqual(route.check(c,successor,self.d,who,mode='reconcile',read_scopes=('personal',)).context,context)
        target=AdmissionTarget(self.principal,'conversation-o','observe-task','observe-task',str(uuid4()),str(uuid4()),
            'a'*64,'assign-o','policy-a','verifier','1:1','personal')
        admission=QualifiedAdmission(pin=successor,target=target,token=cred.token,binding_reference=ref,
            directory=self.d,directory_admission=route,
            resolve=lambda conn,t,s,c,m:Qualification(t,s,p.expires_at,'synthetic-only',True))
        with self.connect() as c:self.assertEqual(admission.check(c,conversation='conversation-o',mode='reconcile'),context)
        with self.connect() as c:InstallationAuthority().activate(c,successor)
        with self.assertRaisesRegex(ActionContractError,'observation_only'),self.connect() as c:
            binding.borrowed_context(c,ref,call)
        with self.assertRaisesRegex(Exception,'parent_link_immutable'),self.connect() as c,c.cursor() as q:
            q.execute('UPDATE guild.mc_runtime_bindings SET observation_only=false WHERE dispatch_id=%s',(who.dispatch_id,))
        with self.connect() as c:self.d.revoke(c,successor,self.principal,i.enrollment_session_id)
        with self.assertRaisesRegex(ActionContractError,'session_unavailable'),self.connect() as c:
            admission.check(c,conversation='conversation-o',mode='reconcile')
