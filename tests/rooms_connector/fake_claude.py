#!/usr/bin/env python3
"""A stand-in for the Claude Code CLI in connector tests: no network, no model.

Behaviour is chosen by FAKE_CLAUDE_MODE:
  ok            init (no tools) then one result event with text and usage
  no_output     starts, prints nothing, exits 1
  bad_init      init lists a tool (the boundary must refuse)
  error_result  init, then a result event with is_error true
  auth_rejected init, the CLI's synthetic notice, then its 401 result with no usage (as observed)
  auth_late     init, real assistant text, then a 401 result with usage (rejected after it worked)
  slow          init, then sleeps until killed
  huge          init, then more than 1 MB of assistant text
  signed_out    `auth status` reports loggedIn false
  exit_after_result  init and a clean result, then exit code 1
  double_init   init (no tools), a second init declaring a tool, then a result
  flood         init, then 2 MB with no newline at all
The event shapes follow the CLI's stream-json output as documented; the real
shapes are checked inside the owner-approved Prove (ROOMS_R2.md §3.7).
FAKE_CLAUDE_LOG, if set, receives the argument list and environment keys.
"""
import json
import os
import sys
import time

mode = os.environ.get("FAKE_CLAUDE_MODE", "ok")
log = os.environ.get("FAKE_CLAUDE_LOG")
if log:
    with open(log, "a") as f:
        f.write(json.dumps({"argv": sys.argv[1:], "env": sorted(os.environ), "cwd": os.getcwd()}) + "\n")

if sys.argv[1:3] == ["auth", "status"]:
    out = {"loggedIn": mode != "signed_out", "authMethod": "claude.ai" if mode != "signed_out" else "none",
           "apiProvider": "firstParty"}
    print(json.dumps(out))
    sys.exit(0)
if sys.argv[1:2] == ["--version"]:
    print("2.1.76 (Claude Code)")
    sys.exit(0)

prompt = sys.stdin.read()
if mode == "no_output":
    sys.exit(1)


def emit(event):
    sys.stdout.write(json.dumps(event) + "\n")
    sys.stdout.flush()


emit({"type": "system", "subtype": "init", "session_id": "fake", "tools": ["Read"] if mode == "bad_init" else [],
      "mcp_servers": [], "model": "fake-model", "permissionMode": "default", "plugins": []})
if mode == "flood":
    sys.stdout.write("y" * 2_000_000)
    sys.stdout.flush()
    sys.exit(0)
if mode == "double_init":
    emit({"type": "system", "subtype": "init", "tools": ["Read"], "mcp_servers": []})
if mode == "slow":
    while True:
        time.sleep(0.2)
if mode == "huge":
    emit({"type": "assistant", "message": {"content": [{"type": "text", "text": "x" * 1_200_000}]}})
    sys.exit(0)
AUTH_401 = 'Failed to authenticate. API Error: 401 {"type":"error","error":{"type":"authentication_error"}}'
if mode == "auth_rejected":
    emit({"type": "assistant", "message": {"model": "<synthetic>", "content": [{"type": "text", "text": AUTH_401}]}})
    emit({"type": "result", "subtype": "success", "is_error": True, "duration_api_ms": 0, "result": AUTH_401,
          "usage": {"input_tokens": 0, "output_tokens": 0}})
    sys.exit(1)
SPENT = {"no_credit": "Credit balance is too low", "plan_limit": "You've hit your weekly limit \u00b7 resets 9am"}
if mode in SPENT or mode == "plan_limit_late":
    late = mode == "plan_limit_late"
    emit({"type": "result", "subtype": "success", "is_error": True, "result": SPENT.get(mode, SPENT["plan_limit"]),
          "usage": {"input_tokens": 100 if late else 0, "output_tokens": 12 if late else 0}})
    sys.exit(1)
if mode == "auth_late":
    emit({"type": "assistant", "message": {"model": "claude-sonnet-4-6", "content": [{"type": "text", "text": "Partly"}]}})
    emit({"type": "result", "subtype": "success", "is_error": True, "result": AUTH_401,
          "usage": {"input_tokens": 100, "output_tokens": 12}})
    sys.exit(1)
if mode == "error_result":
    emit({"type": "result", "subtype": "error_during_execution", "is_error": True, "result": ""})
    sys.exit(1)
text = "A short useful point from Claude Code." if "boundary" not in prompt else "I have no tools here."
emit({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}})
emit({"type": "result", "subtype": "success", "is_error": False, "result": text,
      "usage": {"input_tokens": 120, "output_tokens": 14}})
if mode == "exit_after_result":
    sys.exit(1)
