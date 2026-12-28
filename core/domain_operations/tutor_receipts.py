"""Owner-only tutor receipts and withdrawal. Partner returns 1.5, independent review 2 item 4."""
from secrets import token_bytes

from flask import Blueprint, abort, make_response, render_template_string, request
from itsdangerous import BadData, URLSafeTimedSerializer

from core.identity import resolve_user_id

_PARTNERS = {"cos": "Chief of Staff", "mc": "Master Craftsman", "owner": "You"}
_PAGE = """
{% extends base %}
{% block title %}Partner saves{% endblock %}
{% block content %}
<section style="max-width:44rem;margin:2rem auto;padding:0 1rem;overflow-wrap:anywhere">
<h1>Partner saves</h1>
{% if done %}<p role="status">Save withdrawn. The original conversation is unchanged.</p>{% endif %}
{% for record, token in saves %}
<article style="border-bottom:1px solid currentColor;padding:1rem 0">
<h2>{{ partners[record.request.origin.partner] }}</h2>
<time>{{ record.saved_at[:19]|replace('T',' ') }} UTC</time>
{% if record.request.reason %}<p>Saved for {{ record.request.reason }}</p>{% endif %}
{% if record.request.word %}<p>{{ 'Word added to your list' if record.word_outcome == 'added' else 'Word already in your list, left as it was' }}
· <strong>{{ record.request.word }}</strong> · {{ record.request.word_meaning }}{% if record.request.word_example %}
· {{ record.request.word_example }}{% endif %} (meaning written by {{ partners[record.request.origin.partner] }})</p>{% endif %}
{% for turn in record.request.turns %}
<p style="white-space:pre-wrap"><strong>{{ partners[turn.speaker] }}</strong> · {{ turn.text }}</p>
{% endfor %}
<p>{% if record.feedback %}Correction received
{% elif record.review_outcome == 'stopped' %}Correction stopped
{% elif record.review_finished %}Correction unavailable
{% elif record.request.review_requested %}Correction pending
{% else %}Saved without correction{% endif %}</p>
<details><summary>Undo this save</summary>
<p>Remove this copy and its feedback from the tutor. Both partners lose access to this save.
{% if record.word_outcome == 'added' %}The word it added leaves your list too. {% endif %}Your original chat, earlier replies and other saves stay unchanged. This cannot be reversed.</p>
<form method="post">
<input type="hidden" name="token" value="{{ token }}">
<label><input type="checkbox" name="confirm" value="yes" required> Remove this save</label>
<button type="submit">Confirm withdrawal</button>
</form></details>
</article>
{% else %}<p>No active partner saves.</p>{% endfor %}
{% for item in past %}
<p>{{ partners[item.partner] }} · saved {{ item.saved_at[:19]|replace('T',' ') }} UTC ·
withdrawn {{ item.withdrawn_at[:19]|replace('T',' ') }} UTC</p>
{% endfor %}
</section>
{% endblock %}
"""


def owner_receipts(store, withdrawn):
    """Use only the portal's authenticated numeric owner. Neither partner receives a write capability."""
    bp = Blueprint("partner_receipts", __name__)
    # A private token per receiver binds the confirmation to one owner, tutor and exchange.
    signer = URLSafeTimedSerializer(token_bytes(32), salt="withdraw-tutor-save")

    def owner():
        return resolve_user_id(request) == store.user_id

    @bp.app_context_processor
    def navigation():
        return {"partner_receipts_enabled": owner()}

    @bp.route("/partner-saves", methods=["GET", "POST"])
    def receipts():
        if not owner():
            abort(404)
        done = request.method == "POST"
        try:
            if done:
                if (set(request.form) != {"token", "confirm"} or request.form.getlist("confirm") != ["yes"]
                        or len(request.form.getlist("token")) != 1):
                    abort(400)
                exchange = signer.loads(request.form["token"], max_age=900)
                # Serialize with the final signed response as well as the native history writer.
                with store.admission():
                    if not store.withdraw(exchange):
                        abort(409)
                    withdrawn.add(exchange)
            records, past = store.receipts()
        except BadData:
            abort(403)
        except (OSError, ValueError, TypeError, KeyError):
            abort(503)
        saves = [(r, signer.dumps(r.exchange_id)) for r in sorted(records, key=lambda r: r.saved_at, reverse=True)]
        response = make_response(render_template_string(_PAGE, base=store.language + "_base.html",
                                                       partners=_PARTNERS, saves=saves, past=past, done=done))
        response.headers.update({"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer",
                                 "X-Frame-Options": "DENY"})
        return response
    return bp
