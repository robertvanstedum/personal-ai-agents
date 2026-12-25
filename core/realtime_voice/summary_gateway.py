"""A voice session's summary as a plain completion through the model gateway (Spec 165 v0.2 §5.4, decision D22 (a)).

The summary is not the person's agent turn: a "use no tools" prompt is not a boundary, and the agent runtimes run with
tools. So it is one chat completion through the LiteLLM model gateway, the way the agent runtimes reach it
(http://model-gateway:4000/v1, an OpenAI-compatible Chat Completions endpoint), with:

* no tool definitions, no tool choice, no agent runtime and no conversation or session binding (no ``user``);
* this session's kept records only, as the core's summary prompt bounds them, and the person's name and card;
* a capped key of its own per host, named by the host's adapter (MC: ``voice-summary-mc``), read from the environment
  as MINIMOI_GATEWAY_KEY_<NAME> (MINIMOI_GATEWAY_KEY_VOICE_SUMMARY_MC); the model is gateway configuration: the request
  names the gateway's alias, minimoi-voice-summary, and the gateway maps it to a concrete model;
* one call, never retried, bounded by a total deadline of 35 s (FR N2): inside it, 5 s to connect and 30 s for each
  read. The per-read limit alone is not a bound (a gateway that trickles its body keeps a read alive), so the call runs
  in its own thread and the server stops waiting at the deadline, well inside the page's 45 s bound and the core's 60 s
  stale-attempt rule. The body is read as it arrives, and the thread stops reading and closes the connection at the
  deadline (V note gateway): a gateway trickling its answer is cut at its next chunk. Until the headers arrive, and in a
  read that gets nothing, the thread can only wait out the read's own 30 s: so it ends at most 30 s after the deadline
  (65 s after the call began), and nothing is kept from it. When the page says "Summary unavailable", nothing is still
  being written for it here.

Anything but a plain text answer is unavailable: no key, the gateway down or refusing, a timeout, an error status, a
malformed answer, or a tool-call-shaped answer (tool_calls, function_call, finish_reason tool_calls). Unavailable is
never the live agent: there is no fallback. The bytes here never reach a log.
"""
from __future__ import annotations

import json as _json
import os
import re
import stat
import threading
import time

GATEWAY_URL_ENV = "MINIMOI_MODEL_GATEWAY_URL"
DEFAULT_GATEWAY_URL = "http://model-gateway:4000/v1"       # the agent runtimes' own gateway address
SUMMARY_MODEL = "minimoi-voice-summary"                    # a gateway alias: the concrete model is gateway configuration
CONNECT_TIMEOUT_S = 5
READ_TIMEOUT_S = 30
TOTAL_TIMEOUT_S = 35                                       # the whole call, however the gateway sends its answer
MAX_ANSWER_BYTES = 1 << 20                                 # a summary is a few KB; more is not one
MAX_TOKENS = 1200
TEMPERATURE = 0.2
_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")


def key_env(key_name):
    """The environment variable that holds a host's capped gateway key: voice-summary-mc -> MINIMOI_GATEWAY_KEY_VOICE_SUMMARY_MC."""
    if not isinstance(key_name, str) or not _NAME.fullmatch(key_name):
        raise ValueError("a summary key's name is lower-case letters, digits and '-'")
    return "MINIMOI_GATEWAY_KEY_" + key_name.upper().replace("-", "_")


def _key_from_file(path):
    """The key from a private file (production: ``<variable>_FILE``, so it never sits in a shared env file). Empty when
    there is none or it is not private: the summary then reads unavailable, as with no key at all."""
    if not path:
        return ""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_size > 512:
                return ""
            return os.read(fd, 513).decode("utf-8").strip()
        finally:
            os.close(fd)
    except (OSError, UnicodeDecodeError):
        return ""


class GatewaySummary:
    """One host's summary client: ``(system, prompt) -> (text, None) | (None, error word)``. ``http_post`` is
    requests.post unless a test hands in its own."""

    def __init__(self, key_name, *, environ=None, http_post=None):
        environ = os.environ if environ is None else environ
        self.key_name, self.env = key_name, key_env(key_name)
        self._key = environ.get(self.env) or _key_from_file(environ.get(self.env + "_FILE"))
        self.url =(environ.get(GATEWAY_URL_ENV) or DEFAULT_GATEWAY_URL).rstrip("/") + "/chat/completions"
        self._post = http_post

    def available(self):
        return bool(self._key)

    def request(self, system, prompt):
        """The whole request body: a plain completion, nothing else (no tools, no tool choice, no user binding)."""
        return {"model": SUMMARY_MODEL, "stream": False, "max_tokens": MAX_TOKENS, "temperature": TEMPERATURE,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]}

    def __call__(self, system, prompt):
        if not self._key:
            return None, "no_summary_key"
        from services.helper_seats.turn_spend_host import SpendRefused, run_host_attempt
        from uuid import uuid4

        def _send():
            return bounded_post(self._post or _streamed(time.monotonic() + TOTAL_TIMEOUT_S), self.url,
                                self.request(system, prompt), self._key, total_s=TOTAL_TIMEOUT_S,
                                timeout=(CONNECT_TIMEOUT_S, READ_TIMEOUT_S), thread="voice-summary-gateway")

        try:
            _, outcome = run_host_attempt(
                caller="voice", work_ref="voice:" + self.key_name, attempt_ref=str(uuid4()),
                route_ref=SUMMARY_MODEL, invoke=_send)
        except SpendRefused:
            return None, "cap_reached"
        payload, error = outcome
        return (None, error) if error is not None else answer_text(payload)


def bounded_post(post, url, body, key, *, total_s, timeout, thread):
    """One gateway call, never retried, in its own (daemon) thread named ``thread``; the caller stops waiting at
    ``total_s`` (the deadline ``post`` itself reads by, for _streamed). (the answer's JSON, None) for a 200, else (None,
    error word): timeout, gateway_down, key_refused, rate_limited, gateway_error or malformed. Shared by the summary and
    the understanding call (intent_gateway): one bounded call, one copy (review: "reuse, don't copy")."""
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    lock, finished, box = threading.Lock(), threading.Event(), {}

    def call():
        try:
            answer = post(url, json=body, timeout=timeout, allow_redirects=False, headers=headers)
        except Exception as exc:                        # never retried: one bounded call
            answer, box["error"] = None, exc
        with lock:
            late = box.get("abandoned", False)
            box["response"] = answer
        finished.set()
        if late and answer is not None and callable(getattr(answer, "close", None)):
            answer.close()                              # past the deadline: nobody reads it
    threading.Thread(target=call, name=thread, daemon=True).start()
    if not finished.wait(total_s):
        with lock:
            if "response" not in box:
                box["abandoned"] = True
        if box.get("abandoned"):
            return None, "timeout"
    if "error" in box:
        name = type(box["error"]).__name__.lower()
        return None, "timeout" if "timeout" in name or isinstance(box["error"], _Late) else "gateway_down"
    response = box["response"]
    status = getattr(response, "status_code", 0)
    if status in (401, 403):
        return None, "key_refused"
    if status == 429:
        return None, "rate_limited"
    if status != 200:
        return None, "gateway_error"
    try:
        return response.json(), None
    except ValueError:
        return None, "malformed"


class _Late(Exception):
    """The total deadline passed while the answer was still arriving."""


class _Answer:
    """What the streamed call read: its status and body (the part of a requests.Response the client uses)."""

    def __init__(self, status_code, body):
        self.status_code, self._body = status_code, body

    def json(self):
        return _json.loads(self._body)                     # ValueError (or its subclasses) when it is not JSON


def _streamed(deadline):
    """requests.post, its body read as it arrives (urllib3's read1), so the call's own thread stops at ``deadline`` and
    closes the connection (V note gateway). Each read still waits at most READ_TIMEOUT_S."""
    import requests

    def post(url, *, json, timeout, allow_redirects, headers):
        response = requests.post(url, json=json, timeout=timeout, allow_redirects=allow_redirects, headers=headers,
                                 stream=True)
        try:
            body = bytearray()
            while True:
                if time.monotonic() >= deadline:
                    raise _Late()
                chunk = response.raw.read1(16384, decode_content=True)
                if not chunk:
                    return _Answer(response.status_code, bytes(body))
                body += chunk
                if len(body) > MAX_ANSWER_BYTES:
                    return _Answer(response.status_code, b"")         # not a summary: malformed
        finally:
            response.close()
    return post


def answer_text(payload):
    """(text, None) for a plain assistant answer, else (None, why). A tool-call-shaped answer is never a summary."""
    choices = payload.get("choices") if isinstance(payload, dict) else None
    choice = choices[0] if isinstance(choices, list) and len(choices) == 1 and isinstance(choices[0], dict) else None
    message = choice.get("message") if choice else None
    if not isinstance(message, dict) or message.get("role") != "assistant":
        return None, "malformed"
    if message.get("tool_calls") or message.get("function_call") or choice.get("finish_reason") in ("tool_calls",
                                                                                                    "function_call"):
        return None, "tool_call"
    text = message.get("content")
    if not isinstance(text, str) or not text.strip():
        return None, "empty"
    return text, None
