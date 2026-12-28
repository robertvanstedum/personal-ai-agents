"""Links the partners filed in the Library, and the owner's undo. Only the owner sees this page.

A partner has no way to take a save back: this page is the only one, and the portal says who is looking.
"""
from datetime import datetime, timezone
import logging
from secrets import token_bytes

from flask import Blueprint, abort, make_response, render_template_string, request
from itsdangerous import BadData, URLSafeTimedSerializer

from . import preferences_store as prefs
from .library_intake_http import reason as why

_log = logging.getLogger("curator")
PARTNERS = {"cos": "Chief of Staff", "mc": "Master Craftsman"}
_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Partner saves</title><style>body{max-width:44rem;margin:2rem auto;padding:0 1rem;font:16px/1.5 Georgia,serif;
color:#2c2416;background:#faf6ee;overflow-wrap:anywhere}article{border-bottom:1px solid #cbbfa6;padding:1rem 0}
h2{font-size:1.1rem;margin:0}a{color:#7a4a1c}button{font:inherit;padding:.5rem 1rem}label{display:block;margin:.5rem 0}</style></head><body>
<p><a href="/curator_library.html">Library</a></p><h1>Partner saves</h1>
{% if unread %}<p role="alert">Curator could not open its Library just now, so this page cannot show or take back saves. Look again later.</p></body></html>{% else %}
{% if done %}<p role="status">Taken back. The chat it came from is unchanged.</p>{% endif %}
{% for s in saves %}<article>
<h2>{{ s.title }}</h2><p><a href="{{ s.url }}" rel="noopener noreferrer" target="_blank">{{ s.url }}</a></p>
<p>Saved by {{ partners[s.partner] }} · {{ s.at[:16]|replace('T',' ') }} UTC</p>
{% if s.reason %}<p>Your reason: {{ s.reason }}</p>{% endif %}
<details><summary>Undo this save</summary>
<p>{{ 'The link leaves the Library.' if s.only else 'The link stays, because it was also saved another way. This save and its reason are removed.' }} This cannot be reversed.</p>
<form method="post"><input type="hidden" name="token" value="{{ s.token }}">
<label><input type="checkbox" name="confirm" value="yes" required> Take back this save</label><button type="submit">Confirm</button></form>
</details></article>{% else %}<p>No partner has saved a link.</p>{% endfor %}</body></html>{% endif %}"""


def _rows(data):
    for day in data["feedback_history"].values():
        for kind in ("saved", "liked"):
            for row in day.get(kind, ()):
                if isinstance(row, dict) and isinstance(row.get("owner_intake"), dict):
                    yield day[kind], row


def _only_this(row, note):
    """The save made the entry, and nothing else has been attached to it since."""
    return (note.get("made_entry") is True and row.get("saved_from") == "owner_library_intake"
            and len(row["owner_intake"]["operations"]) == 1 and not row.get("partner_saves"))


def _reason(row, note):
    return next((c["text"] for c in row["owner_intake"]["comments"] if c["at"] == note["at"]), None)


def saves(path):
    """Every partner save that still stands, newest first."""
    with prefs.locked(path):
        data = prefs.load(path)
    found = [dict(key=note["operation"], partner=note["saved_by"], at=note["at"], url=row["url"], title=row.get("title") or row["url"],
                  reason=_reason(row, note), only=_only_this(row, note))
             for _, row in _rows(data) for note in row["owner_intake"]["annotations"] if note.get("saved_by") in PARTNERS]
    return sorted(found, key=lambda s: s["at"], reverse=True)


def take_back(path, key):
    """Remove one partner save. False when it is not there. Its receipt stays, marked, so a repeat never restores it."""
    with prefs.locked(path):
        data = prefs.load(path)
        for rows, row in _rows(data):
            intake = row["owner_intake"]
            note = next((n for n in intake["annotations"] if n.get("operation") == key and n.get("saved_by") in PARTNERS), None)
            if note is None:
                continue
            if _only_this(row, note):
                rows.remove(row)
            else:
                reason = _reason(row, note)
                intake["annotations"].remove(note)
                intake["comments"] = [c for c in intake["comments"] if c["at"] != note["at"]]
                intake["operations"].pop(key, None)
                intake["revision"] += 1
                if note.get("made_entry") and reason and row.get("your_words") == reason:
                    row["your_words"] = ""
            data["owner_library_operations"][key]["withdrawn_at"] = datetime.now(timezone.utc).isoformat()
            prefs.write(path, data)
            return True
    return False


def partner_saves(path, *, owner="robert"):
    """``owner`` is the name the portal gives the signed-in owner. It strips that header from every browser request."""
    page = Blueprint("partner_saves", __name__)
    signer = URLSafeTimedSerializer(token_bytes(32), salt="take-back-library-save")

    @page.route("/partner-saves", methods=["GET", "POST"])
    def show():
        if request.headers.get("X-Minimoi-Username") != owner or request.headers.get("X-Minimoi-User-Tier") == "guest":
            abort(404)
        done = request.method == "POST"
        try:
            if done:
                if request.form.getlist("confirm") != ["yes"] or len(request.form.getlist("token")) != 1:
                    abort(400)
                if not take_back(path, signer.loads(request.form["token"], max_age=900)):
                    abort(409)
            rows = [dict(s, token=signer.dumps(s["key"])) for s in saves(path)]
        except BadData:
            abort(403)
        except (OSError, ValueError, KeyError, TypeError) as error:
            _log.warning("partner saves page not served (%s)", why(error))
            rows = None
        answer = make_response(render_template_string(_PAGE, saves=rows, partners=PARTNERS, done=done, unread=rows is None),
                               503 if rows is None else 200)
        answer.headers.update({"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY"})
        return answer
    return page
