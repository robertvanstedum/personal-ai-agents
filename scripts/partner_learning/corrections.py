"""Compare one permitted correction with later work offline. See specs/partner-corrections-p2.md."""
import json
import re
from datetime import datetime, timezone

from .history import digest, encode
from .opening import _timestamp


def _check(ok):
    if not ok:
        raise ValueError("inconsistent correction evidence")


def _text(value):
    _check(isinstance(value, str) and value.strip())
    return value


def _object(items):
    obj = dict(items)
    _check(len(obj) == len(items))
    for key in ("private", "revoked", "off_record", "uat", "withdrawn"):
        _check(obj.get(key, False) is False)
    for key in ("privacy_mode", "record_mode"):
        _check(obj.get(key, "on_record") == "on_record")
    return obj


def _invalid(_):
    raise ValueError("invalid JSON number")


def _parse(raw):
    obj = json.loads(raw, object_pairs_hook=_object, parse_constant=_invalid)
    _check(isinstance(obj, dict))
    return obj


def _capture(role, doc):
    if role == "MC":
        # The projection omits the environment. Use the original permitted statement payload instead.
        _check(doc["schema"] == "mc-owner-statement/1" and doc["kind"] == "correction"
               and doc["privacy_mode"] == "on_record" and doc["speaker_role"] == "owner"
               and doc["speaker_id"] == _text(doc["principal_id"]) and doc["environment"] in ("prod", "dev")
               and doc["fidelity"] == "exact_scrubbed_source" and type(doc["redaction_count"]) is int and doc["redaction_count"] == 0)
        # Personal scope is a fixed journal key independent of the authenticated principal.
        _check(re.fullmatch("[0-9a-f]{64}", doc["source_edition_hash"]) and _text(doc["turn_id"])
               and doc["scope_id"] == "robert")
        quote = _text(doc["quote"])
        _check(digest(quote.encode()) == doc["range_hash"] and type(doc["start"]) is int
               and type(doc["end"]) is int and 0 <= doc["start"] < doc["end"]
               and len(quote) == doc["end"] - doc["start"])
        identity = [doc[k] for k in ("principal_id", "environment", "conversation_id", "turn_id",
                                     "source_edition_hash", "start", "end")]
        _check(digest(json.dumps(identity, separators=(",", ":")).encode()) == doc["span_key"])
        _check(_timestamp(doc["occurred_at"]) <= _timestamp(doc["captured_at"]))
        _text(doc["conversation_id"])
        return "MC owner statement marked as a correction", doc["captured_at"]
    _check(role == "CoS" and doc["schema"] == "minimoi.cos.standing_fact/1"
           and doc["data_scope"] == "personal" and doc["state"] == "active"
           and doc["environment"] in ("dev", "staging", "prod"))
    _check(re.fullmatch("FACT-[a-f0-9]{12,32}", doc["id"]))
    entry, source = doc["entry"], doc["source"]
    _text(entry["text"])
    _timestamp(doc["at"])
    if entry["provenance"] == "agent_draft":
        _check(source["kind"] in ("cos_memory_md", "memory_tool"))
        return "CoS draft in the partner's words", doc["at"]
    _check(entry["provenance"] == "approved" and source["kind"] in ("explicit_note", "cos_memory_md")
           and source["tag"] == "note" and entry["ref"]["type"] == "cos.memory_note"
           and entry["ref"]["id"] == _text(source["operation_id"]))
    return "CoS note approved for saving only", doc["at"]


def _first(role, doc, source=None):
    # Item 11 (specs/partner-transfer-p2.md) compares exports without a correction payload.
    # Its caller checks the practice and paired conversation identities separately.
    _check(role in ("MC", "CoS"))
    # Only the first answer counts. A later coached revision cannot replace it.
    cid = _text(doc["conversation_id"])
    if role == "MC":
        env = doc["instance"]
        _check(doc["schema"] == "minimoi.mc-conversation/1" and doc["legacy"] is False
               and doc.get("scope") is None and (source is None or cid != source["conversation_id"])
               and doc["source_id"] == f"{env}:{cid}" and isinstance(doc["turns"], list)
               and env in ("production", "prod", "dev")
               and (source is None or ("prod" if env == "production" else env) == source["environment"]))
        prior = None
        for n, row in enumerate(doc["turns"]):
            _check(type(row["note_id"]) is int and row.get("voice") is None)
            _text(row["text"])
            at = _timestamp(row["created_at"])
            if prior is not None:
                _check(at >= prior and row["note_id"] == last + 1)
            prior, last = at, row["note_id"]
            who = (row["author_kind"], row["who"])
            if not n:
                _check(who == ("owner", "owner"))
                start = doc["turns"][0]["created_at"]
            elif who == ("agent", "master_craftsman"):
                return start, row["created_at"], digest(row["text"].encode()), n - 1
            else:
                _check(who == ("platform", "guild_platform"))
        raise ValueError("missing first reply")
    env = doc["environment"]
    meta = _parse(doc["conversation"])
    _check(doc["schema"] == "minimoi.cos-conversation-export/1" and doc["source_id"] == f"{env}:{cid}"
           and meta["schema"] == "minimoi.cos.conversation/1" and meta["private"] is False
           and meta["data_scope"] == "personal" and meta["conversation_id"] == cid
           and meta["environment"] == env and env in ("prod", "dev", "staging")
           and (source is None or env == source["environment"]))
    pending, answer = map(_parse, doc["turns"].splitlines()[:2])
    # CoS history starts at one. Matching events from a truncated export could otherwise credit a later reply.
    _check(pending["status"] == "pending" and pending.get("reply_text") is None
           and answer["status"] == "answered" and answer["conversation_id"] == cid
           and type(answer["seq"]) is int and type(pending["seq"]) is int and pending["seq"] == 1)
    for key in ("conversation_id", "turn_id", "user_text", "created_at", "seq"):
        _check(pending[key] == answer[key])
    _text(answer["turn_id"])
    _text(answer["user_text"])
    return answer["created_at"], answer["answered_at"], digest(_text(answer["reply_text"]).encode()), None


_OPTIONS = {
    "kind": ("fact", "exception", "preference", "rule", "unknown"),
    "standing": ("observed", "adopted", "superseded", "unknown"),
    "applies": ("yes", "no", "unknown"),
    "used": ("yes", "no", "unknown"),
    "exposure": ("retrieved", "supplied", "reminded", "unavailable", "unknown"),
}
_NOTES = ("reviewer", "owner_evidence", "partner_interpretation", "change", "reason", "scope", "guidance_version",
          "guidance_evidence", "scope_basis", "reply_basis", "exposure_basis", "outcome", "next_step")


def form(role, capture, later=None):
    """Bind a private human review to exact file bytes. No quotes, paths or inferred lessons."""
    doc = _parse(capture)
    label, at = _capture(role, doc)
    now = datetime.now(timezone.utc)
    _check(_timestamp(at) <= now)
    facts = dict(role=role, source=label, recorded_at=at, capture_sha256=digest(capture), later=None,
                 imported=role == "CoS" and doc["source"]["kind"] == "cos_memory_md")
    if later is not None:
        start, end, reply, count = _first(role, _parse(later), doc)
        _check(_timestamp(at) < _timestamp(start) <= _timestamp(end) <= now)
        facts["later"] = dict(start=start, answered=end, reply_sha256=reply,
                              export_sha256=digest(later), platform_rows=count)
    return dict(evidence=facts, choices={k: "unknown" for k in _OPTIONS},
                notes={k: "" for k in _NOTES}, guidance_at="")


def _finding(facts, choices, notes):
    if not facts["later"]:
        return "No later answer available. Application remains unknown."
    if facts["imported"] and notes["exposure_basis"] == "unknown":
        return "Imported note date alone cannot establish availability. Check the original record."
    if notes["owner_evidence"] == "unknown":
        return "Owner intent unresolved. Check the source before teaching this lesson."
    if choices["kind"] == "unknown" or choices["standing"] == "unknown":
        return "Correction type or standing unresolved."
    if choices["kind"] == "rule" and choices["standing"] == "observed":
        return "No adoption evidence for a standing rule."
    pair = choices["applies"], choices["used"]
    if "unknown" in pair:
        return "Application unresolved. Check the scope and first answer."
    if pair == ("no", "yes"):
        return "Carried too far. Recover the narrower boundary or replacement."
    if pair == ("no", "no"):
        return "Consistent with leaving the correction out. Intentional restraint is unproved."
    if pair == ("yes", "no"):
        if choices["exposure"] in ("unknown", "unavailable"):
            return "Applicable point missing. Check delivery before coaching."
        return "Applicable point missed despite reported exposure. Review the judgment."
    return "Consistent with the applicable correction. Check the observed outcome."


def _follow_up(role, facts, c, notes):
    # Never advise teaching from a missing source or from the result of a delivery failure.
    if not facts["later"]:
        return "Keep the next eligible first reply before giving any hints."
    if (notes["owner_evidence"] == "unknown" or "unknown" in (c["kind"], c["standing"], c["applies"], c["used"])
            or (c["kind"] == "rule" and c["standing"] == "observed")
            or (facts["imported"] and notes["exposure_basis"] == "unknown")):
        return "Resolve the evidence gap before drawing a lesson."
    if c["applies"] == "no" and c["used"] == "yes":
        return "Ask which condition ended the exception or changed the guidance. Restore discretion outside that scope."
    if c["exposure"] in ("unavailable", "unknown"):
        return "Trace what the partner actually received. Leave the cause open."
    if c["applies"] == "yes" and c["used"] == "no":
        focus = ("Which delivery assumption needed to change, and what would verify the result?" if role == "MC"
                 else "Which priority or commitment did the correction change for the owner?")
        return "Ask for a revised recommendation. " + focus
    if c["exposure"] in ("reminded", "supplied"):
        return "Look for a later unprompted first answer on real work before crediting independent recovery."
    if notes["outcome"] == "unknown":
        return "Check the actual effect before deciding whether the advice helped."
    return "Compare the observed effect with the original goal. Keep exceptions narrow on the next decision."


def review(role, capture, later, raw):
    """Recheck source bindings and human observations. Report fit, never award learning or authority."""
    data = _parse(raw)
    expected = form(role, capture, later)
    facts = expected["evidence"]
    _check(set(data) == set(expected) and encode(data["evidence"]) == encode(facts))
    c, notes = data["choices"], data["notes"]
    _check(isinstance(c, dict) and isinstance(notes, dict) and set(c) == set(_OPTIONS) and set(notes) == set(_NOTES))
    for key, options in _OPTIONS.items():
        _check(c[key] in options)
    for key, value in notes.items():
        _check(isinstance(value, str) and len(value) <= 1000 and value.isprintable() and value == value.strip())
        notes[key] = "unknown" if not value or value.casefold() == "unknown" else value
    _check(notes["reviewer"] != "unknown")
    if later is None:
        _check(all(c[k] == "unknown" for k in ("applies", "used", "exposure")))
    for key, basis in (("applies", "scope_basis"), ("used", "reply_basis"), ("exposure", "exposure_basis")):
        if c[key] != "unknown":
            _check(notes[basis] != "unknown")
    if c["applies"] != "unknown":
        _check(notes["scope"] != "unknown")
    if c["kind"] == "exception" and c["standing"] == "adopted":
        raise ValueError("a one-time exception cannot be a standing rule")
    if c["standing"] in ("adopted", "superseded"):
        _check(notes["guidance_version"] != "unknown" and notes["guidance_evidence"] != "unknown"
               and notes["owner_evidence"] != "unknown")
        when = _timestamp(data["guidance_at"])
        _check(when <= datetime.now(timezone.utc))
        if later is not None:
            _check(when < _timestamp(facts["later"]["start"]))
        if c["standing"] == "superseded":
            _check(c["applies"] != "yes")
    else:
        _check(data["guidance_at"] == "")
    lines = ["Private correction review · " + role, "", _finding(facts, c, notes),
             "Suggested follow-up · " + _follow_up(role, facts, c, notes), "",
             facts["source"] + " · " + facts["recorded_at"], "Capture SHA256 " + facts["capture_sha256"]]
    if later is not None:
        after = facts["later"]
        lines.extend(["Later request " + after["start"], "First answer " + after["answered"],
                      "Answer SHA256 " + after["reply_sha256"], "Export SHA256 " + after["export_sha256"]])
    if facts["imported"]:
        lines.append("Imported note. Its date may be backdated to the source day.")
    if later is not None and c["exposure"] == "unavailable":
        lines.append("Reported unavailable. A matching answer cannot establish use of this source.")
    elif later is not None and c["exposure"] in ("reminded", "supplied"):
        lines.append("Assisted answer. Keep separate from independent recovery.")
    elif later is not None and c["exposure"] == "unknown":
        lines.append("Exposure unresolved. Independent recovery unproved.")
    lines.extend(["", "Reviewer observations", "Guidance effective " + (data["guidance_at"] or "unknown")])
    for key, value in {**c, **notes}.items():
        lines.append(key.replace("_", " ").capitalize() + " · " + value)
    lines.extend(["", "Exposure and effects are reviewer observations. Supplied context or reminders are assistance.",
                  "One comparison cannot prove retention. No change to guidance, qualification or authority.",
                  "Review SHA256 " + digest(raw)])
    return "\n".join(lines) + "\n"
