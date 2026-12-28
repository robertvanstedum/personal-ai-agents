"""A tutor asks one partner's host which exchanges a seat may still read.

Serves CONTRACT_1_4_1_5_STOP_NOTE_AND_SOURCE_QUESTION v0.1 section 2. Ask while
holding no lock. The caller keeps an answer for 5 seconds at most.
"""
import time

from core.domain_api.client import SOURCE_S, DomainClient, HostEndpoint
from core.domain_api.contract import MAX_REQUEST, RequestOrigin, packed, require
from core.domain_api.protocol import VERSION_2
from core.domain_api.provision import load_source_caller, source_right

MAX_EXCHANGES = 100
_ENVELOPE = 64      # bytes around the list in the request body


class AskSources:
    """``ask_sources(reader, exchanges)`` for one host. Give a tutor one of these for each partner."""

    def __init__(self, client, *, clock=time.monotonic):
        require(client.version == VERSION_2 and client.profile.actor == client.profile.domain
                and isinstance(client.endpoint, HostEndpoint), "client_scope_invalid")
        self.client, self.clock = client, clock
        self.right = source_right(client.profile.domain)
        self.route = "/internal/domain-api/v1/" + client.profile.domain + "/sources"

    def __call__(self, reader, exchanges):
        """One boolean for each exchange, in order, or None when this host gave no usable answer.

        None never means no: it means the host's saves cannot be checked now.
        """
        try:
            exchanges = list(exchanges)
            require(reader in ("cos", "mc") and len(exchanges) <= MAX_EXCHANGES, "question_invalid")
            until, allowed = self.clock() + SOURCE_S, []
            origin = RequestOrigin(self.client.profile.installation)
            for part in _parts(exchanges):
                require(self.clock() < until, "too_slow")
                answer = self.client.ask(self.route, dict(reader=reader, exchanges=part), origin=origin,
                                         capability=self.right)
                found = answer.body.get("allowed")
                if (answer.status != 200 or set(answer.body) != {"allowed"} or type(found) is not list
                        or len(found) != len(part) or any(type(value) is not bool for value in found)):
                    return None
                allowed += found
            return allowed
        except Exception:
            return None


def _parts(exchanges):
    """Split where the request would pass the signed body's size. 100 exchanges do not fit in one."""
    part, size = [], _ENVELOPE
    for item in exchanges:
        length = len(packed(item)) + 1
        if part and size + length > MAX_REQUEST:
            yield part
            part, size = [], _ENVELOPE
        part.append(item)
        size += length
    if part:
        yield part


def ask_sources_for(root, *, domain, installation, environment, endpoints):
    """``{"cos": …, "mc": …}`` for one tutor, from its own key folder. ``endpoints`` maps a seat to (host, port)."""
    return {seat: AskSources(DomainClient(
        load_source_caller(root, domain=domain, seat=seat, installation=installation, environment=environment),
        HostEndpoint(domain, host, port, seat=seat), version=VERSION_2)) for seat, (host, port) in endpoints.items()}
