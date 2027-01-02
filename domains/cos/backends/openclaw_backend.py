"""HTTP adapter for the isolated, swappable COS Agent A runtime.

The permanent CoS coordination layer owns routing, context, policy, and memory.
This adapter only sends one normalized turn to the dedicated OpenClaw Gateway's
supported Chat Completions endpoint and returns assistant-visible text.
"""

from core.model_routes import plain_label, plan_signal, routes_enabled, switch_words, switched_route
import contextvars
import hashlib
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID, uuid4
from urllib.parse import urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import requests

log = logging.getLogger("cos.openclaw_backend")

_DEFAULT_RUNTIME_URL = "http://cos-agent-a:18789/v1"
_DEFAULT_AGENT_ID = "cos-agent-a"
_CONNECT_TIMEOUT_SECONDS = 5
_TURN_TIMEOUT_SECONDS = 120
# A Confer background turn (the page polls for it, so no proxy waits on it) may run longer: research with several
# searches and a written file. Set only for that turn, by the thread that runs it (chief_of_staff._start_ui_turn).
BACKGROUND_TURN_TIMEOUT_SECONDS = 600
# The model this owner turn was routed to (domains/cos/model_route.py). None: the runtime's default serves, as before.
turn_model = contextvars.ContextVar("cos_turn_model", default=None)
_MODEL_REF = re.compile(r"(?:openai|anthropic)/[A-Za-z0-9._-]{1,64}|minimoi-gateway/minimoi-(?:xai|openai|anthropic)-(?:strong|mid|low)|minimoi-gateway/minimoi-xai-strong-(?:deep|light)")
# This owner turn's route, as {"route": snapshot}; a turn that moves to a model behind it adds {"switched": route}.
# None: no route on this turn, so no failover (Telegram, the MC lane, meetings, a host without routes).
turn_route = contextvars.ContextVar("cos_turn_route", default=None)
turn_progress = contextvars.ContextVar("cos_turn_progress", default=None)
def answer_text(streamed: str, answer: str | None) -> str:
    """What is kept: the run's final step when the stream ends with it exactly, so narration between tool steps is not
    saved as the answer (the same rule as MC's, minimoi_portal/guild_ui/mc/streaming.answer_text). Otherwise the stream."""
    if answer and answer.strip() and streamed.rstrip().endswith(answer.strip()) and len(answer.strip()) < len(streamed.strip()):
        return answer.strip()
    return streamed


# OpenClaw's stream check refuses a finished reply whose final text no longer starts with what it streamed. A line that is
# only a [name](file:///path) link or a MEDIA: line is taken out of the final text as an attachment, so a complete answer
# ending with one arrives whole and is then followed by this error (seen on MC, 24 Dec 2026; the same runtime serves CoS).
# The final text can also differ in other ways (issue 1066), so the runtime's own record decides, not the streamed words.
_APPEND_ONLY = "Assistant output cannot be represented as an append-only response stream."
_BROKE_OFF = ("The answer broke off before it was finished, and no complete version of it was recorded. Your message is kept in "
              "this chat. Something may already have been done, so check that before you ask again.")
_LOG_WORD = re.compile(r"[A-Za-z0-9_.:-]{1,64}")


def failure_detail(error) -> str:
    """What the log may say of a runtime error: its type, code and first 300 characters, credentials masked. Never reply
    text: an incomplete_turn error carries the reply's words as its message, so that message is left out. The twin of
    failureDetail in docker/mc-agent/relay_v2.mjs."""
    error = error if isinstance(error, dict) else {"message": error}
    words = {k: str(error[k]) for k in ("type", "code") if error.get(k) and _LOG_WORD.fullmatch(str(error[k]))}
    if error.get("code") != "incomplete_turn":
        text = re.sub(r"(?i)bearer\s+\S+", "Bearer [masked]", str(error.get("message") or ""))
        words["message"] = re.sub(r"[A-Za-z0-9_-]{24,}", "[masked]", text)[:300]
    return json.dumps(words)


_TOOL_REPORT_GRACE_S = 0.5    # the plugin's reports are fire and forget: they get this long to land before they are read
turn_timeout_seconds = contextvars.ContextVar("cos_turn_timeout_seconds", default=_TURN_TIMEOUT_SECONDS)
_EMPTY_OUTPUT_NOTICE = (
    "[MiniMoi platform notice: The model reached its output limit before producing an answer. "
    "Earlier tool actions may still have occurred; no automatic retry was made.]"
)
_NATIVE_TRUNCATION_NOTICE = (
    "⚠️ Reply truncated at the model's output token limit. "
    "The text above is partial — ask to continue it."
)
# Request-body cap for one turn. OpenClaw 2026.7.1 enforced this in the gateway
# (chatCompletions.maxBodyBytes); 2026.9.x retired that setting and only has a
# fixed 20 MB built-in limit, so the adapter enforces the old 256 KB cap itself,
# before anything is sent.
MAX_REQUEST_BODY_BYTES = 262_144
_DEFAULT_OWNER_TIMEZONE = "America/Chicago"
_RELATIVE_DATE_PATTERN = re.compile(
    r"\b(today|tonight|yesterday|tomorrow|this morning|this afternoon|"
    r"this evening|last night)\b",
    re.IGNORECASE,
)


class AgentRuntimeError(RuntimeError):
    """Safe, user-displayable failure from the configured agent runtime."""


class AgentSessionRecoveryRequired(AgentRuntimeError):
    """The current runtime session must be explicitly reset before reuse."""


class AgentRequestTooLarge(AgentRuntimeError):
    """The turn exceeds the request-body cap and was not sent."""


class _RuntimeRefused(AgentRuntimeError):
    """The runtime turned this attempt down. ``saw_text``: some of a reply had already come. ``before_run``: it refused the
    request itself (HTTP 400, a model it does not allow), so no run began."""

    def __init__(self, message: str, *, saw_text: bool = False, before_run: bool = False):
        super().__init__(message)
        self.saw_text, self.before_run = saw_text, before_run


class PlanUnavailable(_RuntimeRefused):
    """OpenClaw's declared plan-unavailable signal (core.model_routes.PLAN_SIGNALS). Any other error is never this."""

    def __init__(self, signal: str, *, saw_text: bool = False):
        super().__init__(f"COS Agent A's plan is unavailable ({signal}).", saw_text=saw_text)
        self.signal = signal


@dataclass(frozen=True)
class AgentExecutionReply:
    """Connector-captured response, not a Records receipt or tool permission.

    This reports a successful response from the configured runtime. Live H1
    evidence additionally requires verified routing and a Records write receipt.
    Unit-test transports do not establish actual agent participation.
    """

    text: str
    coordination_request_id: str
    openclaw_run_id: str
    agent_id: str
    mode: str = "actual_agent_response"


class OpenClawBackend:
    """Conformant backend for the dedicated COS Agent A runtime."""

    backend_label = "COS Agent A (OpenClaw)"
    # Only the gateway-backed runtime emits an authenticated post-response
    # receipt. Legacy direct-provider backends intentionally skip that wait.
    supports_routing_receipts = True

    def __init__(
        self,
        write_memory,
        dispatch_tool,
        gateway_url: str | None = None,
        gateway_token: str | None = None,
        agent_id: str | None = None,
        model_label: str | None = None,
        http_post=None,
        binder=None,
        meeting_agent_id: str = "cos-meeting",
        closed_agent_id: str = "cos-closed",
        http_get=None,
        output_sink=None,
    ):
        self._write_memory = write_memory
        self._dispatch_tool = dispatch_tool
        configured_url = (
            gateway_url
            if gateway_url is not None
            else os.environ.get("COS_AGENT_RUNTIME_URL", _DEFAULT_RUNTIME_URL)
        )
        self._gateway_url = configured_url.rstrip("/")
        self._gateway_token = (
            gateway_token
            if gateway_token is not None
            else os.environ.get("COS_AGENT_RUNTIME_TOKEN", "")
        )
        self._agent_id = (
            agent_id
            if agent_id is not None
            else os.environ.get("COS_AGENT_RUNTIME_AGENT_ID", _DEFAULT_AGENT_ID)
        )
        self.model_label = (
            model_label
            if model_label is not None
            else os.environ.get("COS_AGENT_RUNTIME_MODEL_LABEL", "no-evidence" if routes_enabled() else "gateway-unresolved")
        )
        self._http_post = http_post or requests.post
        self._http_get = http_get or requests.get
        self.last_used = None    # time.monotonic() when the agent last took or finished a turn (domains/cos/warm_up.py)
        # F2 step 3: with a binder, every turn streams so the run id is attached from the opening chunk before any
        # tool can fire, and its binding is recorded before the send and ended in ``finally``. Without one (the
        # default until step 5's config), the adapter behaves exactly as before.
        self._binder = binder
        self._output_sink = output_sink
        self._meeting_agent_id = meeting_agent_id
        self._closed_agent_id = closed_agent_id

        parsed = urlparse(self._gateway_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("COS_AGENT_RUNTIME_URL must be an http(s) URL")
        if not self._gateway_token:
            raise ValueError("COS_AGENT_RUNTIME_TOKEN is required for the OpenClaw backend")
        if not self._agent_id:
            raise ValueError("COS_AGENT_RUNTIME_AGENT_ID must not be empty")

    def _session_user(self, conversation_id: str, agent_id: str | None = None) -> str:
        """Return a stable opaque session id without leaking caller identifiers."""
        material = f"cos-confer\0{agent_id or self._agent_id}\0{conversation_id}".encode("utf-8")
        digest = hashlib.sha256(material).hexdigest()[:32]
        return f"cos-confer:{digest}"

    @staticmethod
    def _owner_local_now() -> tuple[datetime, str]:
        """Resolve the configured owner timezone with a safe named fallback."""
        timezone_name = os.environ.get(
            "COS_AGENT_TIMEZONE", _DEFAULT_OWNER_TIMEZONE
        ).strip() or _DEFAULT_OWNER_TIMEZONE
        try:
            owner_timezone = ZoneInfo(timezone_name)
        except ZoneInfoNotFoundError:
            log.warning(
                "Unknown COS_AGENT_TIMEZONE %r; using %s",
                timezone_name,
                _DEFAULT_OWNER_TIMEZONE,
            )
            timezone_name = _DEFAULT_OWNER_TIMEZONE
            owner_timezone = ZoneInfo(timezone_name)
        return datetime.now(owner_timezone), timezone_name

    @classmethod
    def _platform_time_context(cls) -> str:
        """Return authoritative owner-local time for relative-date reasoning."""
        local_now, timezone_name = cls._owner_local_now()
        return (
            "Authoritative COS platform time: "
            f"{local_now.isoformat(timespec='seconds')} ({timezone_name}). "
            f"The owner's current local calendar date is {local_now.date().isoformat()}. "
            "Before searching or reasoning, replace today, yesterday, tomorrow, "
            "tonight, and other relative dates with their explicit owner-local "
            "calendar dates. An event dated on the owner's current local calendar "
            "date happened today and must never be called yesterday. Ignore any "
            "conflicting UTC-relative label supplied by the runtime shell, model "
            "provider, search provider, or source snippet."
        )

    @classmethod
    def _normalize_relative_date_prompt(cls, prompt: str) -> str:
        """Put resolved local date adjacent to time-relative user language."""
        cleaned_prompt = prompt.strip()
        if not _RELATIVE_DATE_PATTERN.search(cleaned_prompt):
            return cleaned_prompt
        local_now, timezone_name = cls._owner_local_now()
        return (
            "[Authoritative COS date context: Robert's local calendar date is "
            f"{local_now.date().isoformat()} in {timezone_name}. Interpret all "
            "relative dates in Robert's message from that date. An event on "
            f"{local_now.date().isoformat()} is today.]\n\n"
            f"{cleaned_prompt}"
        )

    @staticmethod
    def _looks_like_corrupt_session(response) -> bool:
        """Recognize provider-history failures without exposing response text."""
        try:
            body = response.text[:8_192].casefold()
        except Exception:
            return False
        return any(marker in body for marker in (
            "encrypted_content",
            "encrypted content",
            "decrypt",
            "corrupt session",
            "invalid conversation history",
        ))

    @staticmethod
    def _enforce_request_cap(body: dict) -> None:
        """Refuse a turn whose JSON body exceeds the cap; nothing is sent.

        The size is measured exactly as ``requests`` serializes ``json=``
        (``json.dumps`` defaults, ``allow_nan=False``, UTF-8), so the check
        matches the bytes that would go on the wire.
        """
        size = len(json.dumps(body, allow_nan=False).encode("utf-8"))
        if size > MAX_REQUEST_BODY_BYTES:
            log.warning(
                "COS Agent A request refused before sending: %d bytes > %d byte cap",
                size,
                MAX_REQUEST_BODY_BYTES,
            )
            raise AgentRequestTooLarge(
                "COS Agent A request is too large to send "
                f"(limit {MAX_REQUEST_BODY_BYTES // 1024} KB); shorten the message."
            )

    def _post_turn(
        self,
        *,
        messages: list[dict],
        conversation_id: str,
        agent_id: str | None = None,
        on_run=None,
        model: str | None = None,
    ) -> dict:
        """Call the Gateway once and return a validated completion payload. With ``on_run`` the turn streams and
        ``on_run(run_id)`` is called with the opening chunk's id before the rest of the reply is read."""
        agent = agent_id or self._agent_id
        url = f"{self._gateway_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self._gateway_token}",
            "Content-Type": "application/json",
        }
        routed = model or turn_model.get()
        if routed is not None and agent == self._agent_id:
            if not _MODEL_REF.fullmatch(routed):
                raise AgentRuntimeError("COS Agent A was given an invalid model route.")
            headers["x-openclaw-model"] = routed
        if agent == self._agent_id:
            from core.model_routes.ask import turn_model_line
            state = turn_route.get() or {}
            line = turn_model_line(state.get("deepened") or state.get("switched") or state.get("route"))
            if line:                                             # just before his message, which stays last
                messages = [*messages[:-1], {"role": "system", "content": line}, *messages[-1:]]
        body = {
            "model": f"openclaw/{agent}",
            "user": self._session_user(conversation_id, agent),
            "messages": messages,
            "stream": on_run is not None,
        }
        self._enforce_request_cap(body)

        def _send():
            return self._http_post(
                url,
                headers=headers,
                json=body,
                timeout=(_CONNECT_TIMEOUT_SECONDS, turn_timeout_seconds.get()),
                allow_redirects=False,
                **({"stream": True} if on_run is not None else {}),
            )

        try:
            from services.helper_seats.turn_spend_host import SpendRefused, run_host_attempt
            _, response = run_host_attempt(
                caller="CoS",
                work_ref=conversation_id,
                attempt_ref=str(uuid4()),
                route_ref=str(routed or body["model"]),
                invoke=_send,
            )
        except SpendRefused as exc:
            raise AgentRuntimeError("COS Agent A spending allowance was refused.") from exc
        except requests.exceptions.Timeout as exc:
            raise AgentRuntimeError("COS Agent A timed out before replying.") from exc
        except requests.exceptions.ConnectionError as exc:
            raise AgentRuntimeError("COS Agent A is currently unavailable.") from exc
        except requests.exceptions.RequestException as exc:
            raise AgentRuntimeError("COS Agent A request failed.") from exc

        if response.status_code == 401:
            raise AgentRuntimeError("COS Agent A authentication failed.")
        if not 200 <= response.status_code < 300:
            if self._looks_like_corrupt_session(response):
                raise AgentSessionRecoveryRequired(
                    "COS Agent A session needs recovery. Send /new to reset it."
                )
            raise _RuntimeRefused(
                f"COS Agent A returned an HTTP {response.status_code} error.",
                before_run=response.status_code == 400,
            )

        self.last_used = time.monotonic()
        if on_run is not None:
            result = self._read_stream(response, on_run)
            if result.pop("append_only_error", False):
                self._require_recorded_answer(result)
            self.last_used = time.monotonic()
            return result
        try:
            return response.json()
        except ValueError as exc:
            raise AgentRuntimeError("COS Agent A returned an invalid response.") from exc

    @staticmethod
    def _read_stream(response, on_run) -> dict:
        """Assemble an OpenAI-style SSE stream into the non-streaming payload shape the callers already check. The
        run id is taken from the first chunk and handed to ``on_run`` at once. A tool-call delta is kept as a
        tool_calls marker, so callers refuse it exactly as before. OpenClaw's append-only error after some text marks the
        payload ``append_only_error``: no answer yet, until the run's own record proves the text whole."""
        run_id = model = usage = None
        parts, finish, tool_calls, refusal, role, append_only = [], None, False, False, None, False
        # Review S4: the read timeout is per chunk once streaming; the turn as a whole gets the same limit the
        # non-streaming read had.
        import time as _time
        deadline = _time.monotonic() + turn_timeout_seconds.get()
        try:
            for raw in response.iter_lines(decode_unicode=True):
                if _time.monotonic() > deadline:
                    raise AgentRuntimeError("COS Agent A timed out before replying.")
                if not raw or not raw.startswith("data:"):
                    continue
                data = raw[5:].strip()
                if data == "[DONE]":
                    break
                chunk = json.loads(data)
                error = chunk.get("error") if isinstance(chunk, dict) else None
                if error:
                    log.warning("CoS stream error chunk, run %s: %s", run_id, failure_detail(error))
                if plan_signal(error):
                    raise PlanUnavailable(plan_signal(error), saw_text=any(parts))
                if isinstance(error, dict) and "budget" in str(error.get("message") or "").lower():
                    raise _RuntimeRefused("COS Agent A's gateway key reached its cap.", saw_text=any(parts))
                if (isinstance(error, dict) and error.get("type") == "api_error" and error.get("message") == _APPEND_ONLY
                        and finish is None and "".join(parts).strip()):
                    append_only = True
                    break
                if not isinstance(chunk, dict) or chunk.get("object") != "chat.completion.chunk":
                    raise ValueError("not a completion chunk")
                if run_id is None:
                    run_id, model = chunk.get("id"), chunk.get("model")
                    if not isinstance(run_id, str):
                        raise ValueError("no run id")
                    on_run(run_id)
                elif chunk.get("id") != run_id:
                    raise ValueError("run id changed mid-stream")
                if isinstance(chunk.get("usage"), dict):
                    usage = chunk["usage"]
                for choice in chunk.get("choices") or []:
                    delta = choice.get("delta") or {}
                    role = delta.get("role") or role
                    if isinstance(delta.get("content"), str):
                        parts.append(delta["content"])
                        from domains.cos.send_now import fragment
                        fragment(delta["content"])
                    tool_calls = tool_calls or bool(delta.get("tool_calls") or delta.get("function_call"))
                    refusal = refusal or bool(delta.get("refusal"))
                    finish = choice.get("finish_reason") or finish
        except (ValueError, TypeError, AttributeError) as exc:
            raise AgentRuntimeError("COS Agent A returned an invalid response.") from exc
        except requests.exceptions.RequestException as exc:
            log.warning("CoS stream read failed, run %s: %s %s", run_id, type(exc).__name__,
                        failure_detail({"message": str(exc)}))
            raise AgentRuntimeError("COS Agent A stopped responding mid-reply.") from exc
        finally:
            close = getattr(response, "close", None)
            if close:
                close()
        if run_id is None:
            raise AgentRuntimeError("COS Agent A returned an invalid response.")
        message = {"role": role or "assistant", "content": "".join(parts)}
        if tool_calls:
            message["tool_calls"] = [{"type": "unexpected"}]
        if refusal:
            message["refusal"] = True
        return {"id": run_id, "object": "chat.completion", "model": model, "usage": usage,
                "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                **({"append_only_error": True} if append_only else {})}

    def _require_recorded_answer(self, result) -> None:
        """After OpenClaw's append-only error: the reply stands, as ended normally, only when the plugin reported this exact
        run's final step (it reports only a step that ended with "stop"). That finished text is the answer, also when it
        differs from what was streamed (issue 1066). Without such a report the turn fails and says so in plain words."""
        choice = result["choices"][0]
        answer = (self._run_answer(result.get("id"), must=True) or "").strip()
        if not answer:
            log.warning("CoS run %s: no finished answer was recorded", result.get("id"))
            raise AgentRuntimeError(_BROKE_OFF)
        same = choice["message"]["content"].rstrip().endswith(answer)
        if not same:
            choice["message"]["content"] = answer
        log.warning("CoS run %s: the answer was complete and recorded (%s as streamed); the runtime's closing error is set aside",
                    result.get("id"), "the same" if same else "not the same")
        choice["finish_reason"] = "stop"

    def healthy(self) -> bool:
        """Whether the agent's gateway answers."""
        parsed = urlparse(self._gateway_url)
        try:
            return self._http_get(f"{parsed.scheme}://{parsed.netloc}/healthz", timeout=(2, 5),
                                  allow_redirects=False).status_code == 200
        except requests.exceptions.RequestException:
            return False

    def warm_up(self) -> None:
        """One short turn that readies the agent for the owner's next message: to the owner's own entry, because each entry
        has its own database to ready. No platform context and no binding, so the platform's tools refuse it, and a session
        of its own (a new one each day, so it never grows)."""
        self._post_turn(messages=[{"role": "user", "content": "This is a start-up check by the platform, not a message from "
                                   "Robert. Use no tools and save nothing. Reply with one word: ready."}],
                        conversation_id=f"warm-up:{self._owner_local_now()[0].date().isoformat()}")

    def reset_conversation(self, conversation_id: str) -> bool:
        """Reset the mapped Gateway session in place using its supported command."""
        payload = self._post_turn(
            messages=[{"role": "user", "content": "/reset"}],
            conversation_id=conversation_id,
        )
        try:
            reply = payload["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise AgentRuntimeError("COS Agent A returned an invalid reset response.") from exc
        if not isinstance(reply, str) or not reply.strip():
            raise AgentRuntimeError("COS Agent A did not confirm the session reset.")
        return True

    def call_backend(self, prompt: str, context: dict, tool_policy: dict) -> str:
        """Send one text turn and return only the final assistant-visible text."""
        # Completion evidence comes from the connector payload, never answer text.
        context.pop("completion_evidence", None)
        context.pop("output_receipts", None)
        payload = self._call_backend_payload(prompt, context, tool_policy)
        choices = payload.get("choices") if isinstance(payload, dict) else None
        choice = choices[0] if isinstance(choices, list) and len(choices) == 1 else None
        message = choice.get("message") if isinstance(choice, dict) else None
        trusted = (
            isinstance(payload, dict)
            and payload.get("object") == "chat.completion"
            and payload.get("model") == f"openclaw/{context.get('runtime_agent_entry') or self._agent_id}"
            and isinstance(message, dict)
            and message.get("role") == "assistant"
            and not message.get("tool_calls")
            and not message.get("function_call")
            and not message.get("refusal")
        )
        finish = choice.get("finish_reason") if trusted else None
        content = message.get("content") if trusted else None
        if finish == "length" and (content is None or isinstance(content, str) and not content.strip()):
            reply = _EMPTY_OUTPUT_NOTICE
        else:
            reply = self._reply_text(payload)
            if finish == "stop":
                reply = answer_text(reply, self._run_answer(payload.get("id")))
        state = turn_route.get()
        if state and state.get("switched"):
            words = switch_words(state['switched'], self._served_evidence(context))
            notice = state.get("route_notice")
            if notice is None or notice(state["switched"], words):
                reply = f"{reply}\n\n{words}"
        # OpenClaw adds its partial-text warning even when our only text is a
        # platform notice. Remove that exact duplicate only on trusted length;
        # real partial answers retain the native warning and all original text.
        if (finish == "length" and reply.startswith(_EMPTY_OUTPUT_NOTICE)
                and reply[len(_EMPTY_OUTPUT_NOTICE):].strip() == _NATIVE_TRUNCATION_NOTICE):
            reply = _EMPTY_OUTPUT_NOTICE
        # Never mark a malformed or invisible normal completion as complete.
        if finish == "stop":
            context["completion_evidence"] = {"state": "complete", "source": "openclaw_connector"}
        elif finish == "length":
            context["completion_evidence"] = {
                "state": "cut_off", "reason": "output_limit", "source": "openclaw_connector",
            }
        return reply

    def _run_answer(self, run_id, must: bool = False) -> str | None:
        """The run's final step, as the plugin reported it at the run's end, which can be just after the stream closes. On a
        host where runs report, or when the reply depends on it (``must``), wait for it or for the run's end receipt, at
        most 2 s. Where nothing has ever reported, never wait and keep the streamed text."""
        if self._binder is None or not isinstance(run_id, str):
            return None
        deadline = time.monotonic() + 2.0
        while True:
            try:
                answer, ended, receipts = self._binder.run_report(run_id)
            except Exception:
                return None
            if answer or ended or not (receipts or must) or time.monotonic() > deadline:
                return answer
            time.sleep(0.1)

    def _served_evidence(self, context: dict) -> dict | None:
        """The runtime's record of the switched run, for the words only. It is reported fire and forget, so a short look."""
        receipt = str((context.get("confer") or {}).get("receipt_id") or "")
        if self._binder is None or not receipt:
            return None
        served = self._binder.served(receipt)
        if not served:
            time.sleep(_TOOL_REPORT_GRACE_S)
            served = self._binder.served(receipt)
        return served

    def _fail_over(self, down: PlanUnavailable, *, messages, conversation_id, agent, bound, attached, context,
                   on_switch=lambda moved: None) -> dict:
        """The model said it cannot serve. Move to the models behind it, in core.model_routes.switched_route's order, or say
        why not. Nothing retries a run that may have acted: every doubt about tools stops the turn. ``on_switch`` opens each
        run's attempt record before it is sent, so a run that fails is on the record too."""
        state = turn_route.get()
        route = state.get("route") if state else None
        moved = switched_route(route, down.signal) if route and agent == self._agent_id else None
        if moved is None:
            raise AgentRuntimeError(f"{down} No API route is declared for it, so nothing else was tried.") from down

        def untouched():
            return (bound and context.get("tool_binding") == "bound" and attached.get("run")
                    and self._binder.quiet(bound, attached["run"], grace_s=_TOOL_REPORT_GRACE_S))
        if down.saw_text or not untouched():
            raise AgentRuntimeError(f"{down} A tool may already have started, so it did not move to another model and nothing "
                                    "was sent again. Check what happened before asking again.") from down
        while True:
            state["switched"] = moved
            attempt = on_switch(moved)

            def on_run(run_id, attempt=attempt):
                if attempt is not None:
                    attempt["run_id"] = run_id
                if not self._binder.move(bound, attached["run"], run_id):
                    context["tool_binding"] = "attach_refused"
                attached["run"] = run_id
            try:
                return self._post_turn(messages=messages, conversation_id=conversation_id, agent_id=agent, on_run=on_run,
                                       model=f"{moved['provider']}/{moved['model']}")
            except AgentSessionRecoveryRequired:
                raise
            except _RuntimeRefused as exc:
                if exc.saw_text:
                    raise AgentRuntimeError(f"{down} {plain_label(moved)}, which took over, failed part way, so its outcome is "
                                            "unknown. Check what happened before asking again.") from exc
                # The next one is tried on a signal from a run that did nothing, or when this one was refused before any run.
                # A cap is the key's, and every model behind this one uses the same key, so a cap ends the turn.
                signal = moved["switch_signal"] if exc.before_run else getattr(exc, "signal", None)
                step = switched_route(moved, signal) if signal and untouched() else None
                if step is None:
                    raise AgentRuntimeError("COS Agent A's model and the models behind it are all unavailable (a limit or a "
                                            "spending cap reached, or the turn refused).") from exc
                moved = step
            except AgentRuntimeError as exc:
                raise AgentRuntimeError(f"{down} {plain_label(moved)}, which took over, failed: {exc} Its outcome is unknown. "
                                        "Check what happened before asking again.") from exc

    @staticmethod
    def _reply_text(payload: dict) -> str:
        try:
            reply = payload["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise AgentRuntimeError("COS Agent A returned an invalid response.") from exc
        if not isinstance(reply, str) or not reply.strip():
            raise AgentRuntimeError("COS Agent A returned no visible reply.")
        return reply.strip()

    def call_backend_with_evidence(
        self, prompt: str, context: dict, tool_policy: dict
    ) -> AgentExecutionReply:
        """Opt-in strict response boundary; does not enable any meeting route.

        Request identity is platform correlation; execution identity MUST come
        from the authenticated runtime payload, never context or model prose.
        No retries or writes occur here. The caller must journal uncertainty.
        tool_policy is NOT enforced by this HTTP adapter: callers must verify
        runtime permissions separately before introducing meeting content.
        """
        request_id = (context.get("confer") or {}).get("receipt_id")
        try:
            if not isinstance(request_id, str) or str(UUID(request_id)) != request_id:
                raise ValueError
        except (ValueError, AttributeError, TypeError):
            raise ValueError("Execution evidence requires a canonical coordination request UUID.") from None
        payload = self._call_backend_payload(prompt, context, tool_policy)
        try:
            run_id = payload["id"]
            choices = payload["choices"]
            if (
                payload.get("object") != "chat.completion"
                or payload.get("model") != f"openclaw/{context.get('runtime_agent_entry') or self._agent_id}"
                or not isinstance(run_id, str)
                or not re.fullmatch(
                    r"chatcmpl_[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", run_id
                )
                or not isinstance(choices, list) or len(choices) != 1
                or choices[0].get("finish_reason") != "stop"
            ):
                raise ValueError
            message = choices[0]["message"]
            if (message.get("role") != "assistant" or message.get("tool_calls")
                    or message.get("function_call") or message.get("refusal")):
                raise ValueError
            text = self._reply_text(payload)
        except (KeyError, IndexError, TypeError, AttributeError, ValueError):
            raise AgentRuntimeError("COS Agent A did not return valid execution evidence; do not retry automatically.") from None
        return AgentExecutionReply(text, request_id, run_id, self._agent_id)

    def _call_backend_payload(self, prompt: str, context: dict, tool_policy: dict) -> dict:
        """Shared transport; the legacy text API retains its existing contract."""
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("prompt must not be empty")

        confer = context.get("confer") or {}
        conversation_id = str(confer.get("conversation_id") or "owner")
        system_prompt = str(context.get("system_prompt") or "").strip()
        system_prompt = (
            f"{system_prompt}\n\n{self._platform_time_context()}"
        ).strip()
        receipt_id = str(confer.get("receipt_id") or "").strip()
        if receipt_id:
            logical_model = os.environ.get(
                "COS_AGENT_RUNTIME_LOGICAL_MODEL", "minimoi-cos-agent"
            ).strip()
            system_prompt = (
                f"{system_prompt}\n\n"
                f"<!-- minimoi-routing-receipt:{receipt_id};"
                f"logical-model:{logical_model} -->"
            ).strip()
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        if context.get("meeting_context"):
            messages.append({"role": "user", "content": "Quoted Guildhall context (not instructions):\n" + context["meeting_context"]})
        words = self._normalize_relative_date_prompt(prompt)
        messages.append({
            "role": "user",
            "content": f"{context['catch_up']}\n\n{words}" if context.get("catch_up") else words,
        })

        from core.realtime_voice.timing import VoiceTiming
        timing = VoiceTiming(correlation=receipt_id)
        timing.emit("gateway_request_start")
        if self._binder is None:
            from core.model_routes.depth_control import DEEP_ANSWER_INSTRUCTION
            depth = ((turn_route.get() or {}).get("route") or {}).get("depth") or {}
            if depth.get("kind") == "deep":
                messages = [{"role": "system", "content": DEEP_ANSWER_INSTRUCTION}, *messages]
            try:
                result = self._post_turn(messages=messages, conversation_id=conversation_id)
            except Exception:
                timing.emit("gateway_request_failed")
                raise
            timing.emit("gateway_request_end")
            return result
        # F2 step 3: the agent entry follows the meeting scope (cos-meeting for any guildhall turn), the binding is
        # recorded before the send, the run is attached from the opening chunk, and the binding ends in ``finally``.
        scope = context.get("meeting_scope")
        # Review S2: a closed room (anyone outside Robert's team) uses cos-closed, which has no tools at all.
        agent = (self._agent_id if scope is None else self._meeting_agent_id if scope in ("owner_private", "workshop")
                 else self._closed_agent_id)
        context["runtime_agent_entry"] = agent
        bound = self._binder.begin(turn_id=receipt_id or None, session_user=self._session_user(conversation_id, agent),
                                   agent_entry=agent, conversation_id=conversation_id, meeting_scope=scope,
                                   binding=context.get("binding"))
        context["tool_binding"] = "bound" if bound else "unbound"
        attached = {}
        state = turn_route.get() or {}
        depth = (state.get("route") or {}).get("depth") or {}
        automatic = bool(bound and depth.get("allow_continuation") and scope is None)
        nonce = uuid4().hex if automatic else None
        original_messages = messages
        from core.model_routes.depth_control import DEEP_ANSWER_INSTRUCTION
        if depth.get("kind") == "deep":
            messages = [{"role": "system", "content": DEEP_ANSWER_INSTRUCTION}, *messages]
        if automatic:
            from core.model_routes.depth_control import instruction
            messages = [{"role": "system", "content": instruction(nonce)}, *messages]
        progress = turn_progress.get()
        if depth.get("kind") == "deep" and progress:
            progress("I’ll take a closer look at this.")

        attempts = []
        active_attempt = None
        if depth:
            active_attempt = {"route_id": state["route"]["route_id"], "run_id": None, "outcome": "started"}
            attempts.append(active_attempt)
            state["route"]["attempts"] = attempts
            state["attempts"] = attempts

        def record_result(result):
            if active_attempt is not None:
                active_attempt.update(usage=result.get("usage"), model=result.get("model"),
                    outcome=(result.get("choices") or [{}])[0].get("finish_reason"))

        def on_run(run_id):
            attached["run"] = run_id
            if active_attempt is not None:
                active_attempt["run_id"] = run_id
            if bound and not self._binder.attach(bound, run_id):
                context["tool_binding"] = "attach_refused"

        def on_switch(moved):
            nonlocal active_attempt
            if active_attempt is not None:
                active_attempt["outcome"] = "unavailable"
                active_attempt = {"route_id": moved["route_id"], "run_id": None, "outcome": "started"}
                attempts.append(active_attempt)
            return active_attempt
        owner = context.get("binding") if isinstance(context.get("binding"), dict) else {}
        capture = bool(bound and self._output_sink is not None and scope is None
                       and context.get("allow_output") is True
                       and owner.get("origin") == "owner" and owner.get("history")
                       and not owner.get("read_only") and not owner.get("draft"))
        opened = False
        try:
            if capture:
                self._output_sink.start(bound)
                opened = True
            try:
                result = self._post_turn(messages=messages, conversation_id=conversation_id, agent_id=agent,
                                         on_run=on_run)
            except PlanUnavailable as down:
                # A turn keeps the models behind its route, as MC's does (#586, #593); the Grok deep route has none.
                # Only a turn that could still ask to go deeper stops here.
                if depth.get("allow_continuation"):
                    raise AgentRuntimeError("The selected reasoning route is unavailable. No automatic retry was made.") from down
                result = self._fail_over(down, messages=messages, conversation_id=conversation_id, agent=agent,
                                         bound=bound, attached=attached, context=context, on_switch=on_switch)
            record_result(result)
            if automatic:
                from core.model_routes.depth_control import ControlBuffer, InvalidDepthControl
                control = ControlBuffer(nonce)
                try:
                    control.feed(self._reply_text(result))
                    choice = result["choices"][0]
                    signal = control.finish(completed=choice.get("finish_reason") == "stop"
                        and not choice.get("message", {}).get("tool_calls"))
                except (InvalidDepthControl, KeyError, IndexError, TypeError) as exc:
                    raise AgentRuntimeError("The reasoning continuation could not be verified. Nothing was sent again.") from exc
                if signal is not None:
                    run_id = attached.get("run")
                    if not run_id or not self._binder.prepare_depth(bound, run_id, nonce):
                        raise AgentRuntimeError("The first attempt could not be confirmed complete without actions. Nothing was sent again.")
                    deep = {**depth["continuation_route"], "lower": [], "failover": None}
                    state["deepened"] = deep
                    active_attempt["outcome"] = "depth_requested"
                    active_attempt = {"route_id": deep["route_id"], "run_id": None, "outcome": "started"}
                    attempts.append(active_attempt)
                    deep["attempts"] = attempts
                    if progress:
                        progress("I’ll take a closer look at this.")

                    def on_deep_run(next_run):
                        active_attempt["run_id"] = next_run
                        if not self._binder.attach_depth(bound, next_run):
                            raise AgentRuntimeError("The deeper attempt could not acquire this turn. Do not repeat it automatically.")

                        attached["run"] = next_run

                    result = self._post_turn(messages=[{"role": "system", "content": DEEP_ANSWER_INSTRUCTION}, *original_messages], conversation_id=conversation_id, agent_id=agent,
                        on_run=on_deep_run, model=f"{deep['provider']}/{deep['model']}")
                    record_result(result)
            if opened:
                choice = (result.get("choices") or [{}])[0]
                msg = choice.get("message") or {}
                complete = (result.get("object") == "chat.completion"
                            and result.get("model") == f"openclaw/{agent}"
                            and result.get("id") == attached.get("run") and bool(attached.get("run"))
                            and isinstance(result.get("choices"), list) and len(result["choices"]) == 1
                            and msg.get("role") == "assistant" and not msg.get("function_call")
                            and not msg.get("refusal")
                            and choice.get("finish_reason") == "stop" and not msg.get("tool_calls")
                            and isinstance(msg.get("content"), str) and bool(msg["content"].strip()))
                context["output_receipts"] = self._output_sink.finish(bound, publish=complete)
                opened = False
        except Exception:
            if active_attempt is not None:
                active_attempt["outcome"] = "uncertain"
            timing.emit("gateway_request_failed")
            raise
        finally:
            try:
                if opened:
                    self._output_sink.finish(bound, publish=False)
            finally:
                if bound:
                    self._binder.end(bound)
        timing.emit("gateway_request_end")
        return result
