"""Synthetic, offline demonstration. Never open an existing worker database."""
import hashlib
from pathlib import Path
from .evidence import digest
from .service import PartnerWork


def _fixture():
    docs, claims = [], []
    for aid, revision, text, value in (
        ("transcript", 1, "Owner requests a staging review.", "staging review"),
        ("release", 1, "Yesterday's Dev base was 654f5e5d.", "654f5e5d"),
        ("receipt", 2, "Dev overlay a10e4416 was verified at 01:56 UTC.", "a10e4416"),
        ("memo", 1, "Dev overlay deadbeef was verified.", "deadbeef"),
    ):
        data = text.encode("utf-8")
        docs.append(dict(id=aid, revision=revision, text=text, sha256=hashlib.sha256(data).hexdigest(),
                         bytes=len(data)))
        claims.append(dict(id="c-"+aid, subject="overlay" if aid in ("receipt", "memo") else aid,
                           artifact_id=aid, revision=revision, quote=text, value=value))
    return docs, claims


def drill(path):
    """Run only on a fresh absolute path within a trusted, private directory."""
    path = Path(path)
    if path.exists() or not path.is_absolute():
        raise ValueError("Use a new absolute database path")
    now = [1800000000]
    def clock():
        return now[0]

    db = PartnerWork(path, clock=clock)
    docs, claims = _fixture()
    tasks = [dict(id="technical", actor="py-integrity", grant="K-tech",
                  claim_ids=["c-transcript", "c-release", "c-receipt"], cost_micros=20),
             dict(id="challenge", actor="py-challenger", grant="K-check",
                  claim_ids=["c-memo"], cost_micros=5)]
    summary = {}

    def begin(rid, **overrides):
        db.start(rid, "cos", "Compare the Dev receipt with the implementation report",
                 tasks, lease_s=5, budget_micros=25, **overrides)

    def record(output, status):
        if output["status"] != status:
            raise RuntimeError("Unexpected result for " + output["id"])
        summary[output["id"]] = dict(status=status, calls=output["calls"], spent_micros=output["spent_micros"],
            external_cost_micros=output["external_cost_micros"], event_count=len(output["events"]),
            receipt=output["events"][-1]["ref"], sha256=output["events"][-1]["sha256"],
            issues=sorted({i["code"] for i in output["issues"]} |
                          {i["code"] for t in output["tasks"].values() for i in t.get("result", {}).get("issues", [])} |
                          {t["reason"] for t in output["tasks"].values() if "reason" in t}))

    begin("normal")
    record(db.work("normal", docs, claims), "contested")
    if "conflict" not in summary["normal"]["issues"]:
        raise RuntimeError("Planted conflict escaped")

    begin("clean")
    corrected = [dict(d) for d in docs]
    corrected[-1] = dict(corrected[-1], **{k: docs[2][k] for k in ("text", "sha256", "bytes")})
    corrected_claims = claims[:-1] + [dict(claims[-1], quote=docs[2]["text"], value=claims[2]["value"])]
    record(db.work("clean", corrected, corrected_claims), "verified")

    begin("interrupted")
    tid = tasks[0]["id"]
    scope = db._scope(tasks[0], docs, claims)
    old = db._claim("interrupted", tid, tasks[0]["actor"], digest(scope))
    # The process disappears after pickup. Re-open using only the durable checkpoint.
    db = PartnerWork(path, clock=clock)
    intermediate = db.work("interrupted", docs, claims)
    if not old or intermediate["tasks"]["challenge"]["state"] != "completed":
        raise RuntimeError("Unrelated work did not progress")
    now[0] += 6
    after = db.work("interrupted", docs, claims)
    db._finish("interrupted", tid, old, None)
    if (db.work("interrupted", docs, claims) != after or after["spent_micros"] != 25 or
            sum(event["action"] == "pickup" for event in after["events"]) != 2):
        raise RuntimeError("Replay changed a completed receipt")
    record(after, "contested")

    begin("revoked")
    record(db.work("revoked", [dict(d, revoked=d["id"] == "receipt") for d in docs], claims), "unknown")

    begin("transfer")
    proposal = db.propose("transfer", tid, lead="cos", replacement="py-backup", reason="Original reviewer offline")
    try:
        db.transfer("transfer", tid, lead="cos", proposal=proposal, grant="K-old", expires=now[0]-1,
                    reason="Try an expired grant")
    except ValueError:
        pass
    else:
        raise RuntimeError("Expired grant accepted")
    db.transfer("transfer", tid, lead="cos", proposal=proposal, grant="K-backup", expires=now[0]+60,
                reason="Backup reviewer has fresh read authority")
    record(db.work("transfer", docs, claims), "contested")

    begin("mismatch")
    record(db.work("mismatch", docs, [dict(c, release="deadbeef") if c["id"] == "c-receipt"
                                     else c for c in claims]), "contested")
    if "release_mismatch" not in summary["mismatch"]["issues"]:
        raise RuntimeError("Release mismatch escaped")

    begin("missing")
    record(db.work("missing", docs[:2]+docs[3:], claims), "unknown")
    begin("verifier_lost", max_attempts=1)
    ticket = db._claim("verifier_lost", tid, tasks[0]["actor"], digest(scope))
    db._finish("verifier_lost", tid, ticket, None)
    record(db.work("verifier_lost", docs, claims), "unknown")
    db.start("budget", "cos", "Check a zero-spend boundary", tasks, budget_micros=0)
    record(db.work("budget", docs, claims), "unknown")
    if summary["budget"]["calls"] or summary["budget"]["spent_micros"]:
        raise RuntimeError("Budget exceeded")
    begin("timeout", timeout_s=1)
    now[0] += 2
    record(db.work("timeout", docs, claims), "unknown")
    begin("stopped")
    db.stop("stopped", lead="cos", reason="Owner paused the investigation")
    record(db.work("stopped", docs, claims), "unknown")
    return dict(synthetic=True, passed=True, cases=summary)
