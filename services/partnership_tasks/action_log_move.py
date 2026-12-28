"""Move Chief of Staff's action rows into the Action Log (specs/action-log.md, step 8). Retired: no step runs it.

The owner decided on 27 December 2026 that both partners start on an empty Action Log and nothing is moved. Switching
the Action Log on, on staging or production, never calls this. It is kept, with its tests, because the store can still
read a moved row (``ActionLog.move_in``) and another installation may one day have rows worth moving.

Reads her list and her reminder file. Writes only through ``ActionLog.move_in``. It never writes to her store, so
her list keeps working, and a rehearsal runs on copies of both.

What is kept as it is: the row's id (``IF-…``), its revision, every receipt id (``rcpt-…``) and every reminder id
(``rem-…``). What gets an id for the first time: each comment and each history entry, once, in the same journal
line as its row. What has no field in the new record (the flag for a three-way discussion, where a title's words
came from, a reminder's message id) is kept whole in ``moved/cos.in_flight/<id>.json`` in the Action Log's folder.

Running it again is safe. A row already moved is skipped. A row whose source changed after its move is reported and
left alone. A run that stops part way leaves whole rows only; the next run moves the rest.

Refuses: a row from another environment; a reminder caught mid-send (run again when it has settled).

Refuses the whole run, before anything is written (``SourceRefused``): a store without its row folder or its journal;
a reminder folder that is missing, has no reminder file or cannot be read; a due-date reminder for a row the store
does not hold (the reminders of another store). A reminder file with nothing in it is a valid source. A caller with
no reminder source says so (``NO_REMINDERS``), and that is refused while any open row has a due date, because her
due-date job would have kept a reminder for it. Her store keeps no list of the reminders it should have, so the one
further check is reported, not refused: ``dated_without_reminder`` names each open, dated row for whose day the
reminder file has no record. The rehearsal command fails on it.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from services.partnership_tasks import action_log as AL

ORIGIN = "cos.in_flight"
WHO = {"robert": AL.OWNER, "cos": "cos", "mc": "mc"}
REMINDER_KEY = "cos-due:"                      # her due-date job's key: cos-due:<item>:<day>:<digest>
REMINDER_STATES = {"pending": "pending", "failed": "pending", "delivered": "sent", "withdrawn": "cancelled",
                   "uncertain": "uncertain"}
OPERATIONS = {"in_flight.open": "open", "in_flight.update": "update", "in_flight.comment": "comment",
              "in_flight.close": "close"}


class NotReady(Exception):
    """The source cannot be moved as it stands. Nothing was written for that row."""


class SourceRefused(Exception):
    """The source as a whole is not what a move may read. Raised before anything is written."""


NO_REMINDERS = object()                        # the caller states there is no reminder source to move


def _utc(text: str) -> str:
    """The same instant in the service's own form. A change of spelling, never of time."""
    when = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return when.astimezone(timezone.utc).isoformat(timespec="seconds")


def _lines(path: Path) -> list:
    if not path.is_file():
        return []
    data = path.read_bytes()
    return [json.loads(raw) for raw in data[:data.rfind(b"\n") + 1].splitlines() if raw.strip()]


def read_source(store: Path | str, reminders: Path | str | None) -> dict:
    """Everything that belongs to each row, by row id: the row, its committed commands, its reminders."""
    store = Path(store)
    if not (store / "in_flight").is_dir():
        raise SourceRefused("store_has_no_row_folder")
    rows = {}
    if any((store / "in_flight").glob("*.json")) and not (store / "journal" / "journal.jsonl").is_file():
        raise SourceRefused("store_has_rows_and_no_journal")
    if reminders is None:
        raise SourceRefused("reminder_source_not_named")     # absent is not "none": say NO_REMINDERS to mean none
    records = []
    if reminders is not NO_REMINDERS:
        file = Path(reminders) / "reminders.json"
        if not Path(reminders).is_dir() or not file.is_file():
            raise SourceRefused("reminder_source_missing")
        try:
            records = json.loads(file.read_text("utf-8"))["reminders"]
            assert isinstance(records, list) and all(isinstance(r, dict) for r in records)
        except (ValueError, KeyError, TypeError, AssertionError):
            raise SourceRefused("reminder_source_unreadable") from None
    for path in sorted((store / "in_flight").glob("*.json")):
        row = json.loads(path.read_text("utf-8"))
        rows[row["item_id"]] = {"row": row, "commands": [], "reminders": []}
    intents = {}
    for line in _lines(store / "journal" / "journal.jsonl"):
        if line.get("t") == "intent":
            intents[line["command_id"]] = line
        elif line.get("t") == "completed":
            intent = intents.get(line["command_id"], {})
            target = intent.get("target") or {}
            if target.get("type") == ORIGIN and target.get("id") in rows:
                rows[target["id"]]["commands"].append({
                    "command_id": line["command_id"], "kind": intent["kind"], "revision": line["revision"],
                    "receipt_id": line["receipt_id"], "payload_digest": line["payload_digest"], "at": line["at"]})
    other, days = 0, {}
    for record in records:
        key = str(record.get("operation_id") or "")
        if not key.startswith(REMINDER_KEY):
            other += 1                         # a reminder the owner asked for in words: not an action, stays hers
            continue
        item, _, rest = key[len(REMINDER_KEY):].partition(":")
        if item not in rows:
            raise SourceRefused("reminders_of_another_store")
        rows[item]["reminders"].append(record)
        days.setdefault(item, set()).add(rest.split(":")[0])
    dated = sorted(item for item, one in rows.items() if one["row"].get("closed_at") is None and one["row"].get("due")
                   and one["row"]["due"] not in days.get(item, ()))
    if reminders is NO_REMINDERS and dated:
        raise SourceRefused("open_dated_rows_need_a_reminder_source")
    for source in rows.values():
        source["commands"].sort(key=lambda c: c["revision"])
    return {"rows": rows, "other_reminders": other, "dated_without_reminder": dated}


def bundle(source: dict, log: AL.ActionLog, *, timezone_name: str) -> dict:
    """One row as the Action Log takes it. Ids for comments and history are made here, once per attempt; they
    count only when their line is committed."""
    row, commands = source["row"], source["commands"]
    if row["environment"] != log.environment:
        raise NotReady("row_from_another_environment")
    item = row["item_id"]
    actors = {c["revision"]: (AL.OWNER if c["command_id"].startswith("cmd-if-") else "cos") for c in commands}
    comment_ops = [c for c in commands if c["kind"] == "in_flight.comment"]
    for command, comment in zip(comment_ops, row["comments"]):        # her comments are only ever added, in order
        actors[command["revision"]] = WHO[comment["author"]]
    if commands and commands[0]["kind"] == "in_flight.open":
        actors[commands[0]["revision"]] = WHO[row["opened_by"]]

    closed = row.get("closed_at") is not None
    outcome = None if not closed else ("done" if row["outcome"] == "done" else "cancelled")
    involved = {row["with"], row["opened_by"], *(c["author"] for c in row["comments"])}
    visible = [AL.OWNER, "cos"] + (["mc"] if "mc" in involved or row.get("guildhall") else [])
    ref = row.get("source")
    source_ref = f"{ref['type']}:{ref['id']}" if isinstance(ref, dict) else None
    action = {
        "schema_version": AL.SCHEMA_VERSION, "id": item, "installation": log.installation,
        "environment": log.environment, "type": "action", "kind": row["kind"], "title": row["title"],
        "status": outcome or row["status"], "priority": row["priority"], "due": row.get("due"),
        "due_timezone": timezone_name if row.get("due") else None, "next_move": WHO[row["with"]], "about_id": None,
        "made_by": WHO[row["opened_by"]], "party": "cos", "visible_to": visible, "accountable": ["cos"],
        "workers": ["cos"] + (["mc"] if row["with"] == "mc" else []), "closers": [AL.OWNER, "cos"],
        "owner_picked": False, "thread_ref": None,
        "source_ref": source_ref if source_ref and AL.SOURCE_REF.fullmatch(source_ref) else None,
        "revision": row["revision"], "created_at": _utc(row["opened_at"]), "updated_at": _utc(row["last_moved_at"]),
        "closed_at": _utc(row["closed_at"]) if closed else None, "outcome": outcome, "moved_from": ORIGIN,
    }
    entries = []
    for comment in row["comments"]:
        entries.append({"record": "comment", "schema_version": AL.SCHEMA_VERSION, "id": AL._new("cmt-"),
                        "action_id": item, "author": WHO[comment["author"]], "at": _utc(comment["at"]),
                        "text": comment["text"]})
    if row.get("close_note"):                  # in the Action Log a closing note is a comment by whoever closed
        closer = next((actors[c["revision"]] for c in commands if c["kind"] == "in_flight.close"), "cos")
        entries.append({"record": "comment", "schema_version": AL.SCHEMA_VERSION, "id": AL._new("cmt-"),
                        "action_id": item, "author": closer, "at": _utc(row["closed_at"]), "text": row["close_note"]})
    for command in commands:
        operation, actor, at = OPERATIONS[command["kind"]], actors[command["revision"]], _utc(command["at"])
        entries.append({"record": "history", "schema_version": AL.SCHEMA_VERSION, "id": AL._new("his-"),
                        "action_id": item, "revision": command["revision"], "operation": operation, "actor": actor,
                        "at": at, "receipt_id": command["receipt_id"], "changes": {}})   # her journal kept no fields
        entries.append({"record": "receipt", "schema_version": AL.SCHEMA_VERSION, "id": command["receipt_id"],
                        "operation_key": "op-" + AL.uuid.uuid5(AL._NAMESPACE, "moved-command\x1f" + command["command_id"]).hex,
                        "request_digest": command["payload_digest"].removeprefix("sha256:"), "action_id": item,
                        "revision": command["revision"], "operation": operation, "actor": actor, "at": at})
    # Her job keeps one reminder per day the row was ever due on. The one for today's due date goes last: the Action
    # Log takes the last one as the row's current reminder.
    current_day = lambda r: r["operation_id"].split(":")[2] == row.get("due")
    for record in sorted(source["reminders"], key=lambda r: (current_day(r), r["created_utc"], r["id"])):
        if record["state"] not in REMINDER_STATES:
            raise NotReady("reminder_mid_send")
        moved_at = record.get("delivered_utc") or record.get("withdrawn_utc") or record.get("last_attempt_utc") \
            or record["created_utc"]
        entries.append({"record": "reminder", "schema_version": AL.SCHEMA_VERSION, "id": record["id"],
                        "action_id": item, "due": record["operation_id"].split(":")[2],
                        "due_timezone": timezone_name, "state": REMINDER_STATES[record["state"]],
                        "notice": None,          # her reminders went out as messages, not as notices to withdraw
                        "created_at": _utc(record["created_utc"]), "updated_at": _utc(moved_at)})
    return {"action": action, "entries": entries, "source": source}


def move(log: AL.ActionLog, store: Path | str, reminders: Path | str | None, *, timezone_name: str = "America/Chicago",
         limit: int | None = None) -> dict:
    """Move every row not yet moved. ``timezone_name`` is the calendar her due dates were kept in.
    ``limit`` stops after that many rows (a rehearsal of an interrupted run)."""
    source = read_source(store, reminders)
    report = {"rows": len(source["rows"]), "moved": 0, "already_moved": 0, "changed_since_move": [], "not_ready": {},
              "other_reminders_left": source["other_reminders"], "dated_without_reminder": source["dated_without_reminder"]}
    for done, (item, one) in enumerate(sorted(source["rows"].items())):
        if limit is not None and done >= limit:
            break
        try:
            result = log.move_in(bundle(one, log, timezone_name=timezone_name))["result"]
        except NotReady as why:
            report["not_ready"][item] = str(why)
            continue
        if result == "changed_since_move":
            report["changed_since_move"].append(item)
        else:
            report[result] += 1
    return report


def compare(log: AL.ActionLog, store: Path | str, reminders: Path | str | None) -> dict:
    """Her list against the Action Log, row by row: every id, revision, receipt, comment, closure, due date and
    reminder. ``differences`` is empty when nothing was lost or changed."""
    source, differences = read_source(store, reminders), []
    counts = {"rows": 0, "comments": 0, "receipts": 0, "reminders": 0, "reminders_sent": 0, "reminders_pending": 0}

    def check(item, what, old, new):
        if old != new:
            differences.append({"id": item, "what": what, "was": old, "is": new})
    for item, one in sorted(source["rows"].items()):
        row, commands = one["row"], one["commands"]
        try:
            got = log.read(AL.OWNER, "get", {"id": item})
        except AL.Refused:
            differences.append({"id": item, "what": "row", "was": "present", "is": "missing"})
            continue
        action, counts["rows"] = got["action"], counts["rows"] + 1
        closed = row.get("closed_at") is not None
        outcome = None if not closed else ("done" if row["outcome"] == "done" else "cancelled")
        for name, old in (("revision", row["revision"]), ("title", row["title"]), ("kind", row["kind"]),
                          ("priority", row["priority"]), ("due", row.get("due")), ("status", outcome or row["status"]),
                          ("outcome", outcome), ("closed_at", _utc(row["closed_at"]) if closed else None),
                          ("created_at", _utc(row["opened_at"])), ("next_move", WHO[row["with"]]),
                          ("made_by", WHO[row["opened_by"]])):
            check(item, name, old, action[name])
        old_comments = [(WHO[c["author"]], _utc(c["at"]), c["text"]) for c in row["comments"]]
        if row.get("close_note"):
            old_comments.append((None, _utc(row["closed_at"]), row["close_note"]))
        new_comments = [(c["author"], c["at"], c["text"]) for c in got["comments"]]
        check(item, "comments", [c[1:] for c in old_comments], [c[1:] for c in new_comments])
        check(item, "comment authors", [c[0] for c in old_comments if c[0]], [c[0] for c in new_comments][:len(row["comments"])])
        check(item, "comment ids are distinct", len(new_comments), len({c["id"] for c in got["comments"]}))
        counts["comments"] += len(new_comments)
        history = [h for h in got["history"] if h["operation"] != "move"]
        check(item, "history", [(c["revision"], OPERATIONS[c["kind"]], c["receipt_id"]) for c in commands],
              [(h["revision"], h["operation"], h["receipt_id"]) for h in history[:len(commands)]])
        check(item, "one move entry", 1, sum(h["operation"] == "move" for h in got["history"]))
        receipts = {r["id"]: r for r in log._operations.values() if r["action_id"] == item}
        check(item, "receipts", sorted(c["receipt_id"] for c in commands),
              sorted(r for r in receipts if r.startswith("rcpt-")))
        counts["receipts"] += len(commands)
        old_reminders = {r["id"]: (r["operation_id"].split(":")[2], REMINDER_STATES.get(r["state"])) for r in one["reminders"]}
        new_reminders = {r["id"]: (r["due"], r["state"]) for r in log._reminders.values()
                         if r["action_id"] == item and r["id"] in old_reminders}
        check(item, "reminders", old_reminders, new_reminders)
        counts["reminders"] += len(old_reminders)
        counts["reminders_sent"] += sum(state == "sent" for _, state in new_reminders.values())
        counts["reminders_pending"] += sum(state == "pending" for _, state in new_reminders.values())
        kept = AL.files.read_doc(log.root / "moved" / ORIGIN / (item + ".json"))
        check(item, "the original is kept whole", one, kept)
    delivered = sum(r["state"] == "delivered" for one in source["rows"].values() for r in one["reminders"])
    check("all", "reminders delivered before and marked sent after", delivered, counts["reminders_sent"])
    return {"differences": differences, "counts": counts}


def main(argv=None) -> int:
    """A rehearsal on copies: ``--store`` and ``--reminders`` are copies of her folders, ``--to`` an Action Log
    folder made for the rehearsal. Prints counts and differences; exits 1 if anything differs or is not ready."""
    import argparse
    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument("--store", required=True)
    parser.add_argument("--reminders", help="her reminder folder; required unless --no-reminders")
    parser.add_argument("--no-reminders", action="store_true", help="state that she has no reminder source")
    parser.add_argument("--to", required=True)
    parser.add_argument("--environment", required=True, choices=("dev", "staging"))
    parser.add_argument("--installation", required=True)
    parser.add_argument("--timezone", default="America/Chicago")
    args = parser.parse_args(argv)
    clock = lambda: datetime.now(timezone.utc).isoformat(timespec="seconds")
    log = AL.ActionLog(args.to, environment=args.environment, installation=args.installation, clock=clock,
                       due_timezone=args.timezone)
    if bool(args.reminders) == args.no_reminders:
        parser.error("give --reminders FOLDER, or --no-reminders, one of them")
    reminders = NO_REMINDERS if args.no_reminders else args.reminders
    try:
        report = move(log, args.store, reminders, timezone_name=args.timezone)
        result = compare(log, args.store, reminders)
    except SourceRefused as why:
        print(json.dumps({"refused": str(why), "written": 0}))
        return 2
    ids_only = [{"id": d["id"], "what": d["what"]} for d in result["differences"]]      # never a title on the screen
    print(json.dumps({"move": report, "counts": result["counts"], "differences": ids_only}, indent=1))
    return 1 if ids_only or report["not_ready"] or report["changed_since_move"] or report["dated_without_reminder"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
