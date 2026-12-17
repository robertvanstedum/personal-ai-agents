"""One fixed staging receipt. No connection to the trial or write capability."""
import hashlib
import json
import os
from pathlib import Path

from flask import abort, make_response, render_template, request

RECEIPT = Path(__file__).with_name("review_example.json")
TITLES = ("Review requested", "MC took responsibility", "Reviewer proposed",
          "Offer approved", "Review claimed", "Answer returned", "Answer verified", "CoS accepted")
ACTORS = {"Trial lead": "Chief of Staff", "Trial coordinator": "MC",
          "Trial approver": "Owner", "Trial reviewer": "Reviewer", "Trial verifier": "Verifier"}


def visible(user, auth):
    if not (os.getenv("MINIMOI_REVIEW_EXAMPLE") == "1" and os.getenv("MINIMOI_ENV") == "staging"
            and os.getenv("MINIMOI_ROLE") == "standby" and os.getenv("BASE_URL") == "https://dev.minimoi.ai"
            and request.host == "dev.minimoi.ai"
            and user and user.get("tier") == "owner" and user.get("username")):
        return False
    try:
        matches = [u for u in auth.load_users() if u["username"] == user["username"]]
        return (len(matches) == 1 and matches[0].get("tier") == "owner"
                and not matches[0].get("must_change_password") and not matches[0].get("disabled"))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def page(user, auth):
    if not visible(user, auth):
        abort(404)
    try:
        raw = RECEIPT.read_bytes()
    except OSError:
        abort(503)
    if hashlib.sha256(raw).hexdigest() != "c3a6275577718cae97e5ca1d7e83878d22afcfb5b553ba614af7a52fe58b2693":
        abort(503)
    response = make_response(render_template("handoff_exhibit.html", record=json.loads(raw),
                                             actors=ACTORS, titles=TITLES))
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'self'; script-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response
