"""HTTP client for the task service (B4 connection design v0.1, step 1).

Each caller holds one seat token (read from a private file, never logged) and talks to ``http_api``. Commands carry
ids the caller derives from where they come from (a binding turn and tool call, a portal request), so a repeat is
the same command and the journal answers it from its first result.

Never a blind resend: when a send's outcome is unknown (timeout, connection lost after sending, a 5xx), the client
asks the service's receipt lookup for that exact command. ``recorded`` returns the stored result; ``absent`` means it
never landed, and the caller may send it again under the same id; ``different`` and ``unknown`` are reported, never
retried.
"""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Callable

import requests

from core.action_log_flag import action_log_on
from core.canonical_json import digest


# Said with tracked work that has such corrections, in the same words to both partners (find_work.py).
CORRECTION_NOTE = ("corrections_not_taken_up are the owner's recorded words that the task does not follow yet: say them, and "
                   "that nothing has changed in the task. The corrected work can be proposed as a new task for the owner to "
                   "confirm; the owner then cancels the old one.")


def task_detail(found, task_id) -> dict:
    """What both partners add to one task's own record, from ``find_work(task_id)``. A step gets its work card, the task it
    is part of and that task's open corrections."""
    row = next(iter(found["work"]), {})
    keep = ("corrections_not_taken_up",)
    if row.get("id") == task_id:
        keep, own = ("proposal_id", "steps", "earlier_steps", *keep), {}
    else:
        own = {"work_card": found["step"]["work_card"], "part_of": row["id"]} if found.get("step") else {}
    return {**own, **{k: row[k] for k in keep if k in row}}


class TaskServiceUnavailable(RuntimeError):
    """The outcome could not be confirmed. ``answer`` is the receipt lookup's word, or None if it was unreachable."""

    def __init__(self, message: str, answer: str | None = None):
        super().__init__(message)
        self.answer = answer


class TaskServiceRefused(RuntimeError):
    """A definite refusal made before anything was written (Lane G spec v0.2 change 6). ``code`` is the service's
    error word. Only the whitelist below counts: a store failure (5xx without one of these) stays uncertain."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def action_log_client(environ, token_setting: str):
    """One partner's seat client for the Action Log, its token read from the file ``token_setting`` names. None while
    the Action Log is off or the seat is not configured: a caller then says it is unavailable, and sends nothing."""
    url = str(environ.get("PARTNERSHIP_TASKS_URL", "") or "").strip()
    token_file = str(environ.get(token_setting, "") or "").strip()
    if not action_log_on(environ) or not url.startswith(("http://", "https://")) or not token_file:
        return None
    return TaskClient(url, lambda: read_token(token_file))


DEFINITE_REFUSALS = {
    503: {"owner_questions_disabled", "owner_controls_disabled", "work_artifacts_disabled", "professional_initiatives_disabled", "planning_initiatives_disabled", "team_repositories_disabled"},
    403: {"work_scope_unavailable", "initiative_scope_unavailable", "planning_scope_unavailable", "repository_scope_unavailable"},
    400: {"question_invalid", "owner_control_invalid", "work_arguments_invalid", "initiative_arguments_invalid"},
    401: {"not_authenticated"},
    413: {"too_large"},
}


def _refusal(response):
    """The coded definite refusal in this response, or None. 422 from the initiative store is always definite."""
    try:
        code = response.json().get("error")
    except (ValueError, AttributeError):
        return None
    if not isinstance(code, str):
        return None
    if response.status_code == 422 or code in DEFINITE_REFUSALS.get(response.status_code, ()):
        return code
    return None


def _error_code(response):
    try:
        return response.json().get("error")
    except (ValueError, AttributeError):
        return None


def read_token(path: str | os.PathLike) -> str:
    """A seat token from a private file (owner-only permissions). Refuses anything else."""
    p = Path(path)
    st = p.stat()
    if not stat.S_ISREG(st.st_mode) or st.st_mode & 0o077:
        raise PermissionError("task service token file must be a private regular file")
    token = p.read_text("utf-8").strip()
    if not token:
        raise PermissionError("task service token file is empty")
    return token


def command(kind: str, target_type: str, target_id: str, payload: dict, *, command_id: str, environment: str,
            scope: str, expected_revision: int | None = None, causal_parent: dict | None = None,
            session_id: str | None = None, runtime: dict | None = None, basis_ref: dict | None = None) -> dict:
    """One command in the v1 contract shape. The seat, origin and authority are never part of it: the service takes
    them from the caller's binding."""
    return {"schema": "minimoi.partnership.command/1", "command_id": command_id, "kind": kind,
            "target": {"type": target_type, "id": target_id}, "expected_revision": expected_revision,
            "payload": payload, "payload_digest": digest(payload), "environment": environment, "data_scope": scope,
            "basis_ref": basis_ref, "causal_parent": causal_parent, "session_id": session_id,
            "runtime": runtime or {"kind": "deterministic", "model": None, "provider": None,
                                   "build": "partnership_tasks.client/1", "config_version": None},
            "event_at": None}


class TaskClient:
    def __init__(self, base_url: str, token: str | Callable[[], str], *, session=None, timeout=(3, 15), signer=None):
        """``signer(method, path, body_bytes) -> {header: value}`` adds per-request headers over the exact bytes
        sent: the portal's owner assertion for a principal client (B4 design v0.2 §2)."""
        self.base = base_url.rstrip("/")
        self._signer = signer
        self._token = token
        self.session = session or requests.Session()
        if hasattr(self.session, "trust_env"):
            self.session.trust_env = False
        self.timeout = timeout

    def _headers(self):
        token = self._token() if callable(self._token) else self._token
        return {"Authorization": "Bearer " + token, "Content-Type": "application/json", "Accept": "application/json"}

    def owner_question(self, action, body):
        """One signed attempt. Persist the same body/UUID for uncertain replay."""
        if action not in ('answer', 'select-answer', 'resume'):
            raise ValueError('invalid question action')
        try:
            response = self._call('POST', '/v1/owner-questions/' + action, body)
        except requests.RequestException as exc:
            raise TaskServiceUnavailable('question outcome unconfirmed') from exc
        if response.status_code != 200:
            refusal = _refusal(response)
            if refusal:
                raise TaskServiceRefused(refusal)
            raise TaskServiceUnavailable('question outcome unconfirmed')
        try:
            answer = response.json()
            receipt = answer.get('receipt', {})
            if (answer.get('answer') != 'recorded' or answer.get('question_id') != body['question_id']
                    or receipt.get('outcome') != 'accepted'
                    or receipt.get('command_id') != 'cmd-question-' + body['request_id']
                    or not isinstance(receipt.get('receipt_id'), str)):
                raise ValueError('mismatched question receipt')
            if action == 'answer' and (answer.get('answer_id') != 'QA-' + body['request_id']
                    or answer.get('disposition') not in ('accepted_current','stale_intent','conflicting','duplicate_content','closed_question')):
                raise ValueError('mismatched answer receipt')
            if action == 'select-answer' and answer.get('selected_answer_id') != body['answer_id']:
                raise ValueError('mismatched selection receipt')
            if action == 'resume' and (answer.get('state') != 'resume_requested' or
                    answer.get('operation_id') != 'OB-qresume-' + digest([body['question_id'],'resume',body['request_id']])[7:47]):
                raise ValueError('mismatched resume receipt')
            return answer
        except (ValueError, TypeError, AttributeError, KeyError) as exc:
            raise TaskServiceUnavailable('question outcome unconfirmed') from exc

    def owner_control(self, body, *, preview=False):
        """One signed attempt. After uncertainty, explicitly replay identical body/UUID.

        Never generate a replacement request ID or imply process termination.
        """
        path = '/v1/owner-controls' + ('/preview' if preview else '')
        try:
            response = self._call('POST', path, body)
        except requests.RequestException as exc:
            raise TaskServiceUnavailable('owner control outcome unconfirmed') from exc
        if response.status_code != 200:
            refusal = _refusal(response)
            if refusal:
                raise TaskServiceRefused(refusal)
            raise TaskServiceUnavailable('owner control outcome unconfirmed')
        try:
            answer = response.json()
            if not isinstance(answer, dict) or (not preview and
                    (answer.get('answer') != 'recorded' or not isinstance(answer.get('receipt'), dict))):
                raise ValueError('invalid control response')
            if not preview:
                receipt = answer['receipt']
                if (receipt.get('request_id') != body.get('request_id')
                        or receipt.get('scope') != body.get('target')
                        or receipt.get('version') != body.get('expected_version', -1) + 1
                        or receipt.get('desired') != {'stop': 'stopped', 'resume': 'enabled'}.get(body.get('action'))):
                    raise ValueError('mismatched control receipt')
            return answer
        except (ValueError, TypeError) as exc:
            raise TaskServiceUnavailable('owner control outcome unconfirmed') from exc

    def _call(self, method: str, path: str, body=None, *, also=None):
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = self._headers()
        if self._signer is not None:
            headers.update(self._signer(method, path, (data or b"")))
        if also is not None:                         # one more signature over this exact request, for this call only
            headers.update(also(method, path, (data or b"")))
        return self.session.request(method, self.base + path, headers=headers, data=data, timeout=self.timeout,
                                    allow_redirects=False)

    def work_artifacts(self, operation, arguments, *, scope):
        """One attempt only. On uncertainty retain identity and read canonical state; no blind resend."""
        try:
            r = self._call("POST", "/v1/work-artifacts",
                           {"operation": operation, "scope": scope, "arguments": arguments})
            if r.status_code != 200:
                code = _refusal(r)
                if code is not None:
                    raise TaskServiceRefused(code)
                raise TaskServiceUnavailable(f"work artifacts failed: HTTP {r.status_code}")
            return r.json()
        except (requests.RequestException, ValueError) as exc:
            raise TaskServiceUnavailable("work artifact outcome unconfirmed") from exc

    def action_log(self, operation, arguments, *, operation_id=None, context=None):
        """One attempt at the Action Log (specs/action-log.md). A write carries ``operation_id``; repeating it with
        the same id is safe and returns the first result. Raises TaskServiceRefused(code) for a definite refusal
        (nothing was written) and TaskServiceUnavailable when the outcome is not known."""
        payload = {"operation": operation, "arguments": arguments}
        if operation_id is not None:
            payload["operation_id"] = operation_id
        try:
            r = self._call("POST", "/v1/action-log", payload, also=context)
            if r.status_code == 200:
                return r.json()
            code = r.json().get("error") if r.status_code in (400, 401, 403, 404, 409) else None
        except (requests.RequestException, ValueError, AttributeError) as exc:
            raise TaskServiceUnavailable("action log outcome unconfirmed") from exc
        if r.status_code == 503 and _error_code(r) == "action_log_disabled":
            raise TaskServiceRefused("action_log_disabled")
        if isinstance(code, str):
            raise TaskServiceRefused(code)
        raise TaskServiceUnavailable(f"action log failed: HTTP {r.status_code}")

    def planning_initiatives(self, operation, arguments, *, scope):
        """Formal INIT repository, not PI. No blind retries after unknown remote outcomes."""
        try:
            r = self._call("POST", "/v1/planning-initiatives",
                           {"operation": operation, "scope": scope, "arguments": arguments})
            if r.status_code != 200:
                code = _refusal(r)
                if code is not None:
                    raise TaskServiceRefused(code)
                raise TaskServiceUnavailable("Planning Studio outcome unconfirmed")
            return r.json()
        except (requests.RequestException, ValueError) as exc:
            raise TaskServiceUnavailable("Planning Studio outcome unconfirmed") from exc

    def team_repositories(self, operation, arguments, *, scope):
        """Fixed core-team repository destinations. No blind retries after unknown remote outcomes."""
        try:
            r = self._call("POST", "/v1/team-repositories",
                           {"operation": operation, "scope": scope, "arguments": arguments})
            if r.status_code != 200:
                code = _refusal(r)
                if code is not None:
                    raise TaskServiceRefused(code)
                raise TaskServiceUnavailable("Team repository outcome unconfirmed")
            return r.json()
        except (requests.RequestException, ValueError) as exc:
            raise TaskServiceUnavailable("Team repository outcome unconfirmed") from exc

    def initiatives(self, operation, arguments, *, scope):
        """The professional-initiative store (#680). One attempt; a write is idempotent on its source and intent,
        so a caller that sees TaskServiceUnavailable reads back before saying anything was filed."""
        try:
            r = self._call("POST", "/v1/professional-initiatives",
                           {"operation": operation, "scope": scope, "arguments": arguments})
            if r.status_code != 200:
                code = _refusal(r)
                if code is not None:
                    raise TaskServiceRefused(code)
                raise TaskServiceUnavailable(f"initiative store failed: HTTP {r.status_code}")
            return r.json()
        except (requests.RequestException, ValueError) as exc:
            raise TaskServiceUnavailable("initiative outcome unconfirmed") from exc

    def stage_initiative_file(self, data: bytes, *, scope):
        """Upload one packet file as raw bytes; returns {"file_ref", "bytes"}."""
        import hashlib
        from urllib.parse import quote
        sha = hashlib.sha256(data).hexdigest()
        path = f"/v1/professional-initiatives/files/{sha}?scope={quote(scope, safe='')}"
        headers = self._headers()
        headers["Content-Type"] = "application/octet-stream"
        if self._signer is not None:
            headers.update(self._signer("PUT", path, data))
        try:
            r = self.session.request("PUT", self.base + path, headers=headers, data=data, timeout=self.timeout,
                                     allow_redirects=False)
            if r.status_code != 200:
                code = _refusal(r)
                if code is not None:
                    raise TaskServiceRefused(code)
                raise TaskServiceUnavailable(f"initiative upload failed: HTTP {r.status_code}")
            return r.json()
        except (requests.RequestException, ValueError) as exc:
            raise TaskServiceUnavailable("initiative upload unconfirmed") from exc

    def resolve_wake(self, operation_id, *, principal, lead, environment):
        """A current packet for this lead, or stale. Authentication/outage is never cancellation."""
        from core.lead_wake.inbox import StaleWake
        from urllib.parse import quote
        if (not isinstance(operation_id, str) or len(operation_id) != 48
                or not operation_id.startswith("OB-wake-")
                or not all(c in "0123456789abcdef" for c in operation_id[8:])):
            raise StaleWake("invalid operation")
        try:
            r = self._call("GET", "/v1/wakes/" + quote(operation_id, safe=""))
            if r.status_code == 409:
                response = r.json()
                if (response.get("principal") != principal or response.get("lead") != lead
                        or response.get("environment") != environment):
                    raise TaskServiceUnavailable("wake authority binding differs")
                raise StaleWake("wake no longer current")
            if r.status_code != 200:
                raise TaskServiceUnavailable(f"wake resolution failed: HTTP {r.status_code}")
            response = r.json()
            packet = response["packet"]
            if (response["principal"] != principal or packet["lead"] != lead
                    or packet["environment"] != environment):
                raise TaskServiceUnavailable("wake authority binding differs")
            return packet
        except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
            raise TaskServiceUnavailable("wake resolution unavailable") from exc

    def pending(self) -> list:
        r = self._call("GET", "/v1/pending")
        if r.status_code != 200:
            raise TaskServiceUnavailable(f"pending failed: HTTP {r.status_code}")
        return r.json()

    def unfinished(self) -> list:
        r = self._call("GET", "/v1/pending/unfinished")
        if r.status_code != 200:
            raise TaskServiceUnavailable(f"unfinished failed: HTTP {r.status_code}")
        return r.json()

    def submit(self, cmd: dict) -> dict:
        """The service's result for this command. Raises TaskServiceUnavailable when the outcome stays unknown."""
        try:
            r = self._call("POST", "/v1/commands", cmd)
            if r.status_code == 200:
                return r.json()
            if r.status_code in (400, 401, 413):
                return {"command_id": cmd.get("command_id"), "outcome": "refused", "code": f"http_{r.status_code}"}
        except (requests.RequestException, ValueError):
            pass
        return self._resolve(cmd)

    def _resolve(self, cmd: dict) -> dict:
        try:
            r = self._call("POST", "/v1/receipts", cmd)
            answer = r.json() if r.status_code == 200 else None
        except (requests.RequestException, ValueError):
            answer = None
        word = answer.get("answer") if isinstance(answer, dict) else None
        if word == "recorded" and isinstance(answer.get("result"), dict):
            return answer["result"]
        if word == "absent":
            raise TaskServiceUnavailable("the command did not land; it may be sent again under the same id", word)
        raise TaskServiceUnavailable("the command's outcome could not be confirmed; do not resend", word)

    def get(self, target_type: str, target_id: str) -> dict | None:
        r = self._call("GET", f"/v1/records/{target_type}/{target_id}")
        if r.status_code == 404:
            return None
        if r.status_code != 200:
            raise TaskServiceUnavailable(f"read failed: HTTP {r.status_code}")
        return r.json()

    def reconstruct(self, start_type: str, start_id: str) -> dict | None:
        r = self._call("GET", f"/v1/reconstruct/{start_type}/{start_id}")
        if r.status_code == 404:
            return None
        if r.status_code not in (200, 503):
            raise TaskServiceUnavailable(f"reconstruct failed: HTTP {r.status_code}")
        return r.json()

    def outbox_pending(self) -> list:
        """B4 v0.6: admissions and notices still to send or settle (drainer seat or principal)."""
        r = self._call("GET", "/v1/outbox/pending")
        if r.status_code != 200:
            raise TaskServiceUnavailable(f"outbox read failed: HTTP {r.status_code}")
        return r.json()

    def unconfirmed_effects(self) -> dict:
        """{unconfirmed, oldest_at, complete}: what the service sent and has no confirmed result for."""
        r = self._call("GET", "/v1/effects/unconfirmed")
        if r.status_code != 200:
            raise TaskServiceUnavailable(f"effects not readable: HTTP {r.status_code}")
        return r.json()

    def held(self, *, helper_candidates=False) -> list:
        """Older servers ignore the filter and return all holds, still checked by the worker."""
        path = "/v1/work?helper_candidates=1" if helper_candidates else "/v1/work"
        r = self._call("GET", path)
        if r.status_code != 200:
            raise TaskServiceUnavailable(f"work read failed: HTTP {r.status_code}")
        return r.json().get("holds", [])

    def open_work(self) -> list:
        r = self._call("GET", "/v1/open")
        if r.status_code != 200:
            raise TaskServiceUnavailable(f"open work failed: HTTP {r.status_code}")
        return r.json()

    def find_work(self, query: str = "") -> dict:
        """Tracked work as a partner looks for it: recent, by id (task, request or proposal) or by words."""
        from urllib.parse import quote
        r = self._call("GET", "/v1/find?query=" + quote(query[:200], safe=""))
        if r.status_code != 200:
            raise TaskServiceUnavailable(f"find failed: HTTP {r.status_code}")
        return r.json()


    def agent_work(self, *, task_id=None, limit=20, cursor=None):
        """Read only v2 projection. Unknown sources are data, not ready seats.

        A changed scoped snapshot requires a fresh first page. No retry or
        control/dispatch is initiated by this client.
        """
        from urllib.parse import urlencode, quote
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("invalid limit")
        path = "/v2/agent-work" if task_id is None else "/v2/agent-work/tasks/" + quote(task_id, safe="")
        query = {"limit": limit}
        if cursor is not None:
            query["cursor"] = cursor
        response = self._call("GET", path + "?" + urlencode(query))
        if response.status_code == 404:
            return None
        if response.status_code == 409:
            raise TaskServiceRefused("snapshot_changed")
        if response.status_code != 200:
            raise TaskServiceUnavailable(f"agent work read failed: HTTP {response.status_code}")
        return response.json()
