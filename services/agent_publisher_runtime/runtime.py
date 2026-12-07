"""Explicit local-only installed service; no listener or automatic work dispatch."""
from core.agent_publisher import Publisher
from .installation import PublisherInstallation,need
from .composition import compose_authority,compose_local_targets,BoardPolicyProjection
from .broker import InstalledBroker,CandidateSession


class Runtime:
    def __init__(self,installation,service,connect):
        authority,repository=compose_authority(installation,service,connect)
        checks,targets=compose_local_targets(installation,repository,connect)
        self.broker=InstalledBroker(installation,service,authority,checks,
            broker_token=installation.token_file('broker'),broker_binding_id=installation.config['broker_binding_id'])
        self.policy_projection=BoardPolicyProjection(installation,connect)
        self._installation=installation;self._repository=repository;self._reviews=None
        if 'review_runner' in installation.config:
            from .review_launch import ReviewLaunches
            self._reviews=ReviewLaunches(installation.config['review_runner'],data_scope=installation.config['data_scope'],
                kept=repository.kept,service=service,connect=connect)
        self._publishers={key:Publisher(connect,repository,target,worker_id=installation.config['worker_id']) for key,target in targets.items()}

    def _session(self,session):
        need(type(session) is CandidateSession and session._owner is self.broker,'installed_candidate_required')
        session._gate()
        return session._pub

    def retain_approved_operation(self,session,context,intent):
        """Bind existing caller-approved authority; never issue or approve a grant."""
        pub=self._session(session)
        self._repository.retain_operation(pub,context,intent)

    def request_review(self,session,review_task_id,lead_client):
        """Put this edition's review card on the board. The owner's approval starts it."""
        pub=self._session(session);need(self._reviews is not None,'review_runner_unavailable')
        return self._reviews.request(pub,review_task_id,lead_client)

    def record_review(self,session,review_task_id):
        """Verdict of the finished review card, from retained records only."""
        pub=self._session(session);need(self._reviews is not None,'review_runner_unavailable')
        return self._reviews.record(session,pub,review_task_id)

    def publish(self,session):
        pub=self._session(session)
        need(pub.target in self._publishers,'target_unavailable')
        # Publisher independently locks/checks current authority, quality, exact
        # grant and receipt before dispatch. A candidate is not approval.
        return self._publishers[pub.target].publish(*pub.scope)

    def reconcile(self,target,operation_id):
        """Observation-only existing verifier path survives participant revocation."""
        self._installation.unchanged();d=self._installation.config
        need(target in self._publishers,'target_unavailable')
        return self._publishers[target].reconcile(d['principal'],d['environment'],operation_id)


def build(config_path,approval_path,*,service,connect):
    installation=PublisherInstallation.load(config_path,approval_path)
    if installation is None:return None
    return Runtime(installation,service,connect)
