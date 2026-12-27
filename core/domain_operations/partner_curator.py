"""INIT-2026-0036 START_1_5_RETURNS v0.3. Partner calls for an explicit owner Library choice."""
from hashlib import sha256
import re
from uuid import UUID, uuid5

from core import names
from core.domain_api.contract import RequestOrigin, packed, require
from core.partner_identities import bind_messages
from .partner_selection import clean

SAVE = "/internal/domain-api/v1/curator/library/saves"
FIND = "/internal/domain-api/v1/curator/library/query"
_NAMESPACE = UUID("26527897-53a4-4df9-b23b-3949b26ee860")


class PartnerCurator:
    """The host supplies the authenticated owner turn and retained choice, never model text."""

    def __init__(self, client, folder, *, authorized_turn):
        profile = client.profile
        require(client.version == "2" and profile.domain == "curator"
                and profile.actor in ("mc", "cos") and profile.principal == names.principal()
                and profile.environment in ("staging", "dev"), "scope_denied")
        self.client, self.folder, self.authorized_turn = client, folder, authorized_turn

    def serve(self, conversation, asking):
        """Send only what the host approved for this live, private, on-record turn.

        authorized_turn returns (owner text, exact choice) or None. No transaction
        may span transport. An uncertain save repeats the same stable operation.
        """
        profile = self.client.profile
        scope = (profile.installation, profile.environment, profile.principal, profile.actor, conversation)
        def current():
            result = self.authorized_turn(scope, asking)
            require(result is not None, "turn_unavailable")
            text, choice = result
            require(type(text) is str and type(choice) is dict, "choice_invalid")
            return text, dict(choice)
        text, choice = current()
        saving = set(choice) == {"url", "reason"}
        require(saving or set(choice) == {"query"}, "choice_invalid")
        for key, value in choice.items():
            require(type(value) is str and value.strip() and value in text and clean(value) == value
                    and len(value) <= {"url": 3000, "reason": 4000, "query": 300}[key], "choice_invalid")
        if saving:
            require(choice["url"] in re.findall(r"https?://[^\s]+", text, flags=re.I), "url_not_selected")
        data = bind_messages(self.folder, scope, {asking: ("owner", text)})
        origin = RequestOrigin(profile.installation, data["conversation"], data["turns"][asking]["id"])
        body = dict(choice, conversation_id=origin.conversation_id)
        require(current() == (text, choice), "turn_unavailable")
        if saving:
            # A changed choice in the same turn must conflict, never silently file twice.
            op = str(uuid5(_NAMESPACE, packed([*scope[:4], origin.conversation_id, origin.turn_id]).decode()))
            result = self.client.submit(SAVE, body, operation_id=op, capability="curator.library.save",
                                        origin=origin, expected_request_digest=sha256(packed(body)).hexdigest())
        else:
            result = self.client.ask(FIND, body, origin=origin, capability="curator.library.read")
        require(current() == (text, choice), "turn_unavailable")
        return result
