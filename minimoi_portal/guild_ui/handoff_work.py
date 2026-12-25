"""MC handoffs whose work record is the coordinator.

Record: the native coordinator. Delivery: the request ledger. Screen: the send card. The portal reads what a
recipient receives from the work record; nothing here reads chat history or matches sentences. Recipients come
from a configuration file, so this module names none.

The portal holds the seat logins. It acts as the owner only on a signed-in click or the owner's own current
words, and as a recipient only on that recipient's ledger receipt or report.
"""
import contextlib
import hashlib
import json
import logging
import os
import re
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import NAMESPACE_URL, uuid5

from core.agent_requests import ledger
from . import saved_handoff, send_cards
from .card_context import lock
from .payment_scrub import scrub

LOG = logging.getLogger(__name__)
NS = uuid5(NAMESPACE_URL, "minimoi:handoff-work:1")
SEATS = ("approver", "lead", "coordinator", "verifier")
REFERENCE = re.compile(r"(?i)^\s*(new|work|note|return)\b(?:\s+W-([0-9a-f]{8})\b)?")
SAVED = re.compile(r"\bwa-[a-f0-9]{32}\b")
OPEN = ("requested", "assigned", "offered", "queued", "claimed", "returned", "verified")
SETTLED = ("verified", "accepted", "withdrawn", "held")      # nothing more will arrive for that round
UNAPPROVED = ("requested", "assigned", "offered", "withdrawn")
WITHDRAWABLE = ("requested", "assigned", "offered", "queued")  # what an outcome withdraws
CORRECTION = "\n\nReturned for correction: "                  # as the coordinator composes a brief


class Refused(ValueError):
    """The message is safe to show the owner and the lead."""


def require(condition, message="The work changed or is unavailable. Refresh and check it."):
    if not condition:
        raise Refused(message)


def configured():
    return os.environ.get("MINIMOI_HANDOFF_WORK") == "1" and bool(os.environ.get("MINIMOI_HANDOFF_WORK_CONFIG"))


def enabled():
    """Fails closed: a bad or missing configuration leaves the route off."""
    if not configured() or not saved_handoff.enabled():
        return False
    try:
        config()
        return True
    except Exception as exc:
        LOG.warning("handoff work configuration unusable (%s)", type(exc).__name__)
        return False


def config():
    path = Path(os.environ["MINIMOI_HANDOFF_WORK_CONFIG"])
    if not path.is_absolute() or path.is_symlink():
        raise ValueError("configuration path")
    doc = json.loads(path.read_text(encoding="utf-8"))
    if set(doc["seats"]) != set(SEATS) or not doc["recipients"]:
        raise ValueError("configuration seats or recipients")
    for name, item in doc["recipients"].items():
        if not item.get("route") or not item.get("reviewer") or not item.get("label"):
            raise ValueError("configuration recipient")
    return doc


class Store:
    """The coordinator clients, and this conversation's pointers kept beside its cards."""

    def __init__(self, svc, cid):
        from native_coordination import Client
        self.svc, self.cid, self.settings = svc, cid, config()
        self.cards = send_cards.Store(svc.root)
        self.ttl = int(self.settings.get("ttl_seconds", 3 * 86400))
        self.seat = {name: Client(self.settings["seats"][name]) for name in SEATS}
        self._client = Client

    def reviewer(self, to):
        return self._client(self.settings["recipients"][to]["reviewer"])

    def route(self, to):
        require(to in self.settings["recipients"], "That recipient is not set up for this work.")
        return self.settings["recipients"][to]["route"]

    def recipient(self, route):
        return next((n for n, i in self.settings["recipients"].items() if i["route"] == route), None)

    def label(self, to):
        item = self.settings["recipients"].get(to)
        return item["label"] if item else "an unconfigured recipient"

    def state(self):
        return self.cards._load(self.cid)

    def save(self, state):
        self.cards._save(self.cid, state)

    def done(self):
        """Rounds the record has finished with. Its own file: the card file has other writers."""
        try:
            return set(json.loads(self._done_path().read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return set()

    def mark_done(self, rounds):
        path = self._done_path()
        temp = path.with_suffix(".done.tmp")
        temp.write_text(json.dumps(sorted(self.done() | set(rounds))), encoding="utf-8")
        temp.replace(path)

    def _done_path(self):
        return Path(self.cards._path(self.cid)).with_suffix(".done")

    def pieces(self):
        return self.state().get("work", [])

    def remember(self, piece):
        state = self.state()
        if piece not in state.setdefault("work", []):
            state["work"].append(piece)
            self.save(state)

    def read(self, work, seat="lead"):
        view = self.seat[seat].read(work)
        require(view, "That work is not available.")
        return view

    def find(self, reference):
        found = [p for p in self.pieces() if p.startswith(reference.lower())]
        require(len(found) == 1, "Which work? No single work has that reference.")
        return found[0]

    def apply(self, seat, work, key, action, revision=None, **body):
        """A stable command id: a retry of the same step returns the first receipt, never a second effect."""
        client = seat if not isinstance(seat, str) else self.seat[seat]
        if revision is None:
            revision = 0 if action == "request" else self.read(work)["revision"]
        return client.apply(work, uuid5(NS, f"{work}|{key}"), revision, action, **body)


def ref(work):
    return "W-" + work[:8]


def _fits(text):
    whole = (isinstance(text, str) and text.strip() and len(text) <= ledger.ACTION_MAX and scrub(text) == text)
    if whole:
        try:
            whole = ledger._text(text, ledger.ACTION_MAX, "request", multiline=True) == text
        except (ledger.Refused, ValueError, TypeError):
            whole = False
    require(whole, "That text cannot be sent whole. Shorten it or remove private values.")
    return text


def _corrected(view, reason):
    """What the recipient will receive once this reason replaces any earlier one."""
    base = view["brief"]
    if view.get("correction"):
        base = base[:-len(CORRECTION + view["correction"])]
    return base + CORRECTION + reason


def _card(store, owner, turn, assignment, to, correction=None):
    """One live card showing exactly what will be sent: an offered assignment, or a correction of a checked answer."""
    view = store.read(assignment, "approver")
    if correction is None:
        require(view["phase"] == "offered", "That work is not waiting for approval.")
        text = _fits(view["brief"])
    else:
        require(view["phase"] == "verified" and not view.get("outcome"), "There is no checked answer to return.")
        text = _fits(_corrected(view, correction))
    state = store.state()
    for card in state.setdefault("cards", {}).values():
        binding = card.get("binding", {})
        if card.get("state") == "preview_pending" and binding.get("assignment") == assignment:
            if (binding.get("revision") == view["revision"] and binding["expires"] > time.time()
                    and binding.get("correction") == correction):
                return card
            card["state"] = "replaced"
    binding = dict(work=view["piece"], assignment=assignment, revision=view["revision"], route=view["route"],
                   cid=store.cid, owner=owner, turn=turn, env="dev", to=to, purpose="answer", text=text,
                   document=None, expires=int(time.time()) + saved_handoff.TTL,
                   op=saved_handoff.digest([store.cid, assignment, view["revision"]]))
    if correction is not None:
        binding.update(correction=correction,
                       op=saved_handoff.digest([store.cid, assignment, view["revision"], correction]))
    return store.cards._issue(store.cid, [dict(to=to, text=text, binding=binding)], state)[0]


def _request(store, assignment, to, **request):
    store.apply("lead", assignment, "request", "request", 0, route=store.route(to), ttl=str(store.ttl), **request)


def _to_offer(store, assignment, to):
    """Finish preparing a row. Safe to call again after a stop part way through."""
    if store.read(assignment)["phase"] == "requested":
        store.apply("coordinator", assignment, "assign", "assign")
    if store.read(assignment)["phase"] == "assigned":
        store.apply("coordinator", assignment, "offer", "offer", route=store.route(to),
                    reason="Recipient named by the lead")


def _outcome_open(view):
    return not view.get("outcome") and view["phase"] != "accepted"


def _open_pieces(store):
    out = []
    for piece in store.pieces():
        view = store.seat["lead"].read(piece)
        if view and _outcome_open(view) and any(a["phase"] in OPEN for a in view["assignments"]):
            out.append(view)
    return out


def new_work(store, owner, turn, words, to):
    _fits(words)
    piece = str(uuid5(NS, f"piece|{store.cid}|{turn}|{to}"))
    _request(store, piece, to, brief=words, conversation=store.cid)
    store.remember(piece)
    _to_offer(store, piece, to)
    return _card(store, owner, turn, piece, to)


def send_to(store, owner, turn, piece, to):
    """The same work to another recipient: the brief and every addition come from the record."""
    view = store.read(piece)
    require(_outcome_open(view), "That work already has an outcome.")
    route = store.route(to)
    mine = [a for a in view["assignments"] if a["route"] == route and a["phase"] in OPEN]
    if mine:
        current = mine[-1]
        if current["phase"] in ("requested", "assigned"):
            _to_offer(store, current["id"], to)
            return _card(store, owner, turn, current["id"], to)
        require(current["phase"] == "offered", f"{store.label(to)} already has this work.")
        return _card(store, owner, turn, current["id"], to)
    assignment = str(uuid5(NS, f"assignment|{piece}|{turn}|{to}"))
    _request(store, assignment, to, piece=piece)
    _to_offer(store, assignment, to)
    return _card(store, owner, turn, assignment, to)


def _picked(doc, to):
    return any(e["kind"] in ("receipt", "result") and e["actor"] == to for e in doc["events"])


def _cancel(store, rid):
    """Only with the request's lock held."""
    ledger._event_unlocked(store.svc.root, rid, "mc", "cancel",
                           {"content_sha256": hashlib.sha256(b"cancel").hexdigest()}, once=True)


def _recorded(store, assignment, sent):
    command = str(uuid5(NS, f"{assignment}|claim|{sent['rid']}"))
    return any(e["command_id"] == command for e in store.read(assignment)["history"])


def _unrecorded(store, assignment):
    """Whether any send of this assignment was picked up without the record saying so."""
    for sent in store.state().get("work_sent", {}).get(assignment) or []:
        doc = ledger.load(store.svc.root, sent["rid"])
        if doc and _picked(doc, sent["to"]) and not _recorded(store, assignment, sent):
            return True
    return False


@contextlib.contextmanager
def _held(store, assignments, stopping=False, ending=False):
    """Change the record while nothing sent for these assignments can be picked up. What was not picked up is
    cancelled only once the change is made, so a refused change leaves the send as it was. A pickup that is not in
    the record yet blocks the change, except a stop: the owner can always stop. A change that ends assignments
    (a stop, or an outcome that withdraws the others) covers every send of each, an earlier one left open by an
    interrupted change included."""
    sends = store.state().get("work_sent", {})
    touched = WITHDRAWABLE if ending else ("queued",)
    with contextlib.ExitStack() as locks:
        unpicked = []
        for assignment in sorted(assignments):
            rounds = sends.get(assignment) or []
            for sent in {s["rid"]: s for s in (rounds if stopping or ending else rounds[-1:])}.values():
                if not ledger.load(store.svc.root, sent["rid"]):
                    continue
                locks.enter_context(ledger._request_lock(store.svc.root, sent["rid"]))
                doc = ledger.load(store.svc.root, sent["rid"])
                if not stopping and store.read(assignment)["phase"] not in touched:
                    continue
                if _picked(doc, sent["to"]):
                    require(stopping or _recorded(store, assignment, sent),
                            f"{store.label(sent['to'])} picked this up and that is not recorded yet. Nothing was "
                            "changed. Try again in a minute, or withdraw it.")
                elif doc["closed"] is None:
                    unpicked.append(sent["rid"])
        yield
        for rid in unpicked:
            _cancel(store, rid)


def _drop_stale(store, assignment, sent):
    """A send left behind by a change that stopped part way: its row needs approval again, or is withdrawn."""
    if store.read(assignment)["phase"] not in UNAPPROVED:
        return
    if not ledger.load(store.svc.root, sent["rid"]):
        return
    with ledger._request_lock(store.svc.root, sent["rid"]):
        doc = ledger.load(store.svc.root, sent["rid"])
        if not _picked(doc, sent["to"]) and doc["closed"] is None:
            _cancel(store, sent["rid"])


def _unchanged(view, seen):
    """A decision applies to what the page showed, not to whatever is there now."""
    require(seen is None or str(view["revision"]) == str(seen),
            "This changed since the page showed it. Nothing was done. Check it again.")


def add_note(store, owner, turn, piece, text):
    """The owner's clarification. Returns the cards that now need the owner's approval."""
    reconcile(store)
    view = store.read(piece, "approver")
    require(_outcome_open(view), "That work already has an outcome.")
    require(isinstance(text, str) and 0 < len(text.strip()) and len(text) <= 2000 and scrub(text) == text,
            "Write the addition in up to 2000 characters, without private values.")
    key = f"add|{turn}|{hashlib.sha256(text.encode()).hexdigest()}"
    command = str(uuid5(NS, f"{piece}|{key}"))
    if not any(e["command_id"] == command for e in view["history"]):
        _fits(view["brief"] + "\n\nAdded later, in order:\n100. " + text)
        with _held(store, [a["id"] for a in view["assignments"]]):
            store.apply("approver", piece, key, "add", text=text)
    cards = []
    for a in store.read(piece)["assignments"]:
        to = store.recipient(a["route"])
        if a["phase"] == "offered" and to:
            cards.append(_card(store, owner, turn, a["id"], to))
    return cards


def _assignment_for(store, piece, to, phase):
    route = store.route(to)
    found = [a for a in store.read(piece)["assignments"] if a["route"] == route and a["phase"] == phase]
    require(found, f"{store.label(to)} has no answer ready on that work.")
    return found[-1]["id"]


def send_back(store, owner, turn, assignment, reason, seen=None):
    """Propose returning a checked answer as incomplete. The record changes only when the owner approves."""
    reconcile(store)
    view = store.read(assignment, "approver")
    _unchanged(view, seen)
    to = store.recipient(view["route"])
    require(to and view["phase"] == "verified", "There is no checked answer to return.")
    require(isinstance(reason, str) and 0 < len(reason.strip()) and len(reason) <= 1000 and scrub(reason) == reason,
            "Give the reason in up to 1000 characters, without private values.")
    require(sum(e["action"] == "send_back" for e in view["history"]) < 20,
            "That answer has been returned as often as this work allows.")
    return _card(store, owner, turn, assignment, to, correction=reason.strip())


def accept(store, assignment, reason, seen=None):
    reconcile(store)
    view = store.read(assignment)
    require(view["phase"] == "verified", "There is no checked answer to accept.")
    _unchanged(view, seen)
    piece = store.read(view["piece"])
    with _held(store, [a["id"] for a in piece["assignments"] if a["id"] != assignment], ending=True):
        store.apply("lead", assignment, f"accept|{view['revision']}", "accept", view["revision"],
                    reason=reason or "Accepted by the owner")


def withdraw(store, assignment, seen=None):
    """A stop judges what the page showed, then catches up: a pickup recorded on the way does not defeat it."""
    _unchanged(store.read(assignment), seen)
    reconcile(store)
    view = store.read(assignment)
    require(view["phase"] in OPEN, "That work is not open.")
    require(seen is None or view["phase"] not in ("returned", "verified") or str(view["revision"]) == str(seen),
            "The answer has arrived. Nothing was stopped. Check it first.")
    with _held(store, [assignment], stopping=True):
        unrecorded = _unrecorded(store, assignment)
        store.apply("lead", assignment, f"stop|{view['revision']}", "stop", view["revision"],
                    reason="Stopped by the owner" + ("; a pickup on the ledger was not recorded" if unrecorded else ""),
                    **(dict(picked="yes") if unrecorded else {}))


def _advance(store, assignment, sent):
    """Move the record on this round's ledger evidence only, saying when the ledger took it in."""
    doc = ledger.load(store.svc.root, sent["rid"])
    if not doc:
        return
    to = sent["to"]
    theirs = [e for e in doc["events"] if e["actor"] == to]
    result = next((e for e in reversed(theirs) if e["kind"] == "result"), None)
    picked = next((e for e in theirs if e["kind"] == "receipt"), None)  # a report records its own receipt
    view = store.read(assignment)
    if view["phase"] == "queued" and picked and view["revision"] == sent["revision"]:
        store.apply(store.reviewer(to), assignment, f"claim|{sent['rid']}", "claim", view["revision"], at=picked["at"])
        view = store.read(assignment)
    if view["phase"] == "claimed" and result:
        store.apply(store.reviewer(to), assignment, f"return|{sent['rid']}", "return", view["revision"],
                    answer=result["text"], at=result["at"])
        view = store.read(assignment)
    if view["phase"] == "returned" and result:
        checked = store.read(assignment, "verifier")
        if checked["answer"] == result["text"]:
            store.apply("verifier", assignment, f"verify|{sent['rid']}", "verify", view["revision"],
                        digest=hashlib.sha256(checked["answer"].encode("utf-8")).hexdigest())


def reconcile(store):
    """Bring this conversation's record up to date with the ledger. Safe to repeat."""
    done, finished = store.done(), []
    for assignment, sent in store.state().get("work_sent", {}).items():
        rid = sent[-1]["rid"]
        if rid in done:
            continue
        try:
            _drop_stale(store, assignment, sent[-1])
            _advance(store, assignment, sent[-1])
            if store.read(assignment)["phase"] in SETTLED:
                finished.append(rid)
        except Exception as exc:  # A refused or unreachable record is shown as it stands; the next pass tries again.
            LOG.warning("work %s not advanced (%s)", ref(assignment), type(exc).__name__)
    if finished:
        store.mark_done(finished)


def catch_up(root):
    """Reconcile every conversation with work, so that nothing waits for a page to be opened."""
    if not enabled():
        return
    folder = Path(send_cards.Store(root).root)
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        with lock(root):
            store = Store(SimpleNamespace(root=root), path.stem)
            if store.state().get("work_sent"):
                reconcile(store)


_catching, _again = threading.Lock(), threading.Event()


def catch_up_soon(root, every=20):
    """Called as the Mac sync delivers. One pass at a time, at most one each ``every`` seconds, and a delivery that
    arrives during a pass or its pause gets the next one. It never delays or fails the sync."""
    if not configured():
        return None
    _again.set()
    if not _catching.acquire(blocking=False):
        return None

    def run():
        try:
            while _again.is_set():
                _again.clear()
                try:
                    catch_up(root)
                except Exception as exc:
                    LOG.warning("work catch-up failed (%s)", type(exc).__name__)
                time.sleep(every)
        finally:
            _catching.release()

    thread = threading.Thread(target=run, daemon=True, name="work-catch-up")
    thread.start()
    return thread


def card_action(svc, principal, cid, code, op, session, challenge=""):
    """Preview, rendered, approve and cancel for a work card. Same screen and tickets as other cards."""
    require(enabled() and principal and principal == saved_handoff.owner() and session)
    with lock(svc.root):
        store = Store(svc, cid)
        state = store.state()
        card = state.get("cards", {}).get(code)
        require(card and card.get("binding", {}).get("assignment"))
        b = card["binding"]
        assignment, to = b["assignment"], b["to"]
        require(b["cid"] == cid and b["owner"] == principal and saved_handoff.digest(b) == card["generation"])
        if card["state"] in ("sent", "held", "unknown", "reserved"):
            rid = ledger.request_id_for("handoff:" + b["op"] + ":" + to)     # this card's own request
            if ledger.load(svc.root, rid):
                return dict(state="recorded", request_id=rid)
            return dict(state="held" if card["state"] == "held" else "unknown")
        require(card["state"] == "preview_pending")
        view = store.read(assignment, "approver")
        correction = b.get("correction")
        if op == "cancel":
            if (correction is None and view["phase"] == "offered" and not view.get("correction")
                    and view["revision"] == b["revision"]):
                withdraw(store, assignment, b["revision"])
                state = store.state()
            state["cards"][code]["state"] = "cancelled"
            store.save(state)
            return dict(state="cancelled")
        shown = view.get("brief") if correction is None else _corrected(view, correction)
        require(view["phase"] == ("offered" if correction is None else "verified")
                and view["revision"] == b["revision"] and view["route"] == b["route"]
                and shown == b["text"] and store.route(to) == b["route"] and time.time() < b["expires"],
                "The work changed since this card. Open the current card.")
        if op == "preview":
            ticket = secrets.token_urlsafe(24)
            card.pop("ready", None)
            card["preview"] = saved_handoff.digest([session, card["generation"], ticket])
            store.save(state)
            return dict(state="preview", ticket=ticket, binding=b, body=None)
        token = saved_handoff.digest([session, card["generation"], challenge])
        if op == "rendered":
            require(card.get("preview") == token)
            card["ready"] = card.pop("preview")
            store.save(state)
            return dict(state="ready")
        require(op == "approve" and card.get("ready") == token)
        card.pop("ready")
        card["state"] = "reserved"
        store.save(state)
        return _approve_and_send(store, code, b, view)


def _approve_and_send(store, code, b, view):
    assignment, to = b["assignment"], b["to"]
    if b.get("correction") is not None:
        store.apply("lead", assignment, f"send_back|{b['revision']}", "send_back", b["revision"],
                    reason=b["correction"])
        view = store.read(assignment, "approver")
        require(view["phase"] == "offered" and view["brief"] == b["text"])
    receipt = store.apply("approver", assignment, f"approve|{view['revision']}", "approve", view["revision"],
                          confirmation="Yes " + view["approval"])
    rid = ledger.request_id_for("handoff:" + b["op"] + ":" + to)
    state = store.state()
    state.setdefault("work_sent", {}).setdefault(assignment, []).append(
        dict(rid=rid, to=to, revision=receipt["revision"]))
    store.save(state)
    try:
        made = store.svc.ask({"id": store.cid}, {"text": b["text"]}, "handoff:" + b["op"], [to],
                             approval=saved_handoff.CAPABILITY)
    except Exception as exc:
        LOG.warning("work publication unconfirmed (%s)", type(exc).__name__)
        made = None
    item = made[0] if made else {}
    outcome = "sent" if item.get("ok") else "held" if item.get("unavailable") or item.get("held") else "unknown"
    state = store.state()
    state["cards"][code]["state"] = outcome
    store.save(state)
    return dict(state="recorded" if outcome == "sent" else outcome, request_id=item.get("request_id"))


def panel_action(svc, principal, cid, op, code, to="", text="", seen=""):
    """The work panel's buttons. Each is one structured operation on a named work."""
    require(enabled() and principal and principal == saved_handoff.owner())
    with lock(svc.root):
        store = Store(svc, cid)
        turn = "panel-" + secrets.token_hex(8)
        known = {a["id"]: p for p in store.pieces() for a in store.read(p)["assignments"]}
        require(code in known, "That work is not in this conversation.")
        if op in ("work_return", "work_accept", "work_withdraw"):
            require(seen, "Reload the page, then try again.")
        if op == "work_note":
            cards = add_note(store, principal, "panel", known[code], text)
            return dict(state="proposed" if cards else "noted", code=cards[0]["id"] if cards else None)
        if op == "work_send":
            return dict(state="proposed", code=send_to(store, principal, turn, known[code], to)["id"])
        if op == "work_return":
            return dict(state="proposed", code=send_back(store, principal, turn, code, text, seen)["id"])
        if op == "work_card":
            view = store.read(code)
            return dict(state="proposed", code=_card(store, principal, turn, code, store.recipient(view["route"]))["id"])
        if op == "work_accept":
            accept(store, code, text, seen)
            return dict(state="noted")
        require(op == "work_withdraw")
        withdraw(store, code, seen)
        return dict(state="noted")


def handled(root, cid, turn, title, words):
    """Saved documents stay on the earlier route: a document id is named, or one was saved in this turn."""
    saved = send_cards.Store(root)._load(cid).get("recent_save") or {}
    return not (SAVED.search((title or "") + " " + (words or "")) or saved.get("turn") == turn)


def propose(svc, principal, cid, turn, words, recipients, title):
    """The lead's structured request: a recipient, and in the title which work. The words are the owner's, whole."""
    require(enabled() and principal and principal == saved_handoff.owner())
    require(len(recipients) == 1, "Which one recipient should receive it?")
    to = recipients[0]
    match = REFERENCE.match(title or "")
    verb = match.group(1).lower() if match else None
    reference = match.group(2) if match else None
    with lock(svc.root):
        store = Store(svc, cid)
        store.route(to)
        if verb in ("work", "note", "return"):
            require(reference, "Which work? Give its W- reference in the title.")
            piece = store.find(reference)
            if verb == "note":
                cards = add_note(store, principal, turn, piece, words)
                return dict(kind="note", work=ref(piece), cards=[c["id"] for c in cards])
            if verb == "return":
                reconcile(store)
                card = send_back(store, principal, turn, _assignment_for(store, piece, to, "verified"), words)
            else:
                card = send_to(store, principal, turn, piece, to)
        else:
            opens = _open_pieces(store)
            piece = str(uuid5(NS, f"piece|{cid}|{turn}|{to}"))
            require(verb == "new" or not opens or piece in store.pieces(),
                    "Which work? " + ", ".join(ref(v["id"]) for v in opens) + " is open. Use title 'work W-...' to "
                    "send it to another recipient, 'note W-...' to add to it, 'return W-...' to ask for a "
                    "correction, or 'new ...' for separate work.")
            card = new_work(store, principal, turn, words, to)
        return dict(kind="card", work=ref(card["binding"]["work"]), card=card["id"], recipient=to,
                    text=card["binding"]["text"])


WORDS = dict(requested="preparing", assigned="preparing", offered="waiting for your approval",
             queued="approved, waiting for pickup", claimed="picked up", returned="answer being checked",
             verified="answer ready for your judgement", accepted="accepted", withdrawn="withdrawn",
             held="stopped after pickup and held")


def _past(moment):
    try:
        return datetime.fromisoformat(moment) <= datetime.now(timezone.utc)
    except (TypeError, ValueError):
        return False


def _before(moment, limit):
    try:
        return datetime.fromisoformat(moment.replace("Z", "+00:00")) < datetime.fromisoformat(limit).replace(microsecond=0)
    except (TypeError, ValueError, AttributeError):
        return False


def _status(store, assignment, sent):
    """One line saying where an assignment stands, including what the record has not caught up with."""
    phase, late = assignment["phase"], _past(assignment.get("deadline"))
    if phase == "offered":
        if late:
            return "the approval window closed; withdraw it to send again"
        return "correction waiting for your approval" if assignment.get("correction") else WORDS[phase]
    if phase in ("queued", "claimed") and sent:
        doc = ledger.load(store.svc.root, sent["rid"])
        if not doc:
            return "approved, but not confirmed as sent"
        theirs = [e for e in doc["events"] if e["actor"] == sent["to"] and e["kind"] in ("receipt", "result")]
        if theirs:
            if phase == "queued" and _past(assignment.get("deadline")) and not _before(theirs[0]["at"], assignment["deadline"]):
                return "picked up after the time window closed; not in the record"
            if any(e["kind"] == "result" for e in theirs):
                return "answered; not in the record yet"
            if phase == "queued":
                return "picked up; not in the record yet"
        if phase == "queued" and late:
            return "not picked up in time; withdraw it to send again"
    return WORDS.get(phase, phase)


def _entry_times(event):
    """When it happened, and when it was recorded if that was noticeably later."""
    recorded, occurred = event["at"], event.get("occurred")
    if not occurred:
        return dict(at=recorded)
    try:
        later = datetime.fromisoformat(recorded) - datetime.fromisoformat(occurred) > timedelta(minutes=1)
    except ValueError:
        later = False
    return dict(at=occurred, recorded=recorded) if later else dict(at=occurred)


def _summary(store, view):
    """One current outcome for a piece, with its history beneath."""
    state = store.state()
    assignments, history = [], []
    added = len(view.get("additions", []))
    seats = {view["approver"]: "You", view["lead"]: "Lead", view["coordinator"]: "Coordinator",
             view["verifier"]: "Verifier"}
    for a in view["assignments"]:
        to = store.recipient(a["route"])
        sent = (state.get("work_sent", {}).get(a["id"]) or [None])[-1]
        assignments.append(dict(
            id=a["id"], revision=a["revision"], to=to, label=store.label(to), phase=a["phase"],
            state=_status(store, a, sent), answer=a.get("answer"),
            correction=a.get("correction"), request_id=sent["rid"] if sent else None,
            missing=added - a["seen"] if a.get("seen") is not None and added > a["seen"] else 0))
        for e in store.read(a["id"])["history"]:
            who = seats.get(e["actor"]) or store.label(to)
            what = {"request": "asked", "offer": "offered to " + store.label(to), "approve": "approved",
                    "claim": "picked up", "return": "answered", "verify": "checked the answer's bytes",
                    "add": "added to the brief", "send_back": "returned for correction: " + str(e["reason"]),
                    "accept": "accepted: " + str(e["reason"]), "stop": "stopped",
                    "withdraw": "withdrawn because an outcome was recorded"}.get(e["action"])
            if what and not (e["action"] == "add" and a["id"] != view["id"]):
                entry = dict(_entry_times(e), who=who, what=what, order=e["at"],
                             to="" if e["action"] in ("add", "offer") else store.label(to))
                if e.get("answer"):
                    entry["answer"] = e["answer"]
                history.append(entry)
    live = [a for a in assignments if a["phase"] in OPEN]
    chosen = next((a for a in assignments if a["id"] == view.get("outcome")), None)
    if chosen:
        line = f"Accepted from {chosen['label']}"
    elif any(a["phase"] == "offered" for a in live):
        line = "Open: waiting for your approval"
    elif any(a["phase"] in ("queued", "claimed", "returned") for a in live):
        line = "Open: with " + ", ".join(a["label"] for a in live if a["phase"] in ("queued", "claimed", "returned"))
    elif any(a["phase"] == "verified" for a in live):
        line = "Open: an answer is ready for your judgement"
    else:
        line = "Open: nothing in progress"
    return dict(id=view["id"], ref=ref(view["id"]), question=view.get("original", view["brief"]),
                additions=[a["text"] for a in view.get("additions", [])], outcome=line,
                answer=chosen["answer"] if chosen else None, settled=bool(chosen), assignments=assignments,
                history=sorted(history, key=lambda h: h["order"]))


def project(svc, cid):
    """The panel's view. Reconciles first, so what is shown is what the record holds."""
    with lock(svc.root):
        store = Store(svc, cid)
        if not store.pieces():
            return dict(items=[], recipients=[], requests=[])
        reconcile(store)
        recent = store.pieces()[-5:]
        opens = {v["id"] for v in _open_pieces(store)}
        items, earlier = [], []
        for piece in store.pieces():
            view = store.read(piece)
            if piece in recent or piece in opens:
                items.append(_summary(store, view))
            else:                                       # older finished work stays listed, one line each
                state = "decided" if view.get("outcome") or view["phase"] == "accepted" else "closed"
                earlier.append(dict(id=piece, ref=ref(piece), question=view.get("original", view["brief"])[:160],
                                    outcome=state))
        sent = [s["rid"] for rounds in store.state().get("work_sent", {}).values() for s in rounds]
        return dict(items=items, earlier=earlier, requests=sent,
                    recipients=[dict(id=n, label=i["label"]) for n, i in store.settings["recipients"].items()])


GUIDE = """Work record for this conversation. To involve an agent, call minimoi_agent_ask with exactly one recipient.
The title says which work: 'new <purpose>' for separate work; 'work W-xxxxxxxx' to send existing work to another
agent; 'note W-xxxxxxxx' to add the owner's current message to that work's brief; 'return W-xxxxxxxx' to ask the
named recipient to correct its answer, with the owner's current message as the reason. The owner's words are used
whole; you write none of them. Nothing is sent until the owner approves the card. Never say work was sent,
picked up or answered beyond what is listed here. For a saved document use 'read wa-...' or 'review wa-...'."""


def guide(svc, cid):
    lines = [GUIDE]
    with contextlib.suppress(Exception), lock(svc.root):
        store = Store(svc, cid)
        for view in _open_pieces(store):
            states = "; ".join(f"{store.label(store.recipient(a['route']))}: {WORDS.get(a['phase'])}"
                               for a in view["assignments"])
            lines.append(f"Open {ref(view['id'])}: \"{view.get('original', view['brief'])[:160]}\" ({states})")
    return "\n".join(lines)
