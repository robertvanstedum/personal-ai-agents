"""No I/O. The caller supplies authorized text and independently retained receipts."""
import hashlib
import json
import re

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/@-]{0,127}")
_SHA = re.compile(r"[a-f0-9]{64}")
_RELEASE = re.compile(r"[0-9a-fA-F]{7,64}")
MAX_DOCUMENTS, MAX_CLAIMS, MAX_TEXT_BYTES = 64, 256, 262144


def token(value):
    return isinstance(value, str) and bool(_ID.fullmatch(value))


def revision(value):
    return token(value) or (type(value) is int and 0 <= value < 2**63)


def canonical(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode("ascii")).hexdigest()


def _line(value):
    return isinstance(value, str) and 0 < len(value) <= 2048 and bool(value.strip())


def _result(issues, citations, revisions):
    return {"status": "unknown" if any(i["level"] == "unknown" for i in issues)
            else "contested" if issues else "verified", "issues": issues,
            "citations": citations, "revisions": revisions,
            "scope": "literal_evidence_only", "interpretation_review_required": True}


def _present(value, text):
    # Do not match a version inside a different identifier, e.g. 'v1' in 'v10'.
    return bool(re.search(r"(?<!\w)" + re.escape(value) + r"(?!\w)", text))


def verify_evidence(artifacts, claims):
    """Validate cited editions and literal claims. Never infer truth from a timestamp."""
    issues, citations, revisions = [], [], []

    def issue(code, ref=None, *, unknown=False):
        issues.append(dict(code=code, ref=ref, level="unknown" if unknown else "contested"))

    if (not isinstance(artifacts, list) or not isinstance(claims, list) or
            len(artifacts) > MAX_DOCUMENTS or not 0 < len(claims) <= MAX_CLAIMS):
        issue("invalid_packet", unknown=True)
        return _result(issues, citations, revisions)
    docs, seen = {}, set()
    for item in artifacts:
        if not isinstance(item, dict) or not token(item.get("id")) or not revision(item.get("revision")):
            issue("invalid_artifact", unknown=True)
            continue
        aid, ver = key = item["id"], item["revision"]
        if key in seen:
            issue("duplicate_artifact", aid, unknown=True)
            docs.pop(key, None)
            continue
        seen.add(key)
        if item.get("revoked", False) is not False or item.get("available", True) is not True:
            issue("access_denied", aid, unknown=True)
            continue
        text = item.get("text")
        sha = item.get("sha256")
        if (not _valid_text(text) or type(item.get("bytes")) is not int or
                not isinstance(sha, str) or not _SHA.fullmatch(sha)):
            issue("invalid_receipt", aid, unknown=True)
            continue
        try:
            data = text.encode("utf-8")
        except UnicodeError:
            issue("invalid_utf8", aid, unknown=True)
            continue
        if item.get("truncated", False) is not False or len(data) > MAX_TEXT_BYTES or len(data) != item["bytes"]:
            issue("length_mismatch", aid)
            continue
        if hashlib.sha256(data).hexdigest() != sha:
            issue("digest_mismatch", aid)
            continue
        docs[key] = (text, sha)
        revisions.append(dict(artifact_id=aid, revision=ver, sha256=sha, bytes=len(data)))

    ids, assertions, subjects = set(), set(), {}
    for c in claims:
        if (not isinstance(c, dict) or not token(c.get("id")) or not token(c.get("artifact_id"))
                or not revision(c.get("revision")) or not _line(c.get("subject")) or not _line(c.get("value"))):
            issue("invalid_claim", unknown=True)
            continue
        cid, key = c["id"], (c["artifact_id"], c["revision"])
        if cid in ids:
            issue("duplicate_claim_id", cid)
            continue
        ids.add(cid)
        subject, value = " ".join(c["subject"].casefold().split()), c["value"]
        duplicate = (subject, value, key)
        if duplicate in assertions:
            issue("duplicate_claim", cid)
        assertions.add(duplicate)
        if key not in docs:
            if key not in seen:
                issue("missing_reference", cid, unknown=True)
            continue
        text, sha = docs[key]
        if c.get("digest", sha) != sha:
            issue("citation_digest_mismatch", cid)
            continue
        passage = c.get("quote", text)
        if "quote" in c and (not _line(passage) or not _present(passage, text)):
            issue("quote_mismatch", cid)
            continue
        release = c.get("release")
        if "release" in c and (not isinstance(release, str) or not _RELEASE.fullmatch(release)
                               or not _present(release, passage)):
            issue("release_mismatch", cid)
            continue
        if not _present(value, passage):
            issue("unsupported_value", cid)
            continue
        statement = [value, release]
        prior = subjects.setdefault(subject, (statement, cid))
        if prior[0] != statement:
            issues.append(dict(code="conflict", ref=cid, other=prior[1], level="contested"))
        citations.append(dict(claim_id=cid, artifact_id=key[0], revision=key[1], sha256=sha,
                              subject_digest=digest(subject), statement_digest=digest(statement)))
    return _result(issues, citations, revisions)


def _valid_text(text):
    return isinstance(text, str) and 0 < len(text) <= MAX_TEXT_BYTES
