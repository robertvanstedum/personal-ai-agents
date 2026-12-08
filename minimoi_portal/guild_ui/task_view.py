"""Owner task view; reads the same scoped service as the existing owner actions.

No new writer or authority path. Mutations remain tasks_owner_api's signed,
digest-bound commands. A recovery link resumes only after a fresh owner click.
"""
import requests
from flask import jsonify, render_template, request

from . import owner_page, cfg
from . import tasks_owner_api as actions
from .security import json_error
from services.partnership_tasks.client import TaskServiceUnavailable

OPEN_TASK = {"submitted", "working", "waiting"}


@owner_page
def page():
    from .pages import _context
    context = _context("tasks", "Build", "Tracked work", page_open=True)
    user = cfg()["current_user"]() or {}
    context["page_json"]["task_owner"] = str(user.get("auth_id") or user.get("username") or "")
    return render_template("guild_floor/tasks.html", **context)


def overview():
    client = actions._client()
    if client is None:
        return json_error("unavailable", "Task tracking is not connected here yet.", 409)
    try:
        proposals = client.pending()
        open_rows = client.open_work()
        rows = []
        for row in open_rows[:20]:
            record = client.get(row["type"], row["id"])
            if record is None:
                return json_error("unconfirmed", "A listed item could not be read. Refresh before acting.", 503)
            if record.get("state") not in {"task": OPEN_TASK,
                                                "request": {"recorded", "active"}}.get(row["type"], set()):
                continue
            rows.append({**row, "state": record.get("state"), "outcome": record.get("outcome") or (record.get("intent") or {}).get("text", ""),
                         "lead": record.get("lead"), "holder": record.get("holder"), "done_when": record.get("done_when"),
                         "created_at": record.get("created_at"), "updated_at": record.get("updated_at")})
        return jsonify(proposals=proposals, work=rows, more=len(open_rows) > 20, total=len(open_rows))
    except TaskServiceUnavailable:
        return json_error("unavailable", "The task service could not confirm the current state. Try Refresh.", 503)


def _cancels(client, task_id):
    """What Cancel on this task would stop: the owner's cancel applies to the request, so on a step it ends the main task and
    every open step of it (service.k_correction_apply). None when it cannot be read; the page then says it in general words."""
    try:
        main = next((r for r in client.find_work(task_id).get("work") or [] if r.get("type") == "task"), None)
        if main is None:
            return None
        steps = [{"task_id": s["task_id"], "title": s["title"]} for s in main.get("steps", []) if s["state"] in OPEN_TASK]
        if main.get("earlier_steps"):                    # that read shows the last few steps only: find the older open ones
            shown = {main["id"], *(s["task_id"] for s in main["steps"])}
            older = [client.get("task", r["id"]) for r in client.open_work() if r["type"] == "task" and r["id"] not in shown]
            steps = [{"task_id": t["task_id"], "title": t["outcome"]} for t in sorted(filter(None, older), key=lambda t: t["created_at"])
                     if t["parent_ref"] == main["id"] and t["state"] in OPEN_TASK] + steps
        return {"task_id": main["id"], "title": main["title"], "open_steps": steps}
    except (TaskServiceUnavailable, requests.RequestException, ValueError):
        return None


def item(task_id):
    if not actions._TID.fullmatch(task_id):
        return json_error("invalid", "Choose a tracked task.", 422)
    client = actions._client()
    if client is None:
        return json_error("unavailable", "Task tracking is not connected here yet.", 409)
    try:
        task = client.get("task", task_id)
        if task is None:
            return json_error("not_found", "That task is not available to you.", 404)
        return jsonify(task=task, cancels=_cancels(client, task_id) if task.get("state") in OPEN_TASK else None)
    except TaskServiceUnavailable:
        return json_error("unavailable", "The task could not be read. Refresh before acting.", 503)


def recover():
    iid, digest = request.args.get("interpretation_id", ""), request.args.get("proposal_digest", "")
    if not actions._IID.fullmatch(iid) or not actions._DIGEST.fullmatch(digest):
        return json_error("invalid", "The confirmation link is incomplete.", 422)
    client = actions._client()
    if client is None:
        return json_error("unavailable", "Task tracking is not connected here yet.", 409)
    try:
        proposal, refusal = actions._proposal(client, iid, digest)
        return refusal if refusal is not None else jsonify(proposal=proposal)
    except TaskServiceUnavailable:
        return json_error("unavailable", "Confirmation status is unavailable. Nothing was retried.", 503)


RULES = [("/tasks/view", "api_tasks_view", overview, ["GET"]),
         ("/tasks/item/<task_id>", "api_tasks_item", item, ["GET"]),
         ("/tasks/recover", "api_tasks_recover", recover, ["GET"])]
