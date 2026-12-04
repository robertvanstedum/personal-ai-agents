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
        self._installation=installation;self._repository=repository
        self._publishers={key:Publisher(connect,repository,target,worker_id=installation.config['worker_id']) for key,target in targets.items()}

    def _session(self,session):
        need(type(session) is CandidateSession and session._owner is self.broker,'installed_candidate_required')
        session._gate()
        return session._pub

    def retain_approved_operation(self,session,context,intent):
        """Bind existing caller-approved authority; never issue or approve a grant."""
        pub=self._session(session)
        self._repository.retain_operation(pub,context,intent)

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
