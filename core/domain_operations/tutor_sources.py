"""INIT-2026-0036 Language, first-save §§5–6. Verify selected native rows in the originating host."""
from dataclasses import dataclass
from pathlib import Path

from core import names
from core.domain_api.contract import SIGNED_REQUEST_ENVIRONMENTS
from .return_context import without_empty_word
from .partner_selection import ExchangeRead, NativeSelection, clean
from core.partner_identities import by_conversation, message_digest, read_conversation
from .tutor_returns import Turn


class _Once:
    """Read each stored row at most once. Use it for one question only: it never sees a later change."""

    def __init__(self, target):
        self._target, self._kept = target, {}

    def __getattr__(self, name):
        value = getattr(self._target, name)
        if not callable(value):
            return value

        def read(*args, **options):
            key = (name, args, tuple(sorted(options.items())))
            if key not in self._kept:
                found = value(*args, **options)
                self._kept[key] = _Once(found) if name == "for_floor" else found
            return self._kept[key]
        return read


class _OnceHistory(_Once):
    """Chief of Staff keeps a conversation in one file, so its turns are taken from one read."""

    def turn(self, conversation, turn_id):
        return self.all_turns(conversation).get(turn_id)


@dataclass(frozen=True)
class CosTurns:
    """Read owner and reply separately from one host history.

    Only what was typed or spoken on MiniMoi's own page is read. Private and other sources are excluded.
    """
    history: object
    channels = ("web", "voice")

    def once(self):
        """The same rules over rows read once, for a question about many exchanges."""
        return CosTurns(_OnceHistory(self.history))

    def __call__(self, conversation, asking, local):
        meta = self.history.conversation(conversation)
        if (not meta or self.history.environment not in SIGNED_REQUEST_ENVIRONMENTS
                or meta.get("environment") != self.history.environment
                or meta.get("conversation_id") != conversation or meta.get("data_scope") != "personal"
                or meta.get("private") is not False or meta.get("read_only") is not False or meta.get("uat")):
            return None
        # CoS stores both speakers under a single native turn ID.
        reply = local.startswith("reply/")
        tid = local.removeprefix("reply/")
        boundary = self.history.turn(conversation, asking)
        row = self.history.turn(conversation, tid)
        if (not boundary or not row or boundary.get("channel") not in self.channels
                or row.get("channel") not in self.channels
                or row.get("conversation_id") != conversation or row.get("turn_id") != tid
                or row["seq"] > boundary["seq"]
                or row.get("status") not in ("pending", "answered", "recovered", "failed")):
            return None
        if reply:
            # Only a finished reply is the partner's word. What a stopped or failed turn left behind is not.
            if (tid == asking or row["status"] not in ("answered", "recovered")
                    or row.get("failure_code") == "owner_stop"):
                return None
            return Turn(local, "cos", row["reply_text"])
        # He said it, however the turn then ended. A save made from it must stay findable.
        return Turn(local, "owner", row["user_text"])


@dataclass(frozen=True)
class McTurns:
    """Use the owner's exact unarchived conversation and on-record notes through the asking note."""
    conversations: object
    floor: object
    owner: str

    def once(self):
        """The same rules over rows read once, for a question about many exchanges."""
        return McTurns(_Once(self.conversations), _Once(self.floor), self.owner)

    def __call__(self, conversation, asking, local):
        from minimoi_portal.guild_ui.conversations import MEETING_TITLE
        meta = self.conversations.get(conversation, self.owner, migrate_legacy=False)
        if (meta.get("principal") != self.owner or meta.get("id") != conversation
                or meta.get("archived") or meta.get("uat") or meta.get("legacy")
                or str(meta.get("title") or "").startswith(MEETING_TITLE)
                or meta.get("notes_floor") != self.floor.floor + "/" + conversation):
            return None
        floor = self.floor.for_floor(meta["notes_floor"])
        boundary = floor.get_owner_note(asking, self.owner)
        if not boundary:
            return None
        if local == asking:
            return Turn(local, "owner", boundary["text"])
        row = floor.get_note(local)
        if not row or row["id"] >= boundary["id"] or row.get("record_mode") != "on_record":
            return None
        if (row["who"], row["author_kind"]) == ("master_craftsman", "agent"):
            return Turn(local, "mc", row["text"])
        if (row["who"], row["author_kind"]) == (self.owner, "owner"):
            return Turn(local, "owner", row["text"])
        return None


@dataclass(frozen=True)
class TutorSource:
    """One host's own reader and identity map. A separate current access decision is mandatory."""
    folder: Path
    installation: str
    seat: str
    reader: object
    allowed: object
    environment: str = "dev"

    def __post_init__(self):
        if self.environment not in SIGNED_REQUEST_ENVIRONMENTS:
            raise ValueError("invalid tutor environment")
        if isinstance(self.reader, CosTurns) and self.reader.history.environment != self.environment:
            raise ValueError("wrong conversation environment")

    def bind(self, profiles, ports, owner_id, lookup, *, service_network=False, stops=None):
        """Bind loopback by default. A server's settings can name the fixed private tutor services instead.

        No tool argument can select a credential, native source, approval or destination.
        """
        from core.domain_api.client import DomainClient, Endpoint
        from .partner_tutor import PartnerTutor, PendingSave
        from .tutor_api import TutorClient

        if (self.seat not in ("cos", "mc") or type(owner_id) is not int or owner_id <= 0
                or not profiles or set(profiles) != set(ports)
                or not set(profiles) <= {"german", "portuguese"}):
            raise ValueError("invalid host configuration")
        # A server uses the portal and scheduler networks, never the model's choice of host.
        if type(service_network) is not bool or (service_network and self.environment == "dev"):
            raise ValueError("invalid tutor network")
        clients = {}
        for language, profile in profiles.items():
            if (not profile.enabled or profile.actor != self.seat or profile.environment != self.environment
                    or profile.principal != names.principal() or profile.numeric_user_id != owner_id
                    or profile.domain != language or profile.installation != self.installation):
                raise ValueError("wrong host credential")
            if service_network:
                expected = {"german": 8767, "portuguese": 8770}[language]
                if type(ports[language]) is not int or ports[language] != expected:
                    raise ValueError("invalid tutor port")
                endpoint = Endpoint(language, "minimoi-" + language, expected)
            else:
                endpoint = Endpoint(language, "127.0.0.1", ports[language])
            clients[language] = TutorClient(DomainClient(profile, endpoint, version="2"))

        def approved(seat, environment, owner, conversation, request):
            if ((seat, environment, owner) != (self.seat, self.environment, names.principal())
                    or self.allowed(seat, conversation) is not True):
                return None
            choice = lookup(seat, environment, owner, conversation, request)
            if (isinstance(choice, (NativeSelection, PendingSave, ExchangeRead))
                    and choice.installation == self.installation):
                return choice
            return None

        return PartnerTutor(self.folder, clients, approved, read_turn=self.read,
                            authorize_save=self._current, stops=stops)

    def read(self, seat, environment, owner, conversation, asking, local):
        """Read only a permitted owner conversation. The host supplies CoS's native asking turn."""
        if ((seat, environment, owner) != (self.seat, self.environment, names.principal())
                or self.allowed(seat, conversation) is not True):
            return None
        return self.reader(conversation, asking, local)

    def can_open(self, profile, record):
        """Confirm current access and exact attribution. Missing or changed sources disclose nothing."""
        return self._current(profile, record.request)

    def _current(self, profile, req):
        origin = req.origin
        if (origin.partner != self.seat or origin.installation != self.installation
                or origin.environment != self.environment or profile.environment != self.environment
                or origin.principal != names.principal() or profile.principal != origin.principal
                or profile.domain != req.language or profile.actor not in ("cos", "mc")):
            return False
        try:
            # The host keeps native keys private. The domain gets only a yes/no decision.
            doc = by_conversation(self.folder, origin.conversation_id)
            rows = self._rows(doc, profile.actor, req.requesting_turn, [turn.turn_id for turn in req.turns])
            return rows is not None and all(
                (t.speaker, clean(t.text)) == (rows[t.turn_id].speaker, clean(rows[t.turn_id].text)) for t in req.turns)
        except Exception:
            # A missing conversation, unreadable map or unavailable native store is never permission.
            return False

    def may_read(self, reader, conversation_id, requesting_turn, turns, *, find=read_conversation):
        """The same decision from ids alone. Changed words show as a stored fingerprint that no longer fits.

        Takes no turn lock and writes nothing. Anything unknown, foreign or unreadable is False.
        """
        try:
            return self._rows(find(self.folder, conversation_id), reader, requesting_turn, turns) is not None
        except Exception:
            return False

    def _rows(self, doc, reader, requesting_turn, turns):
        """Each named turn as it stands now, or None when ``reader`` may not read one or its words have changed."""
        install, env, principal, seat, conv = doc["scope"]
        if ([install, env, principal, seat] != [self.installation, self.environment, names.principal(), self.seat]
                or self.allowed(reader, conv) is not True):
            return None
        keys = {row["id"]: key for key, row in doc["turns"].items()}
        if len(keys) != len(doc["turns"]):
            return None
        rows, asking = {}, keys[requesting_turn]
        for tid in dict.fromkeys((requesting_turn, *turns)):
            local = keys[tid]
            current = self.reader(conv, asking, local)
            if (not current or (tid == requesting_turn and current.speaker != "owner")
                    or message_digest(doc["salt"], current.speaker, current.text) != doc["turns"][local]["fingerprint"]):
                return None
            rows[tid] = current
        return rows if self.allowed(reader, conv) is True else None


@dataclass(frozen=True)
class HostRequest:
    """One host-held choice while its listener owns the live turn. Never construct from tool arguments.

    The listener keeps its turn lock throughout dispatch. The receiver may consult local
    host facts only. This check cannot issue a grant, allocate an ID or extend a lease.
    """
    source: TutorSource
    conversation: str
    asking: str
    request: str
    choice: NativeSelection | ExchangeRead

    def permits(self, ctx):
        """Bind the exact signed request to the current owner row and approved choice."""
        from dataclasses import asdict
        from hashlib import sha256
        from uuid import uuid5
        from core.domain_api.contract import packed
        from .partner_tutor import _key, _NAMESPACE

        try:
            src, choice, profile, origin = self.source, self.choice, ctx.profile, ctx.origin
            if not isinstance(choice, (NativeSelection, ExchangeRead)):
                return False
            scope = [src.installation, src.environment, names.principal(), src.seat, self.conversation]
            if ([profile.installation, profile.environment, profile.principal, profile.actor] != scope[:4]
                    or origin.installation != src.installation or choice.installation != src.installation
                    or choice.language != profile.domain or choice.work_id != origin.work_thread_id):
                return False
            doc = by_conversation(src.folder, origin.conversation_id)
            if doc['scope'] != scope or doc['turns'][self.asking]['id'] != origin.turn_id:
                return False
            turn = src.read(src.seat, src.environment, profile.principal, self.conversation, self.asking, self.asking)
            if (not turn or turn.speaker != 'owner' or turn.turn_id != self.asking
                    or doc['turns'][self.asking]['fingerprint'] != message_digest(doc['salt'], 'owner', turn.text)):
                return False
            base = '/internal/domain-api/v1/' + choice.language + '/tutor'
            if isinstance(choice, NativeSelection):
                if (type(choice.slot) is not int or choice.slot < 0 or not self.request or not choice.turns
                        or len(choice.turns) != len(set(choice.turns)) or len(choice.turns) > 100
                        or (choice.reason is not None and (not choice.reason.strip() or choice.reason not in turn.text))):
                    return False
                key = (src.seat, src.environment, profile.principal, self.conversation, self.request)
                if choice.slot:
                    key += (choice.slot,)
                if (ctx.operation_id != str(uuid5(_NAMESPACE, _key(src.installation, key)))
                        or ctx.route not in (base + '/exchanges', base + '/exchanges/recover')
                        or tuple(doc['turns'][k]['id'] for k in choice.turns) != origin.selected_message_ids):
                    return False
                turns = []
                cleaned = False
                for local in choice.turns:
                    row = src.read(src.seat, src.environment, profile.principal, self.conversation, self.asking, local)
                    known = doc['turns'][local]
                    if (not row or row.turn_id != local or row.speaker not in ('owner', src.seat)
                            or known['fingerprint'] != message_digest(doc['salt'], row.speaker, row.text)):
                        return False
                    text = clean(row.text)
                    cleaned |= text != row.text
                    turns.append(dict(turn_id=known['id'], speaker=row.speaker, text=text))
                if choice.word is not None and not any(
                        choice.word in src.read(src.seat, src.environment, profile.principal, self.conversation,
                                                self.asking, local).text for local in (self.asking, *choice.turns)):
                    return False
                context = without_empty_word(dict(
                    topic=choice.topic, target=choice.target, reason=choice.reason, word=choice.word,
                    word_meaning=choice.word_meaning, word_example=choice.word_example))
                safe = {key: clean(value) for key, value in context.items()}
                body = dict(conversation_id=origin.conversation_id, requesting_turn=origin.turn_id, turns=turns,
                            work_id=choice.work_id, review_requested=choice.review_requested,
                            cleaned=cleaned or safe != context, **safe)
                return ctx.request_digest == sha256(packed(body)).hexdigest()
            if not isinstance(choice, ExchangeRead) or origin.selected_message_ids:
                return False
            if choice.operation == 'word':
                return choice.word_id is not None and ctx.route == f'{base}/words/{choice.word_id}'
            if choice.operation == 'practice':
                return ctx.route == f'{base}/practice/{origin.conversation_id}/{choice.topic}'
            body = dict(conversation_id=origin.conversation_id)
            if choice.operation == 'find':
                body.update(query=clean(choice.query), which=choice.which)
            elif choice.operation == 'open':
                body.update(reference=asdict(choice.reference))
            else:
                return False
            return ctx.route == base + '/exchanges/query' and ctx.request_digest == sha256(packed(body)).hexdigest()
        except Exception:
            # Never authorize on an unavailable identity map or host reader. Do not log private rows.
            return False

    def selection(self, ctx, item):
        """Recheck the native rows, the approved contextual wording and the selected order."""
        c = self.choice
        return (isinstance(c, NativeSelection) and self.permits(ctx)
                and item.origin.conversation_id == ctx.origin.conversation_id
                and item.requesting_turn == ctx.origin.turn_id and item.operation_id == ctx.operation_id
                and item.review_requested is c.review_requested and item.work_id == c.work_id
                and (item.topic, item.target, item.reason, item.word, item.word_meaning, item.word_example) == tuple(
                    clean(x) for x in (c.topic, c.target, c.reason, c.word, c.word_meaning, c.word_example))
                and tuple(t.turn_id for t in item.turns) == ctx.origin.selected_message_ids
                and self.source._current(ctx.profile, item))
