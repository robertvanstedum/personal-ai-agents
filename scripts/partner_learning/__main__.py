"""Run a local partner exercise. See specs/partner-learning-p2.md, specs/partner-corrections-p2.md,
specs/partner-tutor-p2.md, specs/partner-transfer-p2.md, specs/partner-competence-p2.md and specs/partner-recovery-p2.md.
Decision comparison follows specs/partner-decision-trace-p2.md.
"""
import argparse
import json
import os
from pathlib import Path
import stat
import tempfile
import sqlite3
import fcntl
from datetime import datetime, timezone

from . import competence, corrections, effort, recovery, replica, returns, trace, tutor, transfer
from .opening import opening
from . import work_review, periods
from .continuity import comparison, form, validate
from .assessment import ROLES, PHASES, template, required, assess, report, policy
from .history import digest, encode, instant, inventory, reconcile, catalogue


def read(path):
    """Read a single regular local file, refusing symlinks and incomplete input."""
    if path.is_symlink() or not path.is_file():
        raise ValueError("expected a regular file")
    return path.read_bytes()


def load(path):
    """Parse JSON without inferring permissions or defaults."""
    return json.loads(read(path))


def save(path, value):
    """Publish a complete new file without replacing a prior record."""
    data = value.encode() if isinstance(value, str) else encode(value) + b"\n"
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        temp.write(data)
        temp.flush()
        os.fsync(temp.fileno())
    try:
        os.link(temp.name, path)
    finally:
        Path(temp.name).unlink()


def private(folder):
    """Restrict run data to an owner-only folder outside source repositories."""
    folder = folder.resolve()
    if any((p / ".git").exists() for p in (folder, *folder.parents)):
        raise ValueError("use a private folder outside repositories")
    info = folder.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("run directory must be owner-only")
    return folder


def initialize(folder, edition):
    """Freeze one approved teaching package. Only the two separated learner sheets are released."""
    parent = private(folder.parent)
    if folder.name in ("", ".", ".."):
        raise ValueError("invalid run name")
    material = {key: required(read(edition / name).decode()) for key, name in
                (("MC","MC/lesson.md"), ("CoS","CoS/lesson.md"), ("guide","tutor/guide.md"), ("book","book.md"))}
    metadata = load(edition / "edition.json")
    if metadata["uses"] != ["teach", "practice"] or metadata["hashes"] != {
            k: digest(v.encode()) for k, v in material.items()}:
        raise ValueError("unapproved use or changed edition")
    policy(metadata)
    required(metadata["family"])
    required(metadata["version"])
    root = parent / folder.name
    root.mkdir(mode=0o700)
    save(root / "edition.json", metadata)
    for role in ROLES:
        save(root / f"{role}.md", material[role])
    save(root / "answer-template.json", {k:"" for k in ("session","at","source","runtime","context","response")})


def verify_coaching(root, stamp):
    """Require the original first reviews, coaching time and all teaching files to agree."""
    receipt = load(root / "coaching.json")
    feedback = teaching_inputs(root)
    if receipt["reviews"] != feedback or stamp <= instant(receipt["at"]):
        raise ValueError("follow-up must follow verified coaching")
    check_teaching_files(root, receipt)


def check_teaching_files(root, receipt):
    """Check role feedback and source files before interpreting any coached answer."""
    for name, expected in receipt["files"].items():
        if name not in ("MC-feedback.md", "CoS-feedback.md", "coaching.md"):
            raise ValueError("unexpected teaching material")
        if digest(read(root / name)) != expected:
            raise ValueError("coaching changed")
    if set(receipt["files"]) != {"MC-feedback.md", "CoS-feedback.md", "coaching.md"}:
        raise ValueError("incomplete receipt")
    for role in ROLES:
        first = load(root / f"{role}-first.json")
        if instant(first["at"]) >= instant(receipt["at"]):
            raise ValueError("first advice must precede coaching")


def comparison_rows(root):
    """Recheck teaching evidence for every reviewed follow-up before comparing or accepting a form."""
    rows = results(root)
    for a, _, _ in rows:
        if a["phase"] in ("coached", "retest"):
            verify_coaching(root, instant(a["at"]))
            if a["phase"] == "retest" and not any(
                    prior["role"] == a["role"] and prior["phase"] == "coached" for prior, _, _ in rows):
                raise ValueError("missing coached review")
    return rows


def answer(root, role, phase, data, *, quiz=False):
    """Keep the first submission per partner and phase. Reject reuse of a session for a fresh test."""
    if role not in ROLES or phase not in PHASES:
        raise ValueError("invalid role or phase")
    meta = load(root / "edition.json")
    if digest(read(root / f"{role}.md")) != meta["hashes"][role]:
        raise ValueError("learner sheet changed")
    if set(data) != {"session","at","source","runtime","context","response"}:
        raise ValueError("unexpected response fields")
    for value in data.values():
        required(value)
    stamp = instant(data["at"])
    if stamp > datetime.now(timezone.utc):
        raise ValueError("invalid role, phase or submission time")
    # A different role must never see the first answer in the same conversation.
    for other in ROLES:
        for stage in PHASES:
            path = root / f"{other}-{stage}.json"
            if not path.exists():
                continue
            previous = load(path)
            if (other, stage) == (role, phase):
                raise FileExistsError("submission already recorded")
            if phase == "historical" and stage != "historical":
                raise ValueError("record historical material before practice")
            if previous["session"].strip() == data["session"].strip():
                if not (role == other and phase == "coached" and stage == "first"):
                    raise ValueError("independent session required")
    if phase in ("coached", "retest"):
        verify_coaching(root, stamp)
        if phase == "retest":
            prior = load(root / f"{role}-coached.json")
            if stamp <= instant(prior["at"]) or not (root / f"{role}-coached.review.json").exists():
                raise ValueError("review a coached answer before a fresh retest")
    record = dict(data, **policy(meta), role=role, phase=phase, edition=digest(encode(meta)))
    if quiz:
        if phase != "coached" or tutor_status(root)["roles"][role] != "quiz answer needed":
            raise ValueError("unexpected quiz submission")
        record["quiz"] = quiz_binding(root, role, stamp, tutor_inputs(root)[role])
    elif phase == "coached" and (root / f"{role}-quiz.json").exists():
        raise ValueError("use quiz-answer")
    stem = f"{role}-{phase}"
    save(root / (stem + ".json"), record)
    save(root / (stem + ".form.json"), dict(template(record), response_sha256=digest(encode(record))))


def bound_record(root, role, phase):
    """Verify the declared scoring policy and original learner material at each use."""
    meta = load(root / "edition.json")
    record = load(root / f"{role}-{phase}.json")
    if ((record["role"], record["phase"], record["edition"]) != (role, phase, digest(encode(meta)))
            or policy(record) != policy(meta) or digest(read(root / f"{role}.md")) != meta["hashes"][role]):
        raise ValueError("wrong role, phase or edition")
    if phase == "coached" and ("quiz" in record or (root / f"{role}-quiz.json").exists()):
        check_quiz(root, role, record)
    return record


def mark(root, role, phase, review):
    """Retain a validated independent review linked to one submitted response."""
    if role not in ROLES or phase not in PHASES:
        raise ValueError("invalid role or phase")
    stem = f"{role}-{phase}"
    record = bound_record(root, role, phase)
    assess(review, record)
    save(root / (stem + ".review.json"), review)


def results(root):
    """Recheck the edition and all answer bindings before reporting or teaching."""
    rows = []
    for phase in PHASES:
        for role in ROLES:
            stem = f"{role}-{phase}"
            path = root / (stem + ".review.json")
            if path.exists():
                review, record = load(path), bound_record(root, role, phase)
                rows.append((record, review, assess(review, record)))
    return rows


def teaching_inputs(root):
    """Require both reviewed first answers and return the exact reviews used for coaching."""
    rows = [(a, r) for a, r, _ in first_reviews(root).values()]
    if len(rows) != 2 or len({a["session"].strip() for a, _ in rows}) != 2:
        raise ValueError("two independent first reviews required")
    return {a["role"]: digest(encode(r)) for a, r in rows}


def coach(root, edition):
    """Create private tutor notes, isolated role feedback and a dated receipt after both reviews."""
    reviews = teaching_inputs(root)
    for a, review, result in results(root):
        # Mixed feedback can be usable even without a score. A separate unobserved finding still holds the lesson.
        if a["phase"] == "first" and policy(a) and tutor.lesson_state(review, result) != "ready":
            raise ValueError("resolve evidence or critical findings before coaching")
    hashes = load(root / "edition.json")["hashes"]
    parts = []
    for key, name in (("book","book.md"), ("guide","tutor/guide.md")):
        data = read(edition / name)
        if digest(data) != hashes[key]:
            raise ValueError("teaching source changed")
        parts.append(data.decode())
    files = {"coaching.md": "\n\n".join(parts)}
    for a, _, result in results(root):
        if a["phase"] != "first":
            continue
        role = a["role"]
        if digest(read(root / f"{role}.md")) != hashes[role]:
            raise ValueError("learner sheet changed")
        advice = list(result["coaching"])
        if result["critical"]:
            advice.insert(0, "Review the critical finding with the tutor before continuing.")
        advice.append("Which evidence would change your view? Revise your advice in your own words.")
        files[f"{role}-feedback.md"] = f"# {role} · Practice feedback\n\n" + "\n\n".join(advice)
    for name, text in files.items():
        save(root / name, text)
    save(root / "coaching.json", {"at": datetime.now(timezone.utc).isoformat(), "reviews": reviews,
                                  "files": {name: digest(text.encode()) for name, text in files.items()}})


def first_reviews(root):
    """Validate only first reviews so rechecking a coached answer never depends on itself."""
    rows = {}
    for role in ROLES:
        path = root / f"{role}-first.review.json"
        if path.exists():
            original = bound_record(root, role, "first")
            review = load(path)
            rows[role] = (original, review, assess(review, original))
    return rows


def tutor_inputs(root):
    """Check the edition and both first attempts without exposing source material."""
    meta = load(root / "edition.json")
    tutor.eligible(meta)
    for role in ROLES:
        if digest(read(root / f"{role}.md")) != meta["hashes"][role]:
            raise ValueError("changed sheet")
    return first_reviews(root)


def tutor_status(root):
    """Describe the next human step for each learner. No answers, notes or coaching are printed."""
    first = tutor_inputs(root)
    states = {}
    for role in ROLES:
        if role not in first:
            pending = (root / f"{role}-first.json").exists()
            states[role] = "independent review needed" if pending else "first answer needed"
        else:
            states[role] = tutor.lesson_state(*first[role][1:])
    if any(v != "ready" for v in states.values()):
        return dict(teaching="hold", roles=states)
    teaching_inputs(root)
    if not (root / "coaching.json").exists():
        return dict(teaching="coach both partners", roles=states)
    now = datetime.now(timezone.utc)
    verify_coaching(root, now)
    for role in ROLES:
        if (root / f"{role}-coached.json").exists():
            record = bound_record(root, role, "coached")
            if not record.get("quiz"):
                states[role] = "existing coached answer outside quiz"
            elif (root / f"{role}-coached.review.json").exists():
                assess(load(root / f"{role}-coached.review.json"), record)
                states[role] = "reviewed quiz"
            else:
                states[role] = "independent quiz review needed"
        elif (root / f"{role}-quiz.json").exists():
            quiz_binding(root, role, now, first[role])
            states[role] = "quiz answer needed"
        else:
            states[role] = "prepare quiz"
    return dict(teaching="coaching prepared", roles=states)


def tutor_lesson(root, role, review):
    """Use only the verified Book prefix of the tutor pack. Do not parse the guide as Book material."""
    hashes = load(root / "edition.json")["hashes"]
    contents = read(root / "coaching.md")
    # The pack joins the two source files with a blank line. Only a matching pair can define that boundary.
    import hashlib
    current = hashlib.sha256()
    start = 0
    while (split := contents.find(b"\n\n", start)) >= 0:
        current.update(contents[start:split])
        if current.hexdigest() == hashes["book"] and digest(contents[split+2:]) == hashes["guide"]:
            return tutor.lesson(role, review, contents[:split].decode())
        current.update(contents[split:split+1])
        start = split + 1
    raise ValueError("teaching sources differ")


def quiz_binding(root, role, at, first):
    """Tie the learner prompt to this run's coaching, first review and time."""
    prompt = read(root / f"{role}-quiz.md")
    receipt = load(root / f"{role}-quiz.json")
    notes = read(root / f"{role}-tutor.md")
    if notes != tutor_lesson(root, role, first[1]).encode():
        raise ValueError("changed tutor guide")
    created = instant(receipt["at"])
    if (prompt != tutor.question(role, *first[:2]).encode() or
            receipt != dict(at=receipt["at"], role=role, question=digest(prompt), lesson=digest(notes),
                            coaching=digest(read(root / "coaching.json"))) or
            not instant(load(root / "coaching.json")["at"]) < created < at):
        raise ValueError("incorrect quiz binding")
    return digest(encode(receipt))


def prepare_quiz(root, role):
    """Create one role's question and operator form after both first reviews and verified coaching."""
    if tutor_status(root)["roles"][role] != "prepare quiz":
        raise ValueError("not ready for quiz")
    first = tutor_inputs(root)[role]
    prompt = tutor.question(role, *first[:2])
    notes = tutor_lesson(root, role, first[1])
    receipt = dict(at=datetime.now(timezone.utc).isoformat(), role=role, lesson=digest(notes.encode()),
                   question=digest(prompt.encode()), coaching=digest(read(root / "coaching.json")))
    data = dict.fromkeys(tutor.ANSWER_FIELDS, "")
    data["quiz_sha256"] = digest(encode(receipt))
    for name in ("tutor.md", "quiz.md", "quiz-answer.form.json", "quiz.json"):
        path = root / f"{role}-{name}"
        if path.exists() or path.is_symlink():
            raise FileExistsError("quiz already prepared")
    save(root / f"{role}-tutor.md", notes)
    save(root / f"{role}-quiz.md", prompt)
    save(root / f"{role}-quiz-answer.form.json", data)
    save(root / f"{role}-quiz.json", receipt)


def check_quiz(root, role, record):
    """Recheck the first reviews and receipt without recursively loading the coached review."""
    first = tutor_inputs(root)
    verify_coaching(root, instant(record["at"]))
    if any(tutor.lesson_state(r, result) != "ready" for _, r, result in first.values()):
        raise ValueError("review held")
    if record.get("quiz") != quiz_binding(root, role, instant(record["at"]), first[role]):
        raise ValueError("wrong quiz for coached answer")


def main():
    """Run one explicit local operation. No background work or external delivery."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path, help="shelf for recovery-check, new private run for init, existing run otherwise")
    subs = parser.add_subparsers(dest="command", required=True)
    for name in ("init","coach"):
        subs.add_parser(name).add_argument("edition", type=Path)
    for name in ("answer","mark"):
        sub = subs.add_parser(name)
        sub.add_argument("role", choices=ROLES)
        sub.add_argument("phase", choices=PHASES)
        sub.add_argument("input", type=Path)
    sub = subs.add_parser("catalogue")
    sub.add_argument("library", type=Path)
    sub.add_argument("selection", type=Path)
    sub = subs.add_parser("recovery-check", help="Use the shelf as the first argument. Print aggregate counts only.")
    sub.add_argument("index", type=Path)
    sub.add_argument("--restored", type=Path)
    sub = subs.add_parser("inventory")
    sub.add_argument("catalogue", type=Path)
    sub.add_argument("index", type=Path)
    sub = subs.add_parser("opening")
    sub.add_argument("role", choices=ROLES)
    sub.add_argument("cutoff")
    sub.add_argument("--source", type=Path)
    sub.add_argument("--include-reply", action="store_true")
    sub.add_argument("reference", type=Path)
    sub.add_argument("edition", type=Path)
    sub = subs.add_parser("owner-effort", help="Compare authorised production days with matching decision mix")
    sub.add_argument("input", type=Path)
    sub.add_argument("--permitted", action="store_true", required=True)
    subs.add_parser("replica-inventory", help="Check pinned roles and code for local installation assumptions")
    sub = subs.add_parser("answer-evidence", help="Check already captured returns and their sources privately")
    sub.add_argument("input", type=Path)
    sub.add_argument("--permitted", action="store_true", required=True,
                     help="Confirm current permission to compare all selected records and recipients")
    for name in ("work-review", "compare-periods", "recovery-inventory"):
        sub = subs.add_parser(name, help="Review permitted records privately without taking action")
        if name == "work-review":
            sub.add_argument("role", choices=ROLES)
        sub.add_argument("input", type=Path)
        sub.add_argument("--permitted", action="store_true", required=True,
                         help="Confirm current permission for all selected records and readers")
    sub = subs.add_parser("decision-trace")
    sub.add_argument("role", choices=ROLES)
    sub.add_argument("decision_id")
    sub.add_argument("decision_time")
    sub.add_argument("review_time")
    sub.add_argument("events", type=Path)
    sub.add_argument("--permitted", action="store_true", required=True,
                     help="Confirm current permission to assess the selected work records for this reader")
    sub = subs.add_parser("reconcile")
    sub.add_argument("role", choices=ROLES)
    sub.add_argument("cutoff")
    sub.add_argument("events", type=Path)
    for name in ("correction-form", "correction-review"):
        sub = subs.add_parser(name, help="Review one permitted correction offline without changing guidance")
        sub.add_argument("role", choices=ROLES)
        sub.add_argument("--permitted", action="store_true", required=True,
                         help="Confirm current permission to assess these records for the same owner and context")
    for name in ("tutor-status", "quiz", "quiz-answer", "quiz-report"):
        sub = subs.add_parser(name, help="Private human-run onboarding using one existing exercise")
        if name != "tutor-status":
            sub.add_argument("role", choices=ROLES)
        if name == "quiz-answer":
            sub.add_argument("input", type=Path)
        sub.add_argument("--permitted", action="store_true", required=True,
                         help="Confirm current permission for this private exercise")
    for name in ("transfer-form", "transfer-mark", "transfer-report"):
        sub = subs.add_parser(name, help="Compare first replies on different authorised work after coaching")
        sub.add_argument("role", choices=ROLES)
        if name != "transfer-report":
            sub.add_argument("condition", choices=transfer.CONDITIONS)
        if name == "transfer-mark":
            sub.add_argument("input", type=Path)
        sub.add_argument("--permitted", action="store_true", required=True,
                         help="Confirm access and assessment permission for the exercise and new work")
    for name in ("competence-form", "competence-current", "quality-report"):
        sub = subs.add_parser(name, help="Check continuing competence privately. Creates no qualification or permission")
        sub.add_argument("role", choices=ROLES)
        if name != "competence-form":
            sub.add_argument("observation", type=Path)
        if name == "quality-report":
            sub.add_argument("current", type=Path)
        sub.add_argument("--permitted", action="store_true", required=True,
                         help="Confirm ongoing permission to assess every source in this review")
    subs.add_parser("report")
    subs.add_parser("compare")
    for name in ("conditions-form", "conditions"):
        sub = subs.add_parser(name)
        sub.add_argument("role", choices=ROLES)
        if name == "conditions":
            sub.add_argument("input", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    if args.command == "init":
        initialize(args.run, args.edition)
        return
    if args.command == "recovery-check":
        print(json.dumps(recovery.check(args.run, args.index, args.restored), indent=2))
        return
    root = private(args.run)
    if args.command in ("correction-form", "correction-review"):
        # These reports need no practice state or lock. A new file is published without overwriting earlier work.
        capture = read(root / "correction.json")
        path = root / "later.json"
        later = read(path) if path.exists() or path.is_symlink() else None
        if args.command == "correction-form":
            save(root / "review.json", corrections.form(args.role, capture, later))
        else:
            report_text = corrections.review(args.role, capture, later, read(root / "review.json"))
            save(root / "finding.txt", report_text)
        return
    if args.command == "tutor-status":
        print(json.dumps(tutor_status(root)))
        return
    # Serialize admission checks across simultaneous CLI submissions on this Mac.
    with (root / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        _run(root, args)


def transfer_step(root, args, stamp):
    """Recheck practice and current private exports for each transfer operation. See specs/partner-transfer-p2.md."""
    tutor.eligible(load(root / "edition.json"))
    rows = comparison_rows(root)
    role = args.role
    entries = {}
    for condition in transfer.CONDITIONS:
        stem = f"{role}-transfer-{condition}"
        path = root / f"{stem}.review.json"
        selected = condition == getattr(args, "condition", None)
        if selected or path.exists() or path.is_symlink():
            evidence = transfer.observation(rows, role, condition, read(root / f"{stem}.json"))
            if selected and args.command == "transfer-form":
                save(root / f"{stem}.form.json", transfer.form(evidence))
                return
            if selected:
                review = load(args.input)
                destination = path
            else:
                review = load(path)
            entries[condition] = evidence, review
    if args.command in ("competence-form", "competence-current", "quality-report"):
        meta = load(root / "edition.json")
        expected = competence.form(role, meta, rows, entries)
        if args.command == "competence-form":
            save(root / f"{role}-observation-{stamp}.form.json", expected)
            return
        observation = load(args.observation)
        if observation["role"] != role or observation["evidence"] != expected["evidence"]:
            raise ValueError("changed observation evidence")
        if args.command == "competence-current":
            save(root / f"{role}-current-{stamp}.form.json", competence.current_form(observation))
            return
        current = load(args.current)
        status = competence.check(role, meta, rows, entries, observation, current)
        internal, draft = competence.quality(role, rows, entries, observation, current, status)
        save(root / f"{role}-quality-{stamp}.md", internal)
        save(root / f"quality-disclosure-review-{stamp}.md", draft)
        return
    text = transfer.report(rows, role, entries)
    if args.command == "transfer-mark":
        save(destination, review)
    else:
        save(root / f"{role}-transfer-report-{stamp}.md", text)


def _run(root, args):
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    if args.command.startswith(("transfer-", "competence-")) or args.command == "quality-report":
        transfer_step(root, args, stamp)
    elif args.command == "quiz":
        prepare_quiz(root, args.role)
    elif args.command == "quiz-answer":
        receipt = encode(load(root / f"{args.role}-quiz.json"))
        answer(root, args.role, "coached", tutor.submission(load(args.input), receipt), quiz=True)
    elif args.command == "quiz-report":
        if tutor_status(root)["roles"][args.role] != "reviewed quiz":
            raise ValueError("independent quiz review needed")
        save(root / f"{args.role}-quiz-report-{stamp}.md", tutor.progress(args.role, comparison_rows(root)))
    elif args.command in ("answer", "mark"):
        operation = answer if args.command == "answer" else mark
        operation(root, args.role, args.phase, load(args.input))
    elif args.command == "coach":
        coach(root, args.edition)
    elif args.command == "catalogue":
        snapshot = catalogue(args.library, load(args.selection))
        save(root / f"catalogue-{stamp}.json", snapshot)
        if any(r["state"] != "matched" for r in snapshot["sources"].values()):
            raise ValueError("catalogue needs review")
    elif args.command == "inventory":
        snapshot, text = inventory(args.catalogue, args.index)
        save(root / f"inventory-{stamp}.json", snapshot)
        save(root / f"inventory-{stamp}.md", text)
    elif args.command == "opening":
        meta = load(root / "edition.json")
        sheet = read(root / f"{args.role}.md")
        if meta["uses"] != ["teach", "practice"] or digest(sheet) != meta["hashes"][args.role]:
            raise ValueError("check exercise use and learner sheet")
        reference = load(args.reference)[args.role]
        view = opening(read(args.edition), args.role, reference, sheet, args.cutoff,
                       include_reply=args.include_reply, source=read(args.source) if args.source else None)
        save(root / f"opening-{args.role}-{stamp}.json", view)
    elif args.command in ("owner-effort", "replica-inventory"):
        data, summary = effort.review(read(args.input)) if args.command == "owner-effort" else replica.inspect()
        save(root / f"{args.command}-{stamp}.json", data)
        save(root / f"{args.command}-{stamp}.md", summary)
    elif args.command == "answer-evidence":
        data, summary = returns.review(read(args.input))
        save(root / f"returns-{stamp}.json", data)
        save(root / f"returns-{stamp}.md", summary)
    elif args.command in ("work-review", "compare-periods", "recovery-inventory"):
        raw = read(args.input)
        if args.command == "work-review":
            data, summary = work_review.review(raw, args.role)
        elif args.command == "compare-periods":
            data, summary = periods.compare(raw)
        else:
            data, summary = periods.isolation(raw)
        save(root / f"{args.command}-{stamp}.json", data)
        save(root / f"{args.command}-{stamp}.md", summary)
    elif args.command == "decision-trace":
        data, summary = trace.compare(load(args.events), args.role, args.decision_id,
                                      args.decision_time, args.review_time)
        save(root / f"trace-{args.role}-{stamp}.json", data)
        save(root / f"trace-{args.role}-{stamp}.md", summary)
    elif args.command == "reconcile":
        evidence = read(args.events)
        view = reconcile(json.loads(evidence), args.role, args.cutoff)
        save(root / f"view-{args.role}-{stamp}.json", dict(view, view_sha256=digest(encode(view))))
    elif args.command == "conditions-form":
        save(root / f"{args.role}-conditions-{stamp}.form.json", form(comparison_rows(root), args.role))
    elif args.command == "conditions":
        data = load(args.input)
        validate(comparison_rows(root), args.role, data)
        save(root / f"{args.role}-conditions.json", data)
    elif args.command == "compare":
        observed = {}
        for role in ROLES:
            path = root / f"{role}-conditions.json"
            if path.exists():
                observed[role] = load(path)
        save(root / f"comparison-{stamp}.md", comparison(comparison_rows(root), observed))
    elif args.command == "report":
        rows = results(root)
        save(root / f"internal-{stamp}.md", report(rows))
        save(root / f"disclosure-review-{stamp}.md", report(rows, public=True))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, TypeError, sqlite3.Error, AttributeError, RecursionError, OverflowError) as error:
        raise SystemExit(f"Could not complete operation ({type(error).__name__}). Check the inputs, phase and existing files.") from None
