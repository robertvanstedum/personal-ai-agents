#!/usr/bin/env python3
"""Grok's connection to work threads (Spec 60), for staging only.

It watches one ledger of its own (marked ``.dev-grok-only``, which the Dev supervision sync routes Grok's requests to),
runs the Grok CLI once for each work-thread question, and records the reply. Production never shares that ledger.

Grok gets the question and the thread as text, and nothing else: no file or shell tools, no memory, no sub-agents, no
web fetch, in an empty folder under its strict sandbox. Its search of X stays, because the CLI cannot remove it.
A run is never repeated: once a question is picked up it is answered or recorded as not answered.
"""
from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from core.agent_requests import ledger as ar          # noqa: E402

AGENT = "grok"
THREAD_FILE = re.compile(r"^thread-T-[0-9a-f]{8}-to-\d+\.txt$")
GROK = os.environ.get("GROK_BIN") or str(Path.home() / ".grok" / "bin" / "grok")
RUN_S = 240
PER_HOUR = 20
REST_AFTER_FAILURE_S = 300
ANSWER_MAX = 15000
TOOLS_OFF = ("run_terminal_cmd,read_file,search_replace,write,grep,list_dir,web_search,web_fetch,todo_write,Agent,"
             "monitor,search_tool,use_tool,workflow,enter_plan_mode,exit_plan_mode,ask_user_question,send_feedback,"
             "image_gen,image_edit,image_to_video,reference_to_video,get_command_or_subagent_output,"
             "kill_command_or_subagent,wait_commands_or_subagents,spawn_subagent,scheduler_create,scheduler_delete,"
             "scheduler_list,update_goal")
DENY = ("Bash(*)", "Read(**)", "Edit(**)", "MCPTool(*)", "WebFetch(*)", "Grep(**)")
NOT_ANSWERED = "[Grok did not answer: {why}. This is a note from its connection, not Grok's words.]"


def command(prompt_file):
    out = [GROK, "--prompt-file", prompt_file, "--sandbox", "strict", "--permission-mode", "dontAsk", "--no-memory",
           "--no-subagents", "--no-plan", "--disable-web-search", "--max-turns", "3", "--output-format", "json",
           "--disallowed-tools", TOOLS_OFF]
    for rule in DENY:
        out += ["--deny", rule]
    return out


def ledger_root():
    root = Path(os.environ["MINIMOI_GROK_LEDGER"])
    if not root.is_absolute() or root.resolve() != root or not (root / ".dev-grok-only").is_file():
        raise SystemExit("not a Dev-only Grok ledger")
    return str(root)


def eligible(doc):
    r = doc["request"]
    return (r.get("from") == "mc" and r.get("origin") == "owner_message_via_mc"
            and bool(THREAD_FILE.match((r.get("attachment") or {}).get("name") or "")))


def prompt(root, doc):
    thread = ar.read_attachment(root, doc["request"]["request_id"])
    if thread is None:
        return None
    return ("You are Grok, taking part in a work thread between the owner and several AI agents. You have no files and "
            "no shell. Answer the question put to you, from the thread. Reply with your answer only.\n\n"
            f"{doc['request']['action']}\n\n--- the thread ---\n{thread}\n")


def clean(text):
    text = re.sub(r"[\u2028\u2029\x85]", "\n", text or "")                  # one reply stays one ledger line
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text).replace("\r", "").strip()
    return text.encode("utf-8")[:ANSWER_MAX].decode("utf-8", "ignore")


def run_grok(text, keep_alive):
    """(answer, None) or (None, why not). ``keep_alive`` is called while it runs."""
    folder = tempfile.mkdtemp(prefix="grok-thread-")
    try:
        path = os.path.join(folder, "question.txt")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        with tempfile.TemporaryFile() as out:
            proc = subprocess.Popen(command(path), cwd=folder, stdin=subprocess.DEVNULL, stdout=out,
                                    stderr=subprocess.DEVNULL, start_new_session=True)
            started = time.monotonic()
            while proc.poll() is None:
                if time.monotonic() - started > RUN_S:
                    os.killpg(proc.pid, signal.SIGKILL)           # only the run started just above
                    proc.wait()
                    return None, "its run took too long"
                keep_alive()
                time.sleep(1)
            out.seek(0)
            raw = out.read(1_000_000)
        if proc.returncode != 0:
            return None, f"its run failed (exit {proc.returncode})"
        try:
            doc = json.loads(raw)
            answer = clean(doc.get("text") or doc.get("result"))
        except (ValueError, AttributeError, TypeError):
            return None, "its reply could not be read"
        return (answer, None) if answer and not doc.get("is_error") else (None, "it returned no answer")
    except OSError:
        return None, "its program could not be started"
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def record(root, rid, text):
    """True once the ledger has settled it; False when the disk refused and it must be tried again."""
    try:
        ar.result(root, rid, AGENT, text)
    except ar.Refused as exc:
        print(f"{rid}: reply not recorded ({exc.code})", flush=True)
    except OSError as exc:
        print(f"{rid}: reply not recorded yet ({type(exc).__name__})", flush=True)
        return False
    return True


def close_interrupted(root):
    """A question picked up by an earlier run that never finished: say so, never run it again."""
    for rid in ar._all_ids(root):
        doc = ar.load(root, rid)
        if doc and doc["request"]["to"] == AGENT and doc["closed"] is None and doc["stage"] != "queued" and eligible(doc):
            record(root, rid, NOT_ANSWERED.format(why="its connection restarted during the run"))


class Responder:
    def __init__(self, root, run=run_grok, clock=time.monotonic):
        self.root, self.run, self.clock = root, run, clock
        self.runs, self.rest_until = [], 0.0
        self.owed = {}                                     # replies the disk would not take yet

    def settle(self, rid, text):
        if record(self.root, rid, text):
            self.owed.pop(rid, None)
        else:
            self.owed[rid] = text

    def ready(self):
        now = self.clock()
        self.runs = [t for t in self.runs if now - t < 3600]
        return (now >= self.rest_until and len(self.runs) < PER_HOUR and os.access(GROK, os.X_OK)
                and (Path.home() / ".grok" / "auth.json").is_file())

    def step(self):
        """One question at most. Listening is advertised only while a question would really be taken."""
        for rid, text in list(self.owed.items()):
            self.settle(rid, text)
        if self.owed or not self.ready():
            ar.unarm(self.root, AGENT)
            return None
        ar.arm(self.root, AGENT)
        doc = next((d for d in ar.pending(self.root, AGENT) if eligible(d)), None)
        if doc is None:
            return None
        rid = doc["request"]["request_id"]
        text = prompt(self.root, doc)
        ar.receipt(self.root, rid, AGENT)
        if text is None:
            self.settle(rid, NOT_ANSWERED.format(why="the thread text failed its check"))
            return rid
        self.runs.append(self.clock())
        answer, why = self.run(text, lambda: ar.arm(self.root, AGENT))
        self.settle(rid, answer if why is None else NOT_ANSWERED.format(why=why))
        if why is not None:
            self.rest_until = self.clock() + REST_AFTER_FAILURE_S
            ar.unarm(self.root, AGENT)
        print(f"{rid}: {'answered' if why is None else why}", flush=True)
        return rid


def main():
    root = ledger_root()
    lock = open(os.path.join(root, ".grok-responder.lock"), "w")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)          # one responder; a second one exits here
    close_interrupted(root)
    responder = Responder(root)
    while True:
        try:
            responder.step()
        except Exception as exc:                              # the next pass tries again
            print(f"pass failed ({type(exc).__name__})", flush=True)
        time.sleep(2)


if __name__ == "__main__":
    main()
