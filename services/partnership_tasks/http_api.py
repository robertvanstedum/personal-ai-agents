"""The task service over HTTP, for Dev (B4 step 2). A thin transport: every decision stays in ``TaskService``.

    POST /v1/professional-initiatives     {operation, scope, arguments}: file/attach/list/read/read_file (#680)
    PUT  /v1/professional-initiatives/files/<sha256>?scope=   one raw packet file, staged for file/attach
    POST /v1/commands                     body: one command (contracts/partnership/v1 command)      -> its result
    POST /v1/receipts                     body: one command as the caller would send it            -> recorded/...
    GET  /v1/records/<type>/<id>          a record in the caller's read scope, else 404
    GET  /v1/reconstruct/<task|request>/<id>[?at=...]   Q07 reconstruction, else 404
    POST /v1/tasks/<id>/dispatch-check    body: {"fence_generation", "interpretation_id"}
    GET  /v1/tasks/<id>/release-gate[?artifact_set_digest=...]
    GET  /v1/work[?seat=...]              a seat's own work (the principal may name any seat)
    GET  /v1/open                         open work in the caller's scopes
    GET  /v1/find?query=...               tracked work for a partner: recent, by id or by words (find_work.py)
    GET  /v1/pending                      proposals waiting for the principal's confirmation (principal only)
    GET  /v1/pending/unfinished           confirmed proposals whose task was never made, to finish (principal only)
    GET  /v1/history?words=...            next-session recall over requests
    GET  /healthz                         liveness only; says nothing about the store

Authentication is ``Authorization: Bearer <token>``. A token whose binding is the owner's session (origin
owner_session) also needs ``X-Portal-Owner-Assertion``: the portal's signature over this exact request, made only on
Robert's own signed-in click, so the token alone never acts as Robert (A02; B4 design v0.2 §2). The token resolves to a seat binding; who acts, from which origin
and in which scopes always comes from that binding, never from the body (A02). "Not found" and "not yours" answer
the same 404 by design. A held or damaged store answers 503, never a guess. Tokens are never logged.

One process, served one request at a time (``serve``): the journal is safe across processes, and Dev load is small.
"""
from __future__ import annotations

import json
import logging

from flask import Flask, Response, jsonify, request
from werkzeug.exceptions import RequestEntityTooLarge

from services.partnership_tasks.reconstruct import Reconstructor, history, open_work, pending_proposals, unfinished_confirmations
from services.partnership_tasks.service import StoreUnavailable, TaskService
from services.partnership_tasks.views import work_for

MAX_BODY = 256 * 1024
FILE_BODY = 6 * 1024 * 1024        # one initiative packet file (5 MB) plus headroom
_log = logging.getLogger("partnership_tasks.http")


def _strict_json(raw: bytes):
    def pairs(items):
        out = {}
        for key, value in items:
            if key in out:
                raise ValueError("duplicate key")
            out[key] = value
        return out
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=pairs)
    except (ValueError, UnicodeError, RecursionError):
        return None


def _json(value, status=200):
    return Response(json.dumps(value, ensure_ascii=False, sort_keys=True), status=status,
                    mimetype="application/json")


OWNER_AUDIENCE = "partnership-owner"
OWNER_HEADER = "X-Portal-Owner-Assertion"
CONTEXT_AUDIENCE, CONTEXT_HEADER = "action-log-context", "X-Portal-Context-Assertion"
CONTEXT_SUBJECT = "portal:conversation-context"


def create_app(svc: TaskService, *, owner_key=None, owner_env: str | None = None, owner_subject: str | None = None,
               spend=None, work_artifacts_root=None, action_log=None,
               initiatives_root=None, planning_repository=None, team_repositories=None, agent_work_view=None, owner_controls=None, owner_questions=None) -> Flask:
    """``owner_key`` (kid, secret), ``owner_env``, ``owner_subject`` ("owner:<portal id>") and ``spend`` (a nonce
    store) configure the owner rule (B4 design v0.2 §2, v0.3 R-N1/R-N3): a request made with an owner_session
    binding is accepted only with a portal-signed assertion for this exact method, route and body, naming the
    configured owner, used once. Unconfigured, every owner_session request is refused."""
    from core import portal_assertion as PA
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = MAX_BODY

    @app.post("/v1/owner-questions/<action>")
    def owner_question(action):
        t = authenticated()
        if t is None:
            return jsonify(error="not_authenticated"), 401
        from services.partnership_tasks.question_service import QuestionService
        from services.partnership_tasks.journal import Refused, JournalDamaged
        import psycopg2
        if type(owner_questions) is not QuestionService or owner_questions.service is not svc:
            return jsonify(error="owner_questions_disabled"), 503
        names = {'answer': 'answer', 'select-answer': 'select', 'resume': 'resume'}
        if action not in names or request.mimetype != 'application/json':
            return jsonify(error='question_invalid'), 400
        try:
            answer = owner_questions.command(names[action], t, request.get_data(cache=True))
            if answer.get('answer') == 'recorded':
                return jsonify(answer)
            if answer.get('outcome') == 'failed':
                return jsonify(error='question_outcome_unconfirmed'), 503
            return jsonify(error=answer.get('code', 'question_changed')), 422
        except Refused as exc:
            return jsonify(error=exc.code), 422
        except (psycopg2.Error, OSError, JournalDamaged):
            return jsonify(error='question_outcome_unconfirmed'), 503

    @app.post("/v1/owner-controls")
    @app.post("/v1/owner-controls/preview")
    def owner_control():
        t = authenticated()
        if t is None:
            return jsonify(error="not_authenticated"), 401
        from services.partnership_tasks.owner_controls import OwnerControls
        from core.minimoi_actions.context import ActionContractError
        import psycopg2
        from services.partnership_tasks.journal import JournalDamaged
        if type(owner_controls) is not OwnerControls or owner_controls.service is not svc:
            return jsonify(error="owner_controls_disabled"), 503
        try:
            value = body()
            if request.path.endswith('/preview'):
                answer = owner_controls.preview(t, value)
            else:
                answer = owner_controls.command(t, value, request.get_data(cache=True))
            return jsonify(answer)
        except ActionContractError as exc:
            return jsonify(error=str(exc)), 422
        except (ValueError, TypeError):
            return jsonify(error="owner_control_invalid"), 400
        except (psycopg2.Error, OSError, JournalDamaged):
            return jsonify(error="owner_control_outcome_unconfirmed"), 503

    @app.errorhandler(RequestEntityTooLarge)
    def too_large(_e):
        return jsonify(error="too_large"), 413

    @app.errorhandler(StoreUnavailable)
    def unavailable(_e):
        return jsonify(error="store_unavailable"), 503

    @app.after_request
    def private(response):
        response.headers["Cache-Control"] = "no-store, private"
        return response

    def token():
        header = request.headers.get("Authorization", "")
        presented = header[7:] if header.startswith("Bearer ") else ""
        return presented if 1 <= len(presented) <= 512 else None

    def authenticated():
        t = token()
        binding = svc.bindings.resolve(t, svc._clock()) if t is not None else None
        if binding is None:
            return None
        if binding.is_owner and not owner_proven():
            return None
        return t

    def owner_proven() -> bool:
        header = request.headers.get(OWNER_HEADER)
        if not header or owner_key is None or not owner_env or not owner_subject or spend is None:
            return False
        try:
            subject = PA.verify(header, owner_key, audience=OWNER_AUDIENCE, env=owner_env, method=request.method,
                                target=PA.canonical_target(request.path, request.query_string),
                                body=lambda: request.get_data(cache=True), spend=spend)
        except PA.Refused:
            return False
        return subject == owner_subject

    def context_vouched() -> bool:
        """The portal signed this exact request as carrying its own conversation context (the Action Log's
        ``thread_ref``). Same key, another audience: an owner assertion is not accepted here, nor this one there."""
        header = request.headers.get(CONTEXT_HEADER)
        if not header or owner_key is None or not owner_env or spend is None:
            return False
        try:
            subject = PA.verify(header, owner_key, audience=CONTEXT_AUDIENCE, env=owner_env, method=request.method,
                                target=PA.canonical_target(request.path, request.query_string),
                                body=lambda: request.get_data(cache=True), spend=spend)
        except PA.Refused:
            return False
        return subject == CONTEXT_SUBJECT

    def body():
        if request.mimetype != "application/json":
            return None
        return _strict_json(request.get_data(cache=True))

    @app.post("/v1/work-artifacts")
    def work_artifacts():
        t = authenticated()
        if t is None:
            return jsonify(error="not_authenticated"), 401
        if work_artifacts_root is None:
            return jsonify(error="work_artifacts_disabled"), 503
        from services.partnership_tasks.work_artifacts import execute
        from core.workshop_journal.errors import JournalError
        try:
            return _json(execute(svc, t, work_artifacts_root, body()))
        except PermissionError:
            return jsonify(error="work_scope_unavailable"), 403
        except ValueError:
            return jsonify(error="work_arguments_invalid"), 400
        except (JournalError, OSError, RuntimeError):
            return jsonify(error="work_store_unavailable"), 503

    @app.post("/v1/action-log")
    def action_log_door():
        """The Action Log (specs/action-log.md): the one way in for the owner's pages, both partners and any agent."""
        t = authenticated()
        if t is None:
            return jsonify(error="not_authenticated"), 401
        if action_log is None:
            return jsonify(error="action_log_disabled"), 503
        from services.partnership_tasks import action_log as AL
        try:
            return _json(AL.execute(svc, t, action_log, body(), vouched=context_vouched()))
        except PermissionError:
            return jsonify(error="action_log_unavailable"), 403
        except ValueError:
            return jsonify(error="action_log_arguments_invalid"), 400
        except AL.Refused as refusal:
            return jsonify(error=refusal.code), refusal.status
        except (AL.Damaged, OSError):
            return jsonify(error="action_log_store_unavailable"), 503

    @app.post("/v1/team-repositories")
    def repository_files():
        t = authenticated()
        if t is None:
            return jsonify(error="not_authenticated"), 401
        if team_repositories is None:
            return jsonify(error="team_repositories_disabled"), 503
        from services.partnership_tasks import team_repositories as TR, planning_studio as PS
        try:
            return _json(TR.execute(svc, t, team_repositories, body()))
        except PS.Refused as exc:
            return jsonify(error=str(exc)), 422
        except PermissionError:
            return jsonify(error="repository_scope_unavailable"), 403
        except (PS.Unavailable, OSError, UnicodeError) as exc:
            return jsonify(error="repository_outcome_unconfirmed", operation_id=getattr(exc, "operation_id", None)), 503

    @app.post("/v1/planning-initiatives")
    def planning_initiatives():
        t = authenticated()
        if t is None:
            return jsonify(error="not_authenticated"), 401
        if planning_repository is None:
            return jsonify(error="planning_initiatives_disabled"), 503
        from services.partnership_tasks import planning_studio as PS
        try:
            return _json(PS.execute(svc, t, planning_repository, body()))
        except PS.Refused as exc:
            return jsonify(error=str(exc)), 422
        except PermissionError:
            return jsonify(error="planning_scope_unavailable"), 403
        except (PS.Unavailable, OSError, UnicodeError) as exc:
            return jsonify(error="planning_outcome_unconfirmed", operation_id=getattr(exc, "operation_id", None)), 503

    @app.post("/v1/professional-initiatives")
    def professional_initiatives():
        t = authenticated()
        if t is None:
            return jsonify(error="not_authenticated"), 401
        if initiatives_root is None:
            return jsonify(error="professional_initiatives_disabled"), 503
        from services.partnership_tasks import initiatives as PI
        try:
            return _json(PI.execute(svc, t, initiatives_root, body()))
        except PI.Refused as exc:
            return jsonify(error=exc.code), 422
        except PermissionError:
            return jsonify(error="initiative_scope_unavailable"), 403
        except ValueError:
            return jsonify(error="initiative_arguments_invalid"), 400
        except (OSError, RuntimeError):
            return jsonify(error="initiative_store_unavailable"), 503

    @app.put("/v1/professional-initiatives/files/<sha256>")
    def professional_initiative_file(sha256):
        # One raw file per request, with its own limit; the JSON routes keep MAX_BODY (spec v0.2 change 7).
        request.max_content_length = FILE_BODY
        t = authenticated()
        if t is None:
            return jsonify(error="not_authenticated"), 401
        if initiatives_root is None:
            return jsonify(error="professional_initiatives_disabled"), 503
        if request.mimetype != "application/octet-stream":
            return jsonify(error="initiative_arguments_invalid"), 400
        from services.partnership_tasks import initiatives as PI
        try:
            return _json(PI.stage_upload(svc, t, initiatives_root, request.args.get("scope", ""), sha256,
                                         request.get_data(cache=False)))
        except PI.Refused as exc:
            return jsonify(error=exc.code), 422
        except PermissionError:
            return jsonify(error="initiative_scope_unavailable"), 403
        except (OSError, RuntimeError):
            return jsonify(error="initiative_store_unavailable"), 503

    @app.get("/healthz")
    def health():
        return jsonify(status="up", environment=svc.environment)

    @app.post("/v1/commands")
    def commands():
        t = authenticated()
        if t is None:
            return jsonify(error="not_authenticated"), 401
        cmd = body()
        if not isinstance(cmd, dict):
            return jsonify(error="payload_invalid"), 400
        result = svc.submit(cmd, t)
        _log.info("command %s -> %s/%s", str(cmd.get("kind"))[:48], result.get("outcome"), result.get("code"))
        return _json(result)

    @app.post("/v1/receipts")
    def receipts():
        t = authenticated()
        if t is None:
            return jsonify(error="not_authenticated"), 401
        cmd = body()
        if not isinstance(cmd, dict):
            return jsonify(error="payload_invalid"), 400
        return _json(svc.receipt(cmd, t))

    @app.get("/v1/records/<target_type>/<target_id>")
    def record(target_type, target_id):
        t = authenticated()
        if t is None:
            return jsonify(error="not_authenticated"), 401
        found = svc.get(target_type, target_id, t)
        return _json(found) if found is not None else (jsonify(error="not_found"), 404)

    def agent_work_read(task_id=None):
        t = authenticated()
        if t is None:
            return jsonify(error="not_authenticated"), 401
        if agent_work_view is None:
            return jsonify(error="agent_work_unavailable"), 503
        from services.partnership_tasks.agent_work_view import Changed
        from services.partnership_tasks.agent_work_journal import Unavailable
        if agent_work_view.svc is not svc:
            return jsonify(error="agent_work_unavailable"), 503
        if set(request.args) - {"limit", "cursor"} or any(len(request.args.getlist(k)) != 1 for k in request.args):
            return jsonify(error="bad_request"), 400
        try:
            raw = request.args.get("limit", "20")
            if not raw.isascii() or not raw.isdigit():
                raise ValueError("invalid limit")
            answer = agent_work_view.read(t, task_id=task_id, limit=int(raw), cursor=request.args.get("cursor"))
            return _json(answer) if answer is not None else (jsonify(error="not_found"), 404)
        except PermissionError:
            return jsonify(error="not_found"), 404
        except Changed:
            return jsonify(error="snapshot_changed", refresh_required=True), 409
        except ValueError:
            return jsonify(error="bad_request"), 400
        except Unavailable:
            return jsonify(error="agent_work_unavailable"), 503

    @app.get("/v2/agent-work")
    def agent_work_board():
        return agent_work_read()

    @app.get("/v2/agent-work/tasks/<task_id>")
    def agent_work_trace(task_id):
        return agent_work_read(task_id)

    @app.get("/v1/reconstruct/<start_type>/<start_id>")
    def reconstruct(start_type, start_id):
        t = authenticated()
        if t is None:
            return jsonify(error="not_authenticated"), 401
        try:
            out = Reconstructor(svc).reconstruct(start_type, start_id, t, at=request.args.get("at"))
        except ValueError:
            return jsonify(error="bad_request"), 400
        if out is None:
            return jsonify(error="not_found"), 404
        return _json(out, 503 if out.get("integrity") == "damaged" else 200)

    @app.post("/v1/tasks/<task_id>/dispatch-check")
    def dispatch_check(task_id):
        t = authenticated()
        if t is None:
            return jsonify(error="not_authenticated"), 401
        b = body()
        if (not isinstance(b, dict) or set(b) != {"fence_generation", "interpretation_id"}
                or type(b["fence_generation"]) is not int or not isinstance(b["interpretation_id"], str)):
            return jsonify(error="payload_invalid"), 400
        return _json(svc.dispatch_check(task_id, b["fence_generation"], b["interpretation_id"], t))

    @app.get("/v1/wakes/<operation_id>")
    def resolve_wake(operation_id):
        # Identity comes only from the authenticated seat. No forwarded principal,
        # scope, lead or packet can widen this read.
        from core.lead_wake.authority import Authority
        from core.lead_wake.inbox import StaleWake
        t = authenticated()
        if t is None:
            return jsonify(error="not_authenticated"), 401
        binding = svc.bindings.resolve(t, svc._clock())
        if binding is None or binding.origin != "agent" or binding.seat not in ("mc", "cos"):
            return jsonify(error="not_found"), 404
        try:
            packet = Authority(svc, t, principal=binding.principal, lead=binding.seat,
                               environment=svc.environment)(operation_id)
        except StaleWake:
            return jsonify(error="wake_not_current", principal=binding.principal,
                           lead=binding.seat, environment=binding.environment), 409
        except PermissionError:
            return jsonify(error="not_authenticated"), 401
        return _json({"principal": binding.principal, "packet": packet})

    @app.get("/v1/tasks/<task_id>/release-gate")
    def release_gate(task_id):
        t = authenticated()
        if t is None:
            return jsonify(error="not_authenticated"), 401
        return _json(svc.release_gate(task_id, t, request.args.get("artifact_set_digest")))

    @app.get("/v1/work")
    def work():
        t = authenticated()
        if t is None:
            return jsonify(error="not_authenticated"), 401
        out = work_for(svc, t, request.args.get("seat"),
                       helper_candidates=request.args.get("helper_candidates") == "1")
        return _json(out) if out is not None else (jsonify(error="not_found"), 404)

    @app.get("/v1/open")
    def open_list():
        t = authenticated()
        if t is None:
            return jsonify(error="not_authenticated"), 401
        return _json(open_work(svc, t))

    @app.get("/v1/find")
    def find():
        t = authenticated()
        if t is None:
            return jsonify(error="not_authenticated"), 401
        from services.partnership_tasks.find_work import QUERY_MAX, find_work
        query = request.args.get("query") or ""
        if len(query) > QUERY_MAX:
            return jsonify(error="bad_request"), 400
        return _json(find_work(svc, t, query))

    @app.get("/v1/pending")
    def pending():
        t = authenticated()
        if t is None:
            return jsonify(error="not_authenticated"), 401
        out = pending_proposals(svc, t)
        return _json(out) if out is not None else (jsonify(error="not_found"), 404)

    @app.get("/v1/pending/unfinished")
    def pending_unfinished():
        t = authenticated()
        if t is None:
            return jsonify(error="not_authenticated"), 401
        out = unfinished_confirmations(svc, t)
        return _json(out) if out is not None else (jsonify(error="not_found"), 404)

    @app.get("/v1/outbox/pending")
    def outbox_pending():
        t = authenticated()
        if t is None:
            return jsonify(error="not_authenticated"), 401
        from services.partnership_tasks.reconstruct import outbox_queue
        out = outbox_queue(svc, t)
        return _json(out) if out is not None else (jsonify(error="not_found"), 404)

    @app.get("/v1/effects/unconfirmed")
    def effects_unconfirmed():
        t = authenticated()
        if t is None:
            return jsonify(error="not_authenticated"), 401
        from services.partnership_tasks.reconstruct import unconfirmed_effects
        out = unconfirmed_effects(svc, t)
        return _json(out) if out is not None else (jsonify(error="not_found"), 404)

    @app.get("/v1/history")
    def recall():
        t = authenticated()
        if t is None:
            return jsonify(error="not_authenticated"), 401
        words = (request.args.get("words") or "").strip()
        if not words or len(words) > 200:
            return jsonify(error="bad_request"), 400
        return _json(history(svc, t, words))

    return app


def _action_log(root, environment, svc):
    """The Action Log store, or None while it is off. On when PARTNERSHIP_ACTION_LOG_ROOT names its folder and
    PARTNERSHIP_INSTALLATION names this installation. PARTNERSHIP_ACTION_LOG_TIMEZONE is the calendar a due date
    falls in (an IANA name; UTC if unset). The folder must be the Action Log's own: start refuses one
    inside the task store, because other containers can reach that (specs/action-log.md, step 1)."""
    import os
    from pathlib import Path
    folder = os.environ.get("PARTNERSHIP_ACTION_LOG_ROOT", "").strip()
    if not folder:
        return None
    from services.partnership_tasks.action_log import ActionLog
    path, store = Path(folder).resolve(), Path(root).resolve()
    if not Path(folder).is_absolute() or path == store or store in path.parents or path in store.parents \
            or path.parent == store.parent:
        raise SystemExit("PARTNERSHIP_ACTION_LOG_ROOT must be a folder of its own, outside the task store's folder")
    return ActionLog(path, environment=environment, installation=os.environ["PARTNERSHIP_INSTALLATION"],
                     clock=svc._clock, due_timezone=os.environ.get("PARTNERSHIP_ACTION_LOG_TIMEZONE", "").strip() or "UTC")


def main(argv=None) -> int:
    """``python -m services.partnership_tasks.http_api`` with PARTNERSHIP_ROOT, PARTNERSHIP_ENVIRONMENT,
    PARTNERSHIP_BINDINGS (seat bindings file) and optional PARTNERSHIP_GRANTS, PARTNERSHIP_HOST, PARTNERSHIP_PORT.
    PARTNERSHIP_TERMINAL_RETURNS names the leads ("mc,cos") whose end-of-task receiver runs; unset, none does. Set it
    together with the worker's PARTNERSHIP_{MC,COS}_TERMINAL_RETURN_URL and _TOKEN_FILE.
    Refuses to create a store: the root must already hold a journal (provisioned by the B4 package)."""
    import os
    from pathlib import Path
    from werkzeug.serving import make_server
    from services.partnership_tasks.auth import Bindings, Grants
    root = os.environ["PARTNERSHIP_ROOT"]
    environment = os.environ["PARTNERSHIP_ENVIRONMENT"]
    if environment == "prod":
        # Production takes its own explicit admission; it never presents itself as dev.
        if os.environ.get("MINIMOI_ROLE") != "production" or os.environ.get("PARTNERSHIP_PRODUCTION") != "1":
            raise SystemExit("the HTTP task service on production requires its explicit admission")
    elif environment not in ("dev", "staging"):
        raise SystemExit("the HTTP task service runs only on dev, staging or admitted production")
    if not (Path(root) / "journal" / "journal.jsonl").is_file():
        raise SystemExit("no task store at PARTNERSHIP_ROOT; provision it first")
    grants_file = os.environ.get("PARTNERSHIP_GRANTS")
    grants = Grants(json.loads(Path(grants_file).read_text())) if grants_file else None
    from services.partnership_tasks.charters import load_if_approved
    charters = load_if_approved(os.environ)                                       # a mismatch refuses the start
    svc = TaskService(root, environment, Bindings.load(os.environ["PARTNERSHIP_BINDINGS"]), grants=grants, charters=charters,
                      helper_returns=os.environ.get("PARTNERSHIP_HELPER_RETURNS") == "1",
                      terminal_returns=[s.strip() for s in os.environ.get("PARTNERSHIP_TERMINAL_RETURNS", "").split(",")
                                        if s.strip()])
    from core import portal_assertion as PA
    nonce_file = os.environ.get("PARTNERSHIP_OWNER_NONCE_FILE")
    from services.partnership_tasks.planning_studio import from_config
    planning = from_config(os.environ.get("PARTNERSHIP_PLANNING_CONFIG"), environment)
    from services.partnership_tasks.team_repositories import from_config as team_config
    repositories = team_config(os.environ.get("PARTNERSHIP_REPOSITORIES_CONFIG"), environment)
    app = create_app(svc, planning_repository=planning, team_repositories=repositories, owner_key=PA.load_key(os.environ.get("PARTNERSHIP_OWNER_KEY_FILE")),
                     owner_env=os.environ.get("PARTNERSHIP_OWNER_ENV"),
                     owner_subject=os.environ.get("PARTNERSHIP_OWNER_SUBJECT"),
                     spend=PA.NonceFile(nonce_file) if nonce_file else None,
                     action_log=_action_log(root, environment, svc),
                     work_artifacts_root=(Path(root) / "private-work-artifacts")
                     if os.environ.get("PARTNERSHIP_WORK_ARTIFACTS") == "1" else None,
                     initiatives_root=(Path(root) / "professional-initiatives")
                     if os.environ.get("PARTNERSHIP_PROFESSIONAL_INITIATIVES") == "1" else None)
    server = make_server(os.environ.get("PARTNERSHIP_HOST", "0.0.0.0"), int(os.environ.get("PARTNERSHIP_PORT", "8772")),
                         app, threaded=False)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    _log.info("partnership task service up (%s)", environment)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
