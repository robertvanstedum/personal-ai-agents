"""Disabled-by-existing-authority one-shot orchestration; no worker ingress.

The gateway key stays local to this broker. Existing task approval, allocation,
enrollment and independent runtime qualification remain required. A failure
after committed dispatch NEVER retries the request or releases unknown cost.
"""
from core.mc_delegation_dispatcher.paid_invocation import PaidInvocationAuthority
from core.mc_delegation_dispatcher.paid_completion import PaidCompletionAuthority
from .gateway_transport import PreparedConnection, TransportRefused, read_gateway_key
from .profile import GatewayBinding
from .qualification import measured_transport_digest


class Broker:
    def __init__(self,store,profile,*,key_file):
        if type(profile.gateway) is not GatewayBinding:
            raise TransportRefused('paid_gateway_profile_required')
        if profile.gateway.transport_digest!=measured_transport_digest():
            raise TransportRefused('paid_gateway_runtime_mismatch')
        self.dispatch=PaidInvocationAuthority(store,profile)
        self.completion=PaidCompletionAuthority(store,profile)
        self.store,self.profile,self.key_file=store,profile,key_file

    def run_once(self,runner_id,request_id,generation):
        # Closed/unqualified routes fail BEFORE credentials or a socket are used.
        with self.store._tx() as cur:
            self.dispatch._validate(cur,runner_id,request_id,generation)
        key=read_gateway_key(self.key_file)
        connection=PreparedConnection(self.profile,key)
        del key
        try:
            connection.connect()   # No HTTP bytes before committed dispatch.
            permit=self.dispatch.dispatch_once(runner_id,request_id,generation)
            try:
                response=connection.exchange(permit)
            except TransportRefused:
                return self.completion.record_ambiguous(request_id)
            return self.completion.record_response(request_id,response.body,transport=response)
        finally:
            connection.close()
