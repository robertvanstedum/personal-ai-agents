"""MC's tool path in the portal (docs/design/mc_tool_path_design_2026-10-21.md). Off unless the mount's
settings have MINIMOI_MC_TOOLS=1 with MINIMOI_MC_TOOLS_ENV on the tools' served set, MINIMOI_MC_TOOLS_PRINCIPAL, the
executor credential's SHA-256 (MINIMOI_MC_TOOLS_TOKEN_SHA256) and DATABASE_URL, on the turn ledger.

Three pieces:
* ``binder``: at dispatch of a ledger-claimed owner turn, record the per-turn tool binding;
* ``attach``: start the internal tool listener on its own port (MINIMOI_MC_TOOLS_PORT, default 5011);
* ``proposals``: the owner's yes / no for MC's proposals (data-repair tickets, delegation, invites).

Guest rejects follow MINIMOI_MC_GUEST_ACTIONS=1. GitHub issue reads (public, no credential) are on with the tools
unless MINIMOI_MC_TOOLS_GITHUB=0. Changes to existing issues (comments, edits, labels, close/reopen:
MINIMOI_MC_TOOLS_COMMENTS=1) and new issues and data-repair tickets (MINIMOI_MC_TOOLS_TICKETS=1) need
MINIMOI_MC_ISSUES_TOKEN_FILE: a private file holding a GitHub token that can only write issues in MINIMOI_GITHUB_REPO.
Without it MC is told they are off. Each write still needs its own policy rule and Robert's exact yes. Handing
Robert's own message to Claude Code, Codex or Grok (minimoi_agent_ask) needs the front door
(MINIMOI_GUILD_AGENT_REQUESTS=1) and its policy rule.
"""
from __future__ import annotations

import logging
import os
import re
import uuid

from core.mc_tools.binding import served_environment

FLAG = "MINIMOI_MC_TOOLS"
_log = logging.getLogger("guild_ui.mc_tools")


def settings(environ) -> dict | None:
    environ = environ or {}
    if environ.get(FLAG) != "1" or not served_environment(environ.get("MINIMOI_MC_TOOLS_ENV") or ""):
        return None
    principal = (environ.get("MINIMOI_MC_TOOLS_PRINCIPAL") or "").strip()
    dsn = os.environ.get("DATABASE_URL")
    if not principal or not dsn or environ.get("MINIMOI_MC_TURN_LEDGER") != "1":
        return None
    agents = tuple(a for a in (environ.get("MINIMOI_MC_TOOLS_AGENTS") or "mc-chat").split(",") if a)
    return {"environment": environ["MINIMOI_MC_TOOLS_ENV"], "principal": principal, "dsn": dsn, "agents": agents,
            "token_sha256": (environ.get("MINIMOI_MC_TOOLS_TOKEN_SHA256") or "").strip().lower(),
            "port": int(environ.get("MINIMOI_MC_TOOLS_PORT") or 5011),
            "invites": environ.get("MINIMOI_MC_TOOLS_INVITES") == "1",
            "tickets": environ.get("MINIMOI_MC_TOOLS_TICKETS") == "1",
            "comments": environ.get("MINIMOI_MC_TOOLS_COMMENTS") == "1",
            "github_read": environ.get("MINIMOI_MC_TOOLS_GITHUB", "1") != "0",
            # #584: MC's web fetch through the mc-fetch container. Kill switch MINIMOI_MC_WEB_FETCH=0; also off while the
            # credential file is absent (the MC deploy writes it beside the policy, /run/secrets/mc/mc-fetch-token).
            "web_fetch": environ.get("MINIMOI_MC_WEB_FETCH", "1") != "0",
            "web_fetch_url": environ.get("MINIMOI_MC_WEB_FETCH_URL") or "http://mc-fetch:8791",
            "web_fetch_token_file": environ.get("MINIMOI_MC_WEB_FETCH_TOKEN_FILE") or "/run/secrets/mc/mc-fetch-token",
            "guest_rejects": environ.get("MINIMOI_MC_GUEST_ACTIONS") == "1",
            # Operator statement, not a check: mc-chat's gateway runs alone under its own OS user (deploy handoff §4).
            "isolated_runtime": environ.get("MINIMOI_MC_TOOLS_RUNTIME_ISOLATED") == "1",
            "standard_changes": _standard_changes(environ.get("MINIMOI_MC_TOOLS_STANDARD_CHANGES") or ""),
            "issues_token_file": environ.get("MINIMOI_MC_ISSUES_TOKEN_FILE") or "",
            "read_token_file": environ.get("MINIMOI_MC_GITHUB_READ_TOKEN_FILE") or "/run/secrets/mc/github-read-token",
            "repo": environ.get("MINIMOI_GITHUB_REPO") or "",
            # MC's Vault search (#594): vault-ask-mc on its internal network, and MC's own grant token (owner-only file).
            "vault_url": (environ.get("MINIMOI_MC_VAULT_ASK_URL") or "").strip(),
            "vault_token_file": environ.get("MINIMOI_MC_VAULT_ASK_TOKEN_FILE") or "/run/secrets/mc/vault-ask-mc-token",
            "delegation": environ.get("MINIMOI_MC_DELEGATION") == "1",
            # The code-gated build job can't run on Dev (MC front door spec §3): off there unless said otherwise.
            "build_jobs": environ.get("MINIMOI_MC_BUILD_JOBS", "0" if environ.get("MINIMOI_MC_TOOLS_ENV") == "dev" else "1") == "1",
            # Operator-installed policy and its approval record (spec §8.1); absolute paths, outside any agent's reach.
            "policy_file": environ.get("MINIMOI_MC_POLICY_FILE") or "",
            "policy_authority_file": environ.get("MINIMOI_MC_POLICY_AUTHORITY_FILE") or ""}


_POLICY_SOURCES = {}


def policy_source(cfg):
    """The one PolicySource for these files in this process, shared by the tool service and the owner's approvals,
    or None when the paths are not configured (then every tool is refused: no permissive fallback)."""
    from core.mc_tools.policy import PolicySource
    paths = (cfg.get("policy_file") or "", cfg.get("policy_authority_file") or "")
    if not all(os.path.isabs(p) for p in paths):
        return None
    if paths not in _POLICY_SOURCES:
        _POLICY_SOURCES[paths] = PolicySource(*paths)
    return _POLICY_SOURCES[paths]


def _standard_changes(value):
    """'guest_reject=SC-3@371,access_invite=SC-4@372' -> {kind: {"id", "ticket"}}: standard changes Robert pre-approved
    (change-control standard §5). Malformed entries are ignored, so a typo means 'no standard change', never wider."""
    import re
    out = {}
    for part in value.split(","):
        m = re.fullmatch(r"\s*(guest_reject|access_invite)=([A-Za-z0-9_.-]{1,40})@([1-9][0-9]{0,4})\s*", part)
        if m:
            out[m.group(1)] = {"id": m.group(2), "ticket": int(m.group(3))}
    return out


def _connect(dsn):
    import psycopg2
    return lambda: psycopg2.connect(dsn, connect_timeout=4, options="-c statement_timeout=5000 -c lock_timeout=3000")


class _NoBinding:
    """Tools off for this turn: nothing is recorded, no run is attached."""

    def __call__(self):
        return None

    def attach_run(self, run_id):
        return None

    def revoke(self):
        return "none"


NO_BINDING = _NoBinding()


class _TurnBinding:
    """Calling it records this turn's tool binding right before it is sent; ``attach_run`` then binds the exact
    runtime run the relay reports for it (spec v1.2 §7.1). Failures leave tools refused for this turn and never
    stop the turn itself."""

    def __init__(self, record, attach, revoke, prepare_depth=None):
        self._record, self._attach, self._revoke = record, attach, revoke
        self.prepare_depth = prepare_depth

    def __call__(self):
        self._record()

    def attach_run(self, run_id):
        return self._attach(run_id)

    def revoke(self):
        """The owner's Stop: fenced in this process first (cannot fail), then recorded durably. Returns "revoked"
        when the durable record holds, "fenced" when only the in-process fence does (the listener in this process
        still refuses every call; StreamRun reports it honestly)."""
        return self._revoke()


_TUTOR_STOPS = []     # the StopSender of this process, or empty while tutor access is off


def _stop_tutors(ledger_id, generation):
    """Pass the owner's Stop to tutors still working for this turn. Never waits and never fails the Stop."""
    for sender in _TUTOR_STOPS:
        try:
            sender.stop(f"ledger:{ledger_id}:{generation}")      # TurnBinding.turn_id
        except Exception:
            _log.exception("mc tools: Stop for ledger %s not passed on to the tutors", ledger_id)


def binder(services, ledger_turn, *, environ, principal, conversation_id, note_id, session_conversation_id,
           outside_words=None):
    """This turn's binding (``_TurnBinding``); a no-op when tools are off, the ledger is off or the backend is
    not OpenClaw."""
    cfg = settings(environ)
    backend = getattr(services, "mc", None)
    if (cfg is None or ledger_turn is None or principal != cfg["principal"]
            or getattr(backend, "kind", "") != "openclaw" or not hasattr(backend, "session_user")):
        return NO_BINDING
    claim, connect = ledger_turn.claim, _connect(cfg["dsn"])
    # ``outside_words``: read at dispatch, true when the turn's text carries words others wrote.
    # The exact agent this turn is sent to ("openclaw/mc-chat" -> "mc-chat"): only its calls can belong to the turn.
    runtime_agent = str(getattr(backend, "chat_model", "") or "").partition("/")[2]

    def bind():
        from core.mc_tools.binding import mark_untrusted, record
        try:
            conn = connect()
            try:
                with conn:
                    live = record(conn, ledger_id=claim.ledger_id, claim_generation=claim.generation,
                                  principal=principal, conversation_id=conversation_id, note_request_id=note_id,
                                  session_user=backend.session_user(session_conversation_id),
                                  runtime_agent=runtime_agent, environment=cfg["environment"],
                                  portal_epoch=PORTAL_EPOCH)
                    if outside_words and outside_words():      # same transaction: unmarked means unbound
                        mark_untrusted(conn, ledger_id=claim.ledger_id, claim_generation=claim.generation,
                                       principal=principal, conversation_id=conversation_id,
                                       environment=cfg["environment"])
            finally:
                conn.close()
            if not live:
                _log.warning("mc tools: ledger %s not live at dispatch; tools refused for this turn", claim.ledger_id)
        except Exception:
            _log.exception("mc tools: binding for ledger %s not recorded; tools refused for this turn", claim.ledger_id)

    attached = []                                     # the run this binding holds; a switched turn's API run moves it
    depth_pending = []

    def prepare(old_run, nonce, receipt):
        from core.mc_tools.binding import prepare_depth
        from core.mc_tools.fence import fenced
        if not attached or attached[-1] != old_run or depth_pending or fenced(claim.ledger_id, claim.generation):
            return False
        conn = connect()
        try:
            with conn:
                ok = prepare_depth(conn, ledger_id=claim.ledger_id, claim_generation=claim.generation,
                                   old_run=old_run, nonce=nonce, receipt=receipt, environment=cfg["environment"])
        finally:
            conn.close()
        if ok:
            depth_pending.append(old_run)
        return ok

    def attach(run_id):
        from core.mc_tools.binding import attach_run, move_run, attach_depth
        try:
            conn = connect()
            try:
                with conn:
                    if depth_pending:
                        bound = attach_depth(conn, ledger_id=claim.ledger_id, claim_generation=claim.generation,
                                             run_id=run_id, environment=cfg["environment"])
                    elif attached:
                        bound = move_run(conn, ledger_id=claim.ledger_id, claim_generation=claim.generation, old_run=attached[-1],
                                         new_run=run_id, environment=cfg["environment"])
                    else:
                        bound = attach_run(conn, ledger_id=claim.ledger_id, claim_generation=claim.generation, run_id=run_id,
                                           environment=cfg["environment"])
            finally:
                conn.close()
            if bound:
                attached.append(run_id)
            if not bound:
                _log.warning("mc tools: run for ledger %s not attached; tools refused for this turn", claim.ledger_id)
            return bound
        except Exception:
            _log.exception("mc tools: run for ledger %s not attached; tools refused for this turn", claim.ledger_id)
            return False
    def revoke():
        from core.mc_tools.binding import revoke as revoke_turn
        from core.mc_tools.fence import fence
        fence(claim.ledger_id, claim.generation)
        # Every tool call checks the fence, so nothing new starts. Tell the tutors before the slower record.
        _stop_tutors(claim.ledger_id, claim.generation)
        try:
            conn = connect()
            try:
                with conn:
                    revoke_turn(conn, ledger_id=claim.ledger_id, claim_generation=claim.generation)
            finally:
                conn.close()
        except Exception:
            _log.error("mc tools: Stop for ledger %s not recorded durably; fenced in this process only", claim.ledger_id,
                       exc_info=True)
            return "fenced"
        return "revoked"
    return _TurnBinding(bind, attach, revoke, prepare)


def _guests_lookup(email):
    from minimoi_portal import auth
    for g in auth.list_guests():               # any login with this email, expired too: a grant would refuse it
        if (g.get("email") or "").lower() == email:
            return g.get("username") + (", expired" if g.get("expired") else "")
    return None


def _private_token(path):
    """The token from an owner-only regular file (no symlink), or None. Never logged."""
    from .mc_context import owner_file_token
    return owner_file_token(path)


def _repo(cfg):
    from .mc_context import repo as default_repo
    return default_repo({"MINIMOI_GITHUB_REPO": cfg["repo"]} if cfg["repo"] else {})


def _issue_repo(cfg):
    """Where an issue write goes. Dev may not name the production repository, or leave the name empty
    and fall through to it. A read of the public repository is unchanged."""
    from .mc_context import DEFAULT_REPO
    chosen = _repo(cfg)
    if cfg.get("environment") == "dev" and chosen == DEFAULT_REPO:
        return None
    return chosen


def _github_post(cfg, path, payload, key, http_post, *, ok=201):
    """POST (or, with ``ok=200``, PATCH) one issue write. An ``ok`` answer carrying ``key`` (an int) is ``created``; an
    answer GitHub gives before writing anything (401/403/404/410/422) is ``refused``; anything else, including a
    timeout, is ``unknown``, never retried."""
    import requests
    from .mc_context import API
    token = _private_token(cfg["issues_token_file"])
    if token is None:
        return "refused_credential_unavailable", None
    repo = _issue_repo(cfg)
    if repo is None:
        return "refused_dev_production_repo", None
    send = http_post or (requests.post if ok == 201 else requests.patch)
    try:
        r = send(f"{API}/repos/{repo}{path}", json=payload, timeout=(5, 15), allow_redirects=False,
                 headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                          "X-GitHub-Api-Version": "2022-11-28"})
    except Exception:
        return "unknown", None
    if r.status_code in (401, 403, 404, 410, 422):
        # Retain a bounded diagnostic, never provider response text or credentials.
        return "refused_http_" + str(r.status_code), None
    try:
        value = r.json().get(key) if r.status_code == ok else None
    except ValueError:
        value = None
    return ("created", value) if type(value) is int else ("unknown", None)


def issue_filer(cfg, *, http_post=None):
    """``file_issue(title, body, labels=()) -> (state, number)`` for new issues, or None while tickets are off."""
    if not cfg["tickets"] or _private_token(cfg["issues_token_file"]) is None:
        return None

    def file_issue(title, body, labels=()):
        payload = {"title": title, "body": body, **({"labels": list(labels)} if labels else {})}
        return _github_post(cfg, "/issues", payload, "number", http_post)
    file_issue.repo = _issue_repo(cfg)
    return file_issue


def issue_commenter(cfg, *, http_post=None):
    """``comment_issue(number, body) -> (state, comment id)``, or None while comments are off."""
    if not cfg["comments"] or _private_token(cfg["issues_token_file"]) is None:
        return None

    def comment_issue(number, body):
        if type(number) is not int or not 1 <= number <= 99999:
            return "refused", None
        return _github_post(cfg, f"/issues/{number}/comments", {"body": body}, "id", http_post)
    comment_issue.repo = _issue_repo(cfg)
    return comment_issue


def issue_updater(cfg, *, http_patch=None):
    """``update_issue(number, fields) -> (state, number)``: one PATCH of title, body, labels and/or state, or None while
    issue changes (MINIMOI_MC_TOOLS_COMMENTS) are off."""
    if not cfg["comments"] or _private_token(cfg["issues_token_file"]) is None:
        return None

    def update_issue(number, fields):
        if type(number) is not int or not 1 <= number <= 99999 or not fields \
                or set(fields) - {"title", "body", "labels", "state"}:
            return "refused", None
        return _github_post(cfg, f"/issues/{number}", dict(fields), "number", http_patch, ok=200)
    update_issue.repo = _issue_repo(cfg)
    return update_issue


def github_reader(cfg, *, http_get=None):
    if not cfg["github_read"]:
        return None
    import requests
    from core.mc_tools.github import GitHubIssues
    return GitHubIssues(http_get or requests.get, repo=_repo(cfg), token=_private_token(cfg.get("read_token_file", "")))


def github_api_reader(cfg, *, http_get=None):
    """MC's generic read-only GitHub API reader (#543), on the same switch and read token as ``github_reader``."""
    if not cfg["github_read"]:
        return None
    import requests
    from core.mc_tools.github_api import GitHubRepoReader
    return GitHubRepoReader(http_get or requests.get, repo=_repo(cfg),
                            token=_private_token(cfg.get("read_token_file", "")))


def web_fetcher(cfg, *, http_post=None):
    """MC's web fetch client (#584), or None: switched off, or no mc-fetch credential on this host."""
    if not cfg.get("web_fetch"):
        return None
    token = _private_token(cfg.get("web_fetch_token_file", ""))
    if not token or len(token) < 32:
        return None
    import requests
    from core.mc_tools.web_fetch import WebFetcher
    try:
        return WebFetcher(http_post or requests.post, endpoint=cfg["web_fetch_url"], token=token)
    except ValueError:
        _log.warning("mc tools: web fetch not configured (endpoint or credential invalid)")
        return None


def vault_searcher(cfg, *, http_post=None):
    """MC's Vault search (#594), or None (the tool reads unavailable) while the URL is unset or not internal. The token is
    re-read on every call, so a rotation applies without a restart; a missing token answers ``vault_unauthorized``."""
    if not cfg.get("vault_url"):
        return None
    from core.mc_tools.vault_search import VaultSearch
    token_file = cfg.get("vault_token_file", "")
    try:
        return VaultSearch(cfg["vault_url"], lambda: _private_token(token_file), http_post=http_post)
    except ValueError:
        _log.warning("mc tools: MINIMOI_MC_VAULT_ASK_URL is not an internal http address; Vault search off")
        return None


def _guest_people():
    """Display names and emails of every guest login, expired too: names that must never appear in public text."""
    from minimoi_portal import auth
    return [f"{g.get('display_name') or ''} {g.get('email') or ''}" for g in auth.list_guests()]


def owns_actions(environ, principal) -> bool:
    """Whether MC's typed tools own its action intents for this owner in this deploy (spec v1.2 A15). Then, and for the
    whole deploy, no regex owns the same intent: the owner's guest-rejection and "Remember:" phrases, and MC's own
    JOB: / ASK / MEETING lines, act on nothing. One switch, fixed at start: never per sentence, never on a model
    failure. File delivery and the owner's other commands are unaffected."""
    try:
        cfg = settings(environ or {})
    except Exception:
        return False
    return cfg is not None and principal == cfg["principal"]


def card_is_open(environ, principal, codes) -> bool:
    """Whether Master Craftsman has the card a reply points to: with codes, one of them open or already approved; with
    none, any open card of the owner's, in any conversation (a meeting turn gets a conversation of its own). Also True
    when that cannot be read: the platform never says what it does not know."""
    cfg = settings(environ)
    if cfg is None or cfg["principal"] != principal:
        return True
    mine = "principal_id=%s AND environment=%s"
    live = "state='pending' AND expires_at > clock_timestamp()"
    owner = (principal, cfg["environment"])
    try:
        conn = _connect(cfg["dsn"])()
        try:
            with conn, conn.cursor() as cur:
                if codes:
                    cur.execute(f"""SELECT 1 FROM guild.mc_tool_proposals WHERE {mine} AND code = ANY(%s)
                        AND (state='confirmed' OR ({live})) LIMIT 1""", (*owner, list(codes)))
                else:
                    cur.execute(f"""SELECT 1 FROM guild.mc_tool_proposals WHERE {mine} AND {live}
                        UNION ALL SELECT 1 FROM guild.mc_guest_proposals WHERE {mine} AND {live} LIMIT 1""",
                                (*owner, *owner))
                return cur.fetchone() is not None
        finally:
            conn.close()
    except Exception:
        _log.warning("mc tools: open cards could not be read")
        return True


def guard_card_claims(environ, principal, reply: str) -> str:
    """``reply``, with the platform's line when it asks for a yes and Master Craftsman has no such card."""
    from domains.cos.claim_truth import enforce_card_claims
    guarded, unbacked = enforce_card_claims(reply, lambda codes: card_is_open(environ, principal, codes))
    if unbacked:
        _log.warning("mc tools: a reply invited an approval with no card open")
    return guarded


def _conversation_floor(services, principal, conversation_id):
    """The notes floor of the owner's own, unarchived conversation, or None."""
    from .conversations import conversations_of
    conv = conversations_of(services).get(conversation_id, principal)
    if not isinstance(conv, dict) or conv.get("principal") != principal or conv.get("archived"):
        return None
    base, nf = services.floor, conv.get("notes_floor")
    return base if not nf or nf == base.floor else base.for_floor(nf)


def proposal_shower(services, principal):
    """``show(conversation_id, note_key, text) -> bool``: the platform keeps a proposal, word for word, as its own note
    in that conversation, so Robert approves what the platform showed, not MC's retelling (review P1-1). The note key
    is the proposal's own: a repeat keeps one note, and different text under it is refused (spec §9.1).

    ``owner_turn`` is the tool binding's owner note. When it is a voice consult's note, a notice (a kept or undone
    lesson) is tagged with that voice session before it is written, so it is withheld while the session is live and
    revealed with it (mc_voice_reveal.tag_for_turn). A proposal card is NOT tagged, on purpose: Robert approves the exact
    card the platform showed, by its code (review P1-1, spec §9.1), so it stays on the page while voice is live."""
    def show(conversation_id, note_key, text, owner_turn=None):
        from .stores import GUILD_PLATFORM
        try:
            floor = _conversation_floor(services, principal, conversation_id)
            if floor is None:
                return False
            if owner_turn is not None and not note_key.startswith(PROPOSAL_CARD_PREFIX):
                from .mc_voice_reveal import tag_for_turn
                try:
                    tag_for_turn(floor, owner_turn, note_key)
                except Exception:                              # the notice still goes; it may show while voice is live
                    _log.exception("mc tools: voice session tag not kept")
            return floor.add_note(note_key, text, GUILD_PLATFORM, area="Guild", page="mc").outcome == "kept"
        except Exception:
            _log.exception("mc tools: proposal could not be shown")
            return False
    show.owner_turn = True                         # core.mc_tools.service passes the binding's owner note to this shower
    return show


PROPOSAL_CARD_PREFIX = "mc-tool-proposal-"         # core.mc_tools.offers.note_key


# This portal process's tool-admission epoch (core.mc_tools.binding.start_portal_epoch): recorded before the listener
# accepts traffic; turns recorded by an earlier process are revoked then, and only this epoch's turns are admitted.
PORTAL_EPOCH = str(uuid.uuid4())

_HEALTH_DOMAINS = {"Curator": "curator", "Mein Deutsch": "german", "Meu Português": "portuguese", "Guild": "guild"}


def domain_health_reader(environ, origin):
    """``domain_health() -> {domain_id: {state, evidence, observed_at}}`` from the deployment's fixed liveness probe
    (adapters.domain_health): ok when /health answered as that service, down when it failed, unknown when this
    deployment does not check (A09: unavailable is told apart from absent). Never follows a caller URL."""
    def domain_health():
        from .. import config as portal_config
        from .adapters.domain_health import snapshot
        origins = {name: getattr(portal_config, name, None)
                   for name in ("CURATOR_BACKEND", "GERMAN_BACKEND", "PORTUGUESE_BACKEND")}
        out = {}
        for label, value in snapshot(origins, origin=origin, environ=environ):
            reason = getattr(value, "error", None) or getattr(value, "reason", None) or ""
            state = "ok" if value.ok else ("down" if "unavailable" in str(reason) or "failed" in str(reason)
                                           else "unknown")
            out[_HEALTH_DOMAINS.get(label, label)] = {"state": state, "evidence": value.evidence,
                                                      "observed_at": value.observed_at}
        return out
    return domain_health


def handoff_receiver(services, cfg, url_prefix=""):
    """``receive(body) -> acknowledgement`` for the Chief of Staff's handoffs (core.mc_tools.handoffs): one Guild
    conversation per transfer (the conversation store's idempotent create), the platform note under a key fixed by the
    transfer id, read back before acknowledging."""
    from core.mc_tools import handoffs
    from .conversations import conversations_of
    from .stores import GUILD_PLATFORM
    principal = cfg["principal"]

    def deliver(transfer_id, title, text):
        store = conversations_of(services)
        conv, repeated = store.create(principal, key=f"mc-handoff-{transfer_id}")
        if not repeated:
            conv = store.rename(conv["id"], principal, title)
        floor = _conversation_floor(services, principal, conv["id"])
        key = f"mc-handoff-{transfer_id}"
        if floor is None or floor.add_note(key, text, GUILD_PLATFORM, area="Guild", page="mc").outcome != "kept":
            raise handoffs.HandoffUnknown("handoff_unconfirmed")      # never "refused": the note may exist (H1)
        return conv["id"], key

    def read_back(conversation_id, note_ref):
        note = proposal_reader(services, principal)(conversation_id, note_ref)
        return note.get("text") if note else None

    def link_for(conversation_id):
        from urllib.parse import quote
        return f"{url_prefix}/guild/build?c={quote(str(conversation_id), safe='')}"

    def receive(body):
        return handoffs.receive(_connect(cfg["dsn"]), body, principal=principal, environment=cfg["environment"],
                                deliver=deliver, read_back=read_back, link_for=link_for)
    return receive


def _mc_registers(environ, principal, origin):
    """MC's own work register for this mount (mc_registers.configured_store), or None: then gaps are not recorded."""
    try:
        from .mc_registers import configured_store
        return configured_store(environ, principal, origin)
    except Exception:
        _log.warning("mc tools: work register unavailable; gap follow-ups are off")
        return None


def owner_note_reader(services, principal):
    """``read_owner_note(conversation_id, note_request_id) -> note | None``: Robert's own kept, on-record note in his
    own conversation (FloorStores.get_owner_note: owner author, on record, bounded). A preference is kept only from
    its exact words (spec §10.2). Raises when the store cannot answer."""
    def read_owner_note(conversation_id, note_request_id):
        floor = _conversation_floor(services, principal, conversation_id)
        return None if floor is None else floor.get_owner_note(note_request_id, principal)
    return read_owner_note


def conversation_exporter(services, principal):
    """Only this bound owned on-record floor, freshly authorized before and after the single-statement snapshot."""
    from .conversations import conversations_of
    from .mc_conversation_export import render
    def authorize(conversation_id):
        conv=conversations_of(services).get(conversation_id, principal, migrate_legacy=False)
        if (not isinstance(conv,dict) or conv.get('principal')!=principal or conv.get('archived') or
                conv.get('record_mode','on_record')!='on_record' or conv.get('legacy') or
                conv.get('notes_floor') != services.floor.floor + '/' + conversation_id):
            raise ValueError('export_snapshot_unavailable')
        return conv
    def export(conversation_id, note_request_id):
        conv=authorize(conversation_id)
        base=services.floor
        floor=base if base.floor==conv['notes_floor'] else base.for_floor(conv['notes_floor'])
        rows=floor.export_notes_snapshot(note_request_id,principal)
        fresh=authorize(conversation_id)
        if any(fresh.get(k)!=conv.get(k) for k in ('principal','notes_floor','scope','record_mode')):
            raise ValueError('export_snapshot_unavailable')
        return render(rows,boundary_request=note_request_id,principal=principal)
    export.authorize=authorize  # Recheck scope at final execution admission without recapturing the frozen bytes.

    return export


def continuity_reader(services, principal):
    """``read(conversation_id, note_request_id, after_id) -> notes``: this owner's on-record notes before his current one,
    under the same fresh authorization as the conversation export. Anything else raises."""
    authorize = conversation_exporter(services, principal).authorize

    def read(conversation_id, note_request_id, after_id):
        conv = authorize(conversation_id)
        base = services.floor
        floor = base if base.floor == conv['notes_floor'] else base.for_floor(conv['notes_floor'])
        rows = floor.notes_before_snapshot(note_request_id, principal, after_id)
        if any(r.get('author_kind') == 'owner' and r.get('who') != principal for r in rows):
            raise ValueError('notes_snapshot_unavailable')
        fresh = authorize(conversation_id)
        if any(fresh.get(k) != conv.get(k) for k in ('principal', 'notes_floor', 'scope', 'record_mode')):
            raise ValueError('notes_snapshot_unavailable')
        return rows
    return read


def handoff_reader(services, principal):
    """#756: ``read(conversation_id, owner_text) -> {"name", "text"} | None``: the pasted text his send means (agent_ask.pick_handoff), read from
    this owner's own conversation under the same fresh authorization as the conversation export. Raises when it cannot be read whole."""
    authorize = conversation_exporter(services, principal).authorize

    def read(conversation_id, owner_text):
        from .agent_ask import pick_handoff
        from .conversations import conversations_of
        conv = authorize(conversation_id)
        doc = pick_handoff(owner_text, conv.get("documents") or [])
        if doc is None:
            return None
        if doc.get("truncated"):
            raise ValueError("handoff_truncated")
        return {"name": doc["name"], "text": conversations_of(services).document_text(conversation_id, principal, doc["id"])}
    return read


def proposal_reader(services, principal):
    """``read_shown(conversation_id, note_key) -> note | None``: the platform's own note under that key, read back from
    the owner's conversation, so an offer becomes approvable only once its card is really there (spec §9.1, A04).
    Raises when the store cannot answer: the caller then leaves the offer unapprovable, never guesses."""
    def read_shown(conversation_id, note_key):
        from .stores import GUILD_PLATFORM
        floor = _conversation_floor(services, principal, conversation_id)
        if floor is None:
            return None
        note = floor.get_note(note_key)
        return note if note is not None and note.get("who") == GUILD_PLATFORM.id else None
    return read_shown


FILES_BY_TOOL_REFUSED = ("Not sent. Your message asks for files to go with it, and this way of asking the agents cannot "
                         "send files. Nothing was put to any agent.")


class AgentAsker:
    """MC's tool's way through the front door (agent_ask.AskService, the request ledger at <store>/agent_requests).
    ``check`` is the ASK line's own owner-intent check on Robert's kept note, run before anything is recorded: the
    agents MC names must be exactly the agents his own words ask, never inferred, quoted, negated or broadened.
    Calling it asks them: ``(conversation_id, note_text, note_request_id, to) -> (made, words)``.
    ``earlier_notes`` is continuity_reader's ``read``: only ``admit`` uses it, for a recipient choice or an explicit thread follow-up."""

    def __init__(self, asks, earlier_notes=None, handoffs=None):
        self.asks = asks
        self.earlier_notes = earlier_notes
        self.handoffs = handoffs                 # #756: handoff_reader's ``read``, or None (no pasted text ever travels)

    def instruction(self, note_request_id, note_text):
        """The part of a note that came through CoS that he says to MC (cos_delivery.instruction); any other note as it is.
        The caller passes this, never the whole delivered message, to ``admit`` and to the call itself."""
        from .cos_delivery import instruction
        return instruction(note_request_id, note_text)

    def admit(self, conversation_id, note_request_id, note_text, to):
        """(the words to send, None) or (None, (code, plain words)). His note itself first; failing that, a note that only
        names an agent, answering MC's question, sends his instruction from just before it (agent_ask.answered_ask)."""
        from . import handoff_continuity, work_threads
        if work_threads.REPLY.fullmatch(note_text):
            try:
                work_threads.thread_reply(self.asks, self.earlier_notes, conversation_id, note_request_id,
                                          note_text, to, record=False)
                return note_text, None
            except Exception:
                return None, ("question_unavailable", "I could not bind this reply to one current question. Nothing was sent.")
        follow = handoff_continuity.FOLLOWUP.fullmatch(note_text.strip())
        if follow and handoff_continuity.enabled() and work_threads.enabled():
            recipient = follow["agent"].lower()
            try:
                if list(to) == [recipient.replace(" ", "-")]:
                    words = handoff_continuity.thread_question(
                        self.earlier_notes, conversation_id, note_request_id, recipient, handoff_continuity.owner())
                    if not self._already_asked(conversation_id, words, to):
                        return words, None
            except (ValueError, TypeError, OSError, KeyError):
                pass
            return None, ("question_unavailable", "I couldn't verify one question and recipient. Nothing was sent.")
        pair = work_threads.paired_checks(note_text)
        if pair:
            if (not work_threads.enabled() or sorted(pair) != sorted(to)
                    or self.asks.scrub(note_text) != note_text):
                return None, ("owner_intent_mismatch", "Both named recipients must match the original instruction. Nothing sent.")
            return note_text, None
        mismatch = self.check(note_text, to)
        if mismatch is None:
            return self._with_item(conversation_id, note_request_id, note_text)
        from .agent_ask import OWNER_FILES_REFUSED, answered_ask, is_bare_answer
        if self.earlier_notes is None or not is_bare_answer(note_text):
            return None, mismatch
        try:
            earlier = self.earlier_notes(conversation_id, note_request_id, 0)
            words, refusal = answered_ask(note_text, earlier, to)
        except Exception:
            return None, mismatch                # what cannot be read authorizes nothing
        if refusal == OWNER_FILES_REFUSED:
            return None, ("owner_files_unsupported", FILES_BY_TOOL_REFUSED)
        if refusal or self._already_asked(conversation_id, words, to):
            return None, mismatch
        return words, None

    def _with_item(self, conversation_id, note_request_id, note_text):
        """(the words to send, None) or (None, refusal). The recipients were already checked on his words alone: an item
        attached here cannot name anyone. "Send this to Claude Code" carries the latest prior message, labelled with its true
        author, from the record; words that came through CoS with an item carry that item. Nothing here comes from the model."""
        from .agent_ask import ITEM_UNAVAILABLE, SUBJECT_MISSING, Carried, attached_item, carried_context, pointed_at, subject_missing, written_out
        from .cos_delivery import is_delivered_note
        hint = pointed_at(note_text)
        if hint is None and not is_delivered_note(note_request_id):
            if self.earlier_notes is None:
                return note_text, None
            try:                                 # F1: words that lean on the conversation take its last exchanges along
                earlier = self.earlier_notes(conversation_id, note_request_id, 0)
                whole, missing = written_out(note_text, earlier)
                if missing:                      # "all 3 issues" and no message here that holds them (issue 756)
                    return None, ("no_subject", missing)
                context = whole if whole != note_text else carried_context(note_text, earlier)
            except Exception:
                return note_text, None           # what cannot be read is never guessed at: his words go alone
            if context is None and subject_missing(note_text, earlier):
                return None, ("no_subject", SUBJECT_MISSING)
            return (context if context is not None else note_text), None
        try:
            earlier = self.earlier_notes(conversation_id, note_request_id, 0) if self.earlier_notes is not None else None
        except Exception:
            earlier = None                       # what cannot be read is never guessed at
        composed = attached_item(note_text, earlier, note_request_id, hint) if earlier is not None else None
        if composed is None:
            return (None, ("no_referent", ITEM_UNAVAILABLE)) if hint is not None else (note_text, None)
        from core.agent_requests import ACTION_MAX
        if len(composed) > ACTION_MAX:           # a message through CoS may fill the whole request: never drop its items unsaid
            return None, ("request_too_long", "Not sent. His message is too long to go to an agent together with the earlier "
                          "messages it leans on. Nothing was put to any agent. Ask him for a shorter one.")
        # F2: an item placed inside the words is counted as having gone, so the receipt cannot say "only the words went".
        return Carried(composed, ["the messages that came with it through CoS" if hint is None
                                  else "the earlier message his words point at"]), None

    def _already_asked(self, conversation_id, words, to):
        """That instruction already went to one of these agents: a name given afterwards must not make a second request."""
        from core import agent_requests as ar
        action = self.asks.scrub(words)
        return any(d["request"].get("to") in to and d["request"].get("action") == action
                   for d in ar.for_conversation(self.asks.root, conversation_id))

    def check(self, note_text, to):
        """None when Robert's own words ask exactly these agents, else (code, plain words)."""
        from .agent_ask import owner_ask_proposal, refused_words
        got, refusal = owner_ask_proposal(note_text, {"to": list(to), "files": None}, ())
        if refusal:
            return "owner_intent_mismatch", refused_words(note_text, refusal).replace("**", "")
        if got.get("files"):
            return "owner_files_unsupported", FILES_BY_TOOL_REFUSED
        return None

    def typed(self, conversation_id, to, request_id, action, envelope, attachment=None):
        """A typed review or analysis request (MC front door spec §4.2); a pull request review carries its diff (chain break 18)."""
        return self.asks.ask_typed(conversation_id, to, request_id, action, envelope, attachment=attachment)

    def scrub(self, text):
        return self.asks.scrub(text)

    def withdraw(self, conversation_id, request_id):
        return self.asks.withdraw_typed(conversation_id, request_id)

    def __call__(self, conversation_id, note_text, note_request_id, to, pr_attachment=None, request_kind="ask"):
        from . import work_threads
        if work_threads.REPLY.fullmatch(note_text):
            if pr_attachment:
                raise ValueError("unexpected reply attachment")
            made = work_threads.thread_reply(self.asks, self.earlier_notes, conversation_id, note_request_id,
                                             note_text, to, record=True)
            return [made], work_threads.words([made])
        attachment = None
        if self.handoffs is not None:
            from .agent_ask import HANDOFF_TRUNCATED
            try:
                attachment = self.handoffs(conversation_id, note_text)
            except ValueError as exc:
                words = HANDOFF_TRUNCATED if str(exc) == "handoff_truncated" else (
                    "Not sent. Your message speaks of a pasted hand-off, and it could not be read just now. Nothing was put to any agent.")
                return [{"request_id": None, "to": t, "ok": False, "error": words} for t in to], words
            except Exception:
                words = "Not sent. Your message speaks of a pasted hand-off, and it could not be read just now. Nothing was put to any agent."
                return [{"request_id": None, "to": t, "ok": False, "error": words} for t in to], words
        if attachment is None and pr_attachment is not None:   # a pasted hand-off wins; else the named PR's diff (break 49)
            attachment = pr_attachment
        pair = work_threads.paired_checks(note_text)
        if pair:
            if attachment is not None or sorted(pair) != sorted(to) or not work_threads.enabled():
                raise ValueError("Paired check changed")
            made = work_threads.ask(self.asks, {"id": conversation_id}, {"text": note_text}, note_request_id, to)
            return made, self.asks.words(made)
        made = self.asks.ask({"id": conversation_id}, {"text": note_text}, note_request_id, list(to), attachment=attachment,
                              **({"request_kind": request_kind} if request_kind != "ask" else {}))
        if pr_attachment is not None and attachment is pr_attachment:     # what went, for MC's words (finding 1)
            name = pr_attachment.get("name")
            for m in made:
                if m.get("ok") and (m.get("attached") or {}).get("name") == name:
                    m["pr_attached"] = True
        return made, self.asks.words(made)


def build_log_store(environ):
    """The live Build Log (MC front door spec §4.1), or None where the portal only shows the repository copy."""
    # The mount's filtered settings don't carry the queue path; it is the portal's own config, as the Build Log page reads it.
    from minimoi_portal import config as portal_config
    path = (environ.get("GUILD_QUEUE_PATH") or portal_config.GUILD_QUEUE_PATH or "").strip()
    if not path:
        return None
    from domains.guild.queue_store import QueueStore
    return QueueStore(path)


def build_log_status_setter(environ, cfg):
    """``set_status(proposal) -> (state, detail)`` over the live Build Log for an approved status change (GitHub issue
    950), or None where there is no live Build Log: the proposal handler then refuses the kind and changes nothing."""
    store = build_log_store(environ)
    if store is None:
        return None
    from core.mc_tools.build_log_status import applier
    return applier(store, principal=cfg["principal"])


def agent_asker(asks, earlier_notes=None, handoffs=None):
    """An AgentAsker over the front door, or None while MINIMOI_GUILD_AGENT_REQUESTS is off."""
    return None if asks is None else AgentAsker(asks, earlier_notes, handoffs)


def build_service(cfg, *, lessons_root=None, lessons_env=None, invites=None, show=None, read_shown=None,
                  read_owner_note=None, domain_health=None, registers=None, board=None, export_conversation=None, recall_source=None,
                  agent_ask=None, build_log=None):
    from core.activity import config as activity_config
    from core.mc_tools.service import ToolService
    lessons = None
    if lessons_root and os.path.isabs(lessons_root) and lessons_env in ("dev", "prod"):
        from core.mc_lessons.ledger import LessonLedger
        lessons = LessonLedger(lessons_root, principal=cfg["principal"], environment=lessons_env)
    tools = ToolService(_connect(cfg["dsn"]), principal=cfg["principal"], environment=cfg["environment"],
                       allowed_agents=cfg["agents"], lessons=lessons, delegation=cfg["delegation"],
                       build_jobs=cfg["build_jobs"],
                       invites=cfg["invites"] if invites is None else invites,
                       tickets=issue_filer(cfg) is not None, comments=issue_commenter(cfg) is not None,
                       issue_repo=_issue_repo(cfg),          # named on every issue card before Robert's yes (#585)
                       guest_rejects=cfg["guest_rejects"], github=github_reader(cfg), github_api=github_api_reader(cfg),
                       web_fetch=web_fetcher(cfg), vault_search=vault_searcher(cfg), show=show, read_shown=read_shown,
                       isolated_runtime=cfg["isolated_runtime"], people=_guest_people,
                       standard_changes=cfg["standard_changes"],
                       guests_lookup=_guests_lookup, policy=policy_source(cfg), read_owner_note=read_owner_note,
                       domain_health=domain_health, registers=registers, board=board, export_conversation=export_conversation, recall_source=recall_source,
                       artifact_root=artifact_root(os.environ), agent_ask=agent_ask, build_log=build_log,
                       # MC's build update (CoS 1.2 spec section 4.4): MINIMOI_ACTIVITY_DIR names the portal's
                       # data/activity/guild-build/ folder; off unless it and MINIMOI_ACTIVITY_ENVIRONMENT are set.
                       # The Action Log (specs/action-log.md): off unless MINIMOI_ACTION_LOG is on and the portal
                       # holds MC's seat token for the task service (PARTNERSHIP_TASKS_URL, PARTNERSHIP_MC_TOKEN_FILE).
                       actions=_actions_client(os.environ),
                       activity_update=activity_config.writer_from_environ(
                           domain="guild-build", part="update", metric="build_update", service="minimoi-portal"))
    # An action MC saves carries the work thread of the conversation it was saved in. The portal looks the thread up
    # from the turn's own conversation and signs the save; the model never names a thread.
    from core.mc_tools import actions
    tools.action_thread, tools.action_context = _action_thread, actions.context_from_environ(os.environ)
    return tools


def _actions_client(environ):
    from core.mc_tools import actions
    return actions.client_from_environ(environ)


def _action_thread(conversation_id):
    """The reference of the work thread opened from this conversation, or None. Off while work threads are off."""
    from . import work_threads
    if not work_threads.installation():
        return None
    work = work_threads.find(conversation_id)
    return "T-" + str(work).replace("-", "")[:8].lower() if work else None


def artifact_root(environ):
    """Where MC's governed artifacts live, as the MC runtime names it (plan D4). Unset keeps the original Mac default
    (core/mc_tools/host_artifacts.ROOT); MC's own container on EC2 uses /opt/minimoi/mc/artifacts at the same path."""
    root = str(environ.get("MINIMOI_MC_ARTIFACT_ROOT", "") or "").strip()
    return root if root and os.path.isabs(root) and os.path.normpath(root) == root else None


def _charters(environ):
    """The approved helper charters, or None (helpers off). A charter that doesn't match its approval turns only helpers off."""
    from services.partnership_tasks.charters import CharterRefused, load_if_approved
    try:
        return load_if_approved(environ)
    except (CharterRefused, OSError, ValueError) as exc:
        _log.warning("mc tools: helpers off (%s)", type(exc).__name__)
        return None


def delegation_job_reader(app, blueprint_name, principal):
    """minimoi_delegate_result's source (#693): the mount's own job manager, asked for one delegated job of a
    conversation and this owner. Resolved at call time (the manager is attached after this listener); with jobs off it
    raises, and the tool says the records could not be read."""
    def read(conversation_id, job_id=None):
        mgr = (app.extensions.get(blueprint_name) or {}).get("jobs")
        if mgr is None:
            raise LookupError("jobs_off")
        return mgr.report(conversation_id, principal, job_id)
    return read


def runner_away_reader(app, blueprint_name):
    """Whether a delegated job for ``actor`` could start now, from the mount's own job manager (attached later, so
    resolved at call time). None when it could, or when this mount has no delegation to ask."""
    def read(actor):
        mgr = (app.extensions.get(blueprint_name) or {}).get("jobs")
        ask = getattr(getattr(mgr, "relay", None), "away", None)
        return ask(actor) if ask is not None else None
    return read


def tasks_adapter(environ):
    """Partnership v1.1 (B4 v0.6): MC's tracked-work tools, seat ``mc``. Off unless the task service URL, MC's seat
    token file (private, held by this portal process, never by the agent), the card commit and the environment are
    all set; then MC's policy still decides whether each tool is offered."""
    url = str(environ.get("PARTNERSHIP_TASKS_URL", "") or "").strip()
    token_file = str(environ.get("PARTNERSHIP_MC_TOKEN_FILE", "") or "").strip()
    card_ref = str(environ.get("PARTNERSHIP_CARD_REF", "") or "").strip()
    env = str(environ.get("PARTNERSHIP_ENVIRONMENT", "") or "").strip()
    if not (url and token_file and card_ref and env):
        return None
    try:
        from core.mc_tools.tasks_adapter import TasksAdapter
        from services.partnership_tasks.client import TaskClient, read_token
        # The platform seat's token, held beside MC's. Without it "build it" is off and nothing else changes.
        platform_file = str(environ.get("PARTNERSHIP_MC_PLATFORM_TOKEN_FILE", "") or "").strip() \
            or os.path.join(os.path.dirname(token_file), "platform.token")
        platform = TaskClient(url, lambda: read_token(platform_file)) if os.path.isfile(platform_file) else None
        return TasksAdapter(TaskClient(url, lambda: read_token(token_file)), environment=env, card_ref=card_ref, platform=platform, charters=_charters(environ))
    except Exception as exc:                               # a bad configuration turns off only these tools
        _log.warning("mc tools: tracked-work tools off (%s)", type(exc).__name__)
        return None


def board_adapter(app, environ, services, cfg):
    if environ.get("MINIMOI_BOARD_ACTIONS") != "1" or environ.get("MINIMOI_BOARD_ENV") != cfg["environment"]:
        return None
    import hashlib
    import hmac
    from core.mc_tools.board_adapter import BoardAdapter
    secret = app.secret_key.encode() if isinstance(app.secret_key, str) else app.secret_key
    if not secret or getattr(services, "floor", None) is None:
        return None
    def item_allowed(principal, item):
        if principal != cfg["principal"]:
            return False
        value = services.queue.get_item(item)
        return value.ok and value.data is not None
    return BoardAdapter(floor=services.floor.floor, cursor_key=hmac.new(secret,b"minimoi-board-cursors-v1",hashlib.sha256).digest(),
                        item_allowed=item_allowed)


RECALL_SWITCH = "MINIMOI_MC_RECALL"


def recall_source_for(environ, services, principal):
    """minimoi_recall's source wherever MINIMOI_MC_RECALL=1, on any environment, else None (the tool then refuses as
    ``recall_off``, naming this switch). The switch is the operator's: docker-compose.prod.yml sets it with
    MINIMOI_MC_TOOLS, and the prod policy admits recall_v1 (f0f3717f). Until #881 a leftover dev-only test here kept it
    off on production and staging while MC was still offered the tool."""
    if environ.get(RECALL_SWITCH) != "1":
        return None
    from .mc_recall import Source as RecallSource
    return lambda: RecallSource(services, principal)


def host_facts(environ, base_url):
    """What this portal process knows about itself, for the live-status reading: which host it is (from its own public
    address) and which commit its image build was given (docker/Dockerfile.portal's MINIMOI_BUILD_COMMIT argument; a
    file in the code folder could be left over from an earlier build). A build given none is said to be unknown, never
    guessed."""
    from urllib.parse import urlparse
    name = (urlparse(base_url or environ.get("BASE_URL", "") or "").hostname or "").lower()
    role = ("production" if name in ("minimoi.ai", "www.minimoi.ai") else
            "staging" if name == "dev.minimoi.ai" else "unknown")
    for value, source in ((environ.get("MINIMOI_BUILD_COMMIT") or os.environ.get("MINIMOI_BUILD_COMMIT"),
                           "what the image build recorded; files layered on it later are not counted"),
                          (environ.get("PARTNERSHIP_CARD_REF"),
                           "the release reference setting, which can be older than the code")):
        if re.fullmatch(r"[0-9a-f]{40}", str(value or "").strip()):
            return {"role": role, "commit": str(value).strip(), "commit_source": source}
    return {"role": role, "commit": None, "commit_source": None}


def readings_for(environ, cfg, *, base_url="", prefix="", ledger_root=None, reader=None, asks=None):
    """INIT-2026-0029 block 3's readings: GitHub through MC's own read switch, the owner-waiting view and the agent
    request ledger where this host keeps them."""
    from core.mc_tools.readings import Readings
    from core.mc_notes import mirror
    from .work_threads import ThreadReader
    from . import owner_waiting
    waiting = None
    if owner_waiting.enabled(environ):
        waiting = lambda: owner_waiting.view(environ, prefix=prefix, ledger_root=ledger_root)
    requests = None
    if ledger_root is not None and os.path.isdir(str(ledger_root)):
        requests = lambda: open_agent_requests(str(ledger_root))
    queue = None
    store = build_log_store(environ)
    if store is not None:                        # #913: the Build Log page's own reader over the same file
        from .adapters import LiveBuildQueue
        queue = LiveBuildQueue(store)
    return Readings(reader if reader is not None else github_api_reader(cfg),
                    facts=host_facts(environ, base_url), waiting=waiting, requests=requests, queue=queue,
                    threads=ThreadReader(asks) if asks is not None else None,
                    # The register stands beside the request ledger in the Guild folder, as on the Mac.
                    notes=mirror.folder(os.path.dirname(str(ledger_root)) if ledger_root else None, environ))


def open_agent_requests(root):
    """Requests between agents that are not closed, newest first, in the few words a reading needs:
    {"requests", "damaged", "capped"}. A folder that cannot be listed raises, so it is never read as "no requests", and
    a record that cannot be read is counted."""
    from core.agent_requests import ledger
    folder = os.path.join(root, "requests")
    if os.path.lexists(folder):
        os.listdir(folder)                          # raises when it cannot be read; the ledger itself would say empty
    ids = ledger._all_ids(root)
    out, damaged = [], 0
    for rid in ids:
        doc = ledger.load(root, rid)
        if not doc:
            damaged += 1
            continue
        if doc["closed"] is not None:
            continue
        req = doc["request"]
        out.append({"id": rid, "from": str(req.get("from"))[:20], "to": str(req.get("to"))[:20],
                    "words": str(req.get("title") or req.get("action") or "")[:140],
                    "since": str(req.get("created_at"))[:25], "stage": str(doc.get("stage"))[:20],
                    "needs_owner": doc.get("needs_you") is not None})
    return {"requests": out, "damaged": damaged, "capped": len(ids) >= ledger.LIST_MAX}


def _tutor_tool(app, environ, services, cfg):
    """The tutors, for MC's tools. None, and nothing changes, unless both private folders are named."""
    from core.domain_operations.partner_startup import KEYS, STATE, start_partner
    if not environ.get(KEYS) and not environ.get(STATE):
        return None
    from core.domain_operations.owner_choice import mc_recent
    from core.domain_operations.partner_access import mc_turn
    from core.domain_operations.tutor_sources import McTurns
    from .conversations import conversations_of
    notes = McTurns(conversations_of(services), services.floor, cfg["principal"])
    connected = start_partner("mc", app, environ, environment=cfg["environment"], reader=notes, recent=mc_recent(notes),
                              turn=lambda owners: mc_turn(cfg["principal"], owners))
    if connected is None:
        return None
    _TUTOR_STOPS[:] = [connected.stops]
    return connected.access


def attach(app, blueprint_name, services):
    """Start the tool listener for this mount (once per process). Nothing happens while tools are off."""
    environ = app.extensions[blueprint_name].get("feature_environ") or {}
    cfg = settings(environ)
    if cfg is None or app.extensions.get("mc_tools_listener"):
        return None
    import re
    if not re.fullmatch(r"[0-9a-f]{64}", cfg["token_sha256"]):
        _log.warning("mc tools: MINIMOI_MC_TOOLS_TOKEN_SHA256 missing or invalid; the tool listener stays off")
        return None
    from services.mc_tools.listener import create_app, serve
    lessons_env = environ.get("MINIMOI_MC_LESSONS_ENV") if environ.get("MINIMOI_MC_LESSONS") == "1" else None
    # Invites need the portal's own delivery (app.py); without it MC is told invites are off, never half-done.
    invites = cfg["invites"] and app.extensions.get("mc_invite_delivery") is not None
    service = build_service(cfg, recall_source=recall_source_for(environ, services, cfg["principal"]), lessons_root=environ.get("MINIMOI_MC_LESSONS_DIR"), lessons_env=lessons_env,
                            board=board_adapter(app, environ, services, cfg),
                            invites=invites, show=proposal_shower(services, cfg["principal"]),
                            read_shown=proposal_reader(services, cfg["principal"]),
                            read_owner_note=owner_note_reader(services, cfg["principal"]),
                            export_conversation=conversation_exporter(services, cfg["principal"]),
                            domain_health=domain_health_reader(environ, app.extensions[blueprint_name].get("base_url", "")),
                            registers=_mc_registers(environ, cfg["principal"],
                                                    app.extensions[blueprint_name].get("base_url", "")),
                            agent_ask=agent_asker(app.extensions[blueprint_name].get("agent_asks"),
                                                  continuity_reader(services, cfg["principal"]),
                                                  handoff_reader(services, cfg["principal"])),
                            build_log=build_log_store(environ))
    def shared_briefing_allowed(cid):
        # Only the stored owner conversation can authorise moving the shared reading position.
        from .conversations import conversations_of
        conv = conversations_of(services).get(cid, cfg["principal"], migrate_legacy=False)
        return isinstance(conv, dict) and conv.get("id") == cid and not conv.get("uat")

    service.shared_briefing_allowed = shared_briefing_allowed
    service.tasks = tasks_adapter(environ)
    service.delegation_jobs = delegation_job_reader(app, blueprint_name, cfg["principal"])
    service.runner_away = runner_away_reader(app, blueprint_name)
    try:
        service.readings = readings_for(environ, cfg, base_url=app.extensions[blueprint_name].get("base_url", ""),
                                        prefix=app.extensions[blueprint_name].get("url_prefix", ""),
                                        ledger_root=(os.path.join(services.store.folder, "agent_requests")
                                                     if getattr(services.store, "folder", None) else None),
                                        asks=app.extensions[blueprint_name].get("agent_asks"))
    except Exception as exc:                               # a bad setup turns off only these three tools
        _log.warning("mc tools: readings off (%s)", type(exc).__name__)
    if app.extensions[blueprint_name].get("agent_asks") is not None:
        from .work_threads import ThreadAsker
        service.thread_ask = ThreadAsker(app.extensions[blueprint_name]["agent_asks"])
        from .escalations import Escalator
        service.escalations = Escalator(app.extensions[blueprint_name]["agent_asks"])
    from . import morning_brief
    service.morning_root = lambda: morning_brief.refresh_root(cfg["principal"], environ)
    agent_worker_sha = (environ.get('MINIMOI_MC_AGENT_WORKER_TOKEN_SHA256') or '').strip().lower()
    enrollment_path = environ.get('MINIMOI_MC_AGENT_ENROLLMENT')
    if enrollment_path and re.fullmatch('[0-9a-f]{64}',agent_worker_sha):
        try:
            from core.agent_requests.direct_contact import Target, _read
            from core.mc_tools.agent_contact import AgentContact
            from pathlib import Path
            path = Path(enrollment_path)
            if not path.is_absolute() or any(p.is_symlink() for p in (path,*path.parents)):
                raise ValueError('agent_enrollment_path_invalid')
            enrolled = _read(path)
            if set(enrolled) != {'targets'} or type(enrolled['targets']) is not dict:
                raise ValueError('agent_enrollment_invalid')
            targets = {alias:Target(**target) for alias,target in enrolled['targets'].items()}
            authorize = conversation_exporter(services,cfg['principal']).authorize
            def allowed(principal,conversation):
                if principal != cfg['principal']:return False
                try:authorize(conversation);return True
                except Exception:return False
            approved_handoffs=None
            handoff_path=environ.get('MINIMOI_MC_APPROVED_HANDOFF_REGISTRY')
            if handoff_path:
                from core.mc_tools.approved_handoff import ApprovedHandoffs, load_registry
                approved_handoffs=ApprovedHandoffs(load_registry(handoff_path))
            service.agent_contact = AgentContact(targets,conversation_allowed=allowed,approved_handoffs=approved_handoffs,
                status_protocol_version=int(os.environ.get('MINIMOI_MC_STATUS_PROTOCOL_VERSION','1')))
            task_registry = environ.get('MINIMOI_MC_TASK_WATCH_REGISTRY')
            if task_registry:
                from core.mc_tools.task_watch import TaskWatch, registry
                service.task_watch = TaskWatch(registry(task_registry), service.agent_contact)
                service.task_watch.declarations(service)  # fail closed before serving

        except Exception:
            _log.warning('mc tools: agent enrollment unavailable; existing-chat tools remain disabled')
            agent_worker_sha = ''
    else:
        agent_worker_sha = ''
    # In the portal container the port is published to the host's loopback only; a portal run directly on a host must
    # not listen on the LAN, so outside a container the default is loopback (review P3-1).
    host = environ.get("MINIMOI_MC_TOOLS_BIND") or ("0.0.0.0" if os.path.exists("/.dockerenv") else "127.0.0.1")
    # Publish the approved policy before accepting owner turns. Lazy activation on
    # the first tool call would revoke that very turn after a policy deployment.
    # A genuine later policy change still revokes in-flight calls as before.
    try:
        from core.mc_tools.binding import start_portal_epoch, activate_policy
        compiled, problem = service.policy.current() if service.policy is not None else (None, "policy_not_configured")
        if compiled is None:
            _log.error("mc tools: startup policy unavailable (%s); the tool listener stays off", problem)
            return None
        conn = _connect(cfg["dsn"])()
        try:
            with conn:
                activate_policy(conn, environment=cfg["environment"], policy_version=compiled.version)
                start_portal_epoch(conn, environment=cfg["environment"], epoch=PORTAL_EPOCH)
        finally:
            conn.close()
    except Exception:
        _log.error("mc tools: startup policy/epoch not recorded; the tool listener stays off", exc_info=True)
        return None
    handoff_sha = (environ.get("MINIMOI_MC_HANDOFF_TOKEN_SHA256") or "").strip().lower()
    receiver = (handoff_receiver(services, cfg, app.extensions[blueprint_name].get("url_prefix", ""))
                if re.fullmatch(r"[0-9a-f]{64}", handoff_sha) else None)
    try:
        service.tutor_tool = _tutor_tool(app, environ, services, cfg)
    except Exception as exc:                               # MC's other tools never depend on the tutors
        _log.warning("mc tools: tutor access stays off (%s)", type(exc).__name__)
    from .mc_curator import from_environ as curator_save
    service.curator_tool = curator_save(environ, services, cfg["principal"])
    listener = create_app(service, token_sha256=cfg["token_sha256"], handoff=receiver,
                          handoff_token_sha256=handoff_sha if receiver else None,
                          agent_worker_token_sha256=agent_worker_sha or None)
    if environ.get("MINIMOI_MC_ROOMS") == "1":
        from .mc_rooms_bridge import attach as attach_rooms
        attach_rooms(listener, services, environ, cfg,
                     craft_prefix=app.extensions[blueprint_name].get("url_prefix", ""))
    from .cos_delivery import attach as attach_cos_delivery
    attach_cos_delivery(listener, app, app.extensions[blueprint_name], services, environ, cfg)   # off unless MINIMOI_COS_TO_MC is on
    from .owner_waiting import attach as attach_owner_waiting      # #788: CoS reads the same waiting view; off unless MINIMOI_OWNER_WAITING
    attach_owner_waiting(listener, environ, prefix=app.extensions[blueprint_name].get("url_prefix", ""),
                         ledger_root=(os.path.join(services.store.folder, "agent_requests")
                                      if getattr(services.store, "folder", None) else None))
    thread = serve(listener, host=host, port=cfg["port"])
    app.extensions["mc_tools_listener"] = thread
    # Prepare the same bounded search cache as CoS after startup. Lookups still check both grants.
    try:
        from core.shared_files.host_working import read_ahead
        read_ahead(environ)
    except Exception as exc:
        _log.warning("mc tools: working files will load on first search (%s)", type(exc).__name__)
    _log.info("mc tools: listener on %s:%s (agents %s)", host, cfg["port"], ",".join(cfg["agents"]))
    if agent_worker_sha and environ.get("MINIMOI_MC_WORKER_PUBLIC") == "1":
        attach_worker_door(app, cfg["port"])
    return thread


WORKER_PATH = "/internal/mc/v1/agent-worker"


def attach_worker_door(app, port, *, opener=None, clock=None, per_minute=120):
    """The Mac agent worker's way in from outside the host (plan 2c): ONE path on the portal's public port, passed
    unchanged to the internal tool listener, which alone authenticates the worker's own token. Nothing else of the
    listener is reachable; bodies and replies are bounded as the worker bounds them; a crude per-address rate limit
    caps guessing. Off unless MINIMOI_MC_WORKER_PUBLIC=1 (and a worker credential hash is configured)."""
    import time
    import urllib.error
    import urllib.request
    from flask import Response, request
    opener = opener or urllib.request.build_opener(urllib.request.ProxyHandler({}))
    clock = clock or time.monotonic
    seen = {}

    def worker_door():
        now, who = clock(), request.headers.get("X-Real-IP") or request.remote_addr or "-"
        window = [t for t in seen.get(who, ()) if now - t < 60]
        if len(window) >= per_minute:
            return Response('{"error":"worker_rate_limited"}', 429, mimetype="application/json")
        seen[who] = window + [now]
        if len(seen) > 1000:
            seen.clear()
        auth = request.headers.get("Authorization", "")
        if request.mimetype != "application/json" or not auth.startswith("Bearer ") or (request.content_length or 0) > 16384:
            return Response('{"error":"worker_request_invalid"}', 400, mimetype="application/json")
        body = request.get_data(cache=False)
        if len(body) > 16384:
            return Response('{"error":"worker_request_invalid"}', 400, mimetype="application/json")
        req = urllib.request.Request(f"http://127.0.0.1:{int(port)}{WORKER_PATH}", data=body, method="POST",
                                     headers={"Content-Type": "application/json", "Authorization": auth})
        try:
            with opener.open(req, timeout=10) as r:
                status, raw = r.status, r.read(65537)
        except urllib.error.HTTPError as e:
            status, raw = e.code, e.read(65537)
        except Exception:
            return Response('{"error":"worker_door_unavailable"}', 503, mimetype="application/json")
        if len(raw) > 65536:
            return Response('{"error":"worker_response_bound"}', 502, mimetype="application/json")
        return Response(raw, status, mimetype="application/json")

    app.add_url_rule(WORKER_PATH, "mc_agent_worker_door", worker_door, methods=["POST"])
    _log.info("mc tools: agent worker door open on the public port (%s only)", WORKER_PATH)


# ── the owner's Confirm / Cancel ──────────────────────────────────────────────

def invite_runner(send_email, notify, *, db=None):
    """``invite(proposal, ref)`` for ToolProposals: grant through guest_requests.grant (the hardened state
    machine), and hand back a ``deliver()`` that emails the one-time password to the invitee."""
    def invite(p, ref):
        from minimoi_portal import guest_requests as gr
        pay = p["payload"]
        out = gr.grant(ref, duration_days=pay["days"], db=db)
        if out.status == "unknown":
            return "unknown", {}, None
        if out.status != "done":
            return "conflict", {"error": (out.verified_state or {}).get("error") or out.status}, None
        state = out.verified_state
        secret, generation = out.delivery_secret, state["credential_generation"]
        guest = {"email": pay["email"], "display_name": pay["name"], "username": state["username"]}

        def deliver():
            sent = bool(send_email(guest, temp_password=secret)) if send_email else False
            if sent:
                gr.confirm_delivery(ref, generation)
            if notify:
                notify(guest, email_sent=sent, temp_password=secret)     # as the Operate grant path does
            return sent
        return "done", {"username": state["username"]}, deliver
    return invite


def proposal_status(environ, conversation_id):
    """Pending proposals in this conversation, each marked against the database clock. [] when tools are off.
    Read-only: asking about one does not close it. The yes/no path still does that."""
    cfg = settings(environ)
    if cfg is None or not conversation_id:
        return []
    from core.minimoi_actions.receipts import _cursor
    conn = _connect(cfg["dsn"])()
    try:
        with conn, _cursor(conn) as cur:
            cur.execute("""SELECT code, expires_at <= clock_timestamp() AS expired, expires_at
                FROM guild.mc_tool_proposals
                WHERE principal_id=%s AND environment=%s AND conversation_id=%s AND state='pending'
                ORDER BY created_at LIMIT 5""",
                        (cfg["principal"], cfg["environment"], conversation_id))
            return [dict(row) for row in cur.fetchall()]
    finally:
        conn.close()


def proposals(environ, *, start_research, delivery, lessons=None, read_shown=None, start_build=None, lookup_job=None,
              job_blocked=None, runner_away=None):
    """The ToolProposals handler for this mount, or None when tools are off."""
    cfg = settings(environ)
    if cfg is None:
        return None
    from core.mc_tools.proposals import ToolProposals
    invite = invite_runner(*delivery) if cfg["invites"] and delivery else None
    return ToolProposals(_connect(cfg["dsn"]), principal=cfg["principal"], environment=cfg["environment"],
                         start_research=start_research if cfg["delegation"] else None, invite=invite,
                         lookup_job=lookup_job, job_blocked=job_blocked, runner_away=runner_away,
                         start_build=start_build if cfg["delegation"] and cfg["build_jobs"] else None,
                         file_issue=issue_filer(cfg), comment_issue=issue_commenter(cfg),
                         update_issue=issue_updater(cfg),
                         set_build_log_status=build_log_status_setter(environ, cfg),
                         guest_rejects=cfg["guest_rejects"], lessons=lessons, read_shown=read_shown,
                         policy=policy_source(cfg))


def writes_this_turn(environ, principal, conversation_id, ledger_id):
    """Verified working-file saves from this turn, so a download asked in the same message can use them (#417)."""
    cfg = settings(environ)
    if cfg is None or not ledger_id:
        return []
    from core.minimoi_actions.receipts import _cursor
    conn = _connect(cfg["dsn"])()
    try:
        with conn, _cursor(conn) as cur:
            cur.execute("""SELECT DISTINCT a.operation_id::text AS operation_id FROM guild.mc_host_artifacts a
                JOIN guild.mc_host_artifact_challenges c ON c.operation_id=a.operation_id
                WHERE c.ledger_id=%s AND c.tool='minimoi_working_write' AND a.state='verified'
                  AND a.principal_id=%s AND a.environment=%s AND a.conversation_id=%s
                LIMIT 6""", (ledger_id, principal, cfg["environment"], conversation_id))
            return [row["operation_id"] for row in cur.fetchall()]
    except Exception:
        return []
    finally:
        conn.close()


def saved_artifacts(environ, principal, conversation_id):
    """For an owner's download request: files(refs) -> [{name, content}] from MC's verified artifact records (bytes
    kept in the database with their sha256), only this principal's, this environment's and this conversation's.
    None when MC tools are off (then a model packet naming artifacts is refused)."""
    cfg = settings(environ)
    if cfg is None:
        return None

    def files(refs):
        import hashlib as _hashlib, json as _json
        from core.minimoi_actions.receipts import _cursor
        out = []
        conn = _connect(cfg["dsn"])()
        try:
            with conn, _cursor(conn) as cur:
                for ref in refs:
                    cur.execute("""SELECT payload, payload_sha256, state FROM guild.mc_host_artifacts WHERE operation_id=%s
                        AND principal_id=%s AND environment=%s AND conversation_id=%s""",
                        (ref, principal, cfg["environment"], conversation_id))
                    row = cur.fetchone()
                    payload = bytes(row["payload"]) if row else b""
                    if (row is None or row["state"] != "verified"
                            or _hashlib.sha256(payload).hexdigest() != row["payload_sha256"]):
                        return []
                    for f in _json.loads(payload).get("files", []):
                        out.append({"name": f["name"] if len(refs) == 1 else ref[:8] + "-" + f["name"],
                                    "content": f["text"]})
        finally:
            conn.close()
        return out
    return files


def activate_current_policy(environ=None, *, connect=None) -> dict:
    """Operator step run right after an approved policy is put in place (approve_partnership_policy.sh and the like):
    make the approved policy the one in force now, as portal startup does, instead of on MC's next tool call. Lazy
    activation on that call revokes the very turn that made it (Blue Lantern, 5 Nov 2026: turn 280 revoked at
    14:53:16Z, ten seconds after it began). A turn genuinely in flight at approval is still revoked, as designed.
    Returns {"version", "changed"}; raises RuntimeError when the tools or the approved policy are unavailable."""
    from core.mc_tools.binding import activate_policy
    cfg = settings(dict(os.environ) if environ is None else environ)
    if cfg is None:
        raise RuntimeError("mc tools are not configured here")
    source = policy_source(cfg)
    compiled, problem = source.current() if source is not None else (None, "policy_not_configured")
    if compiled is None:
        raise RuntimeError(f"approved policy unavailable: {problem}")
    conn = (connect or _connect(cfg["dsn"]))()
    try:
        with conn:
            changed = activate_policy(conn, environment=cfg["environment"], policy_version=compiled.version)
    finally:
        conn.close()
    return {"version": compiled.version, "changed": changed}


if __name__ == "__main__":
    import json
    import sys
    if sys.argv[1:] != ["activate-policy"]:
        print("usage: python -m minimoi_portal.guild_ui.mc_tools_wiring activate-policy", file=sys.stderr)
        sys.exit(2)
    try:
        print(json.dumps(activate_current_policy()))
    except RuntimeError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        sys.exit(1)
