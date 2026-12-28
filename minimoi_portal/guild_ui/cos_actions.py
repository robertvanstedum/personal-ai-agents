"""The owner's Actions page as Chief of Staff's Actions tab shows it (specs/action-log.md): the Guild's own page parts,
framed inside her page, opening on his actions with her.

    GET  /guild-next/cos-actions                      the page; while MINIMOI_ACTION_LOG is off it says so, with 404
    *    /guild-next/cos-actions/api/v1/action-log*   the same routes as the Guild page (action_log_page.RULES)

Nothing of the list is built twice: markup (``_action_log_view.html``), script, styles and routes are the Guild's. It has
an address of its own, as her Board does, because only this page may be framed, and only by this portal's own pages.
Showing her actions first is a filter the owner can change, not a limit: he sees everything on either page.
"""
from flask import Blueprint, Response, render_template

from . import _api_error, _asset_url_defaults, _headers, action_log_page, api, asset, owner_page
from .security import OFF_RECORD_TEXT, csrf_token

PREFIX = "/guild-next/cos-actions"
NAME = "cos_actions"


@owner_page
def view():
    if not action_log_page.enabled():
        return Response("The Action Log is not switched on on the portal, so there is no list to show here.", 404,
                        mimetype="text/plain")
    page = {"urls": {"api": PREFIX + "/api/v1"}, "csrf_token": csrf_token(), "off_record_text": OFF_RECORD_TEXT}
    return render_template("guild_floor/cos_actions.html", page_json=page)


def mount(app, source):
    app.extensions[NAME] = {**source, "blueprint_name": NAME, "url_prefix": PREFIX, "storage_ns": "cos.actions"}
    bp = Blueprint(NAME, __name__)

    @bp.after_request
    def headers(response):
        response = _headers(response)
        response.headers["Content-Security-Policy"] = response.headers["Content-Security-Policy"].replace(
            "frame-ancestors 'none'", "frame-ancestors 'self'")
        return response
    bp.register_error_handler(Exception, _api_error)
    bp.url_defaults(_asset_url_defaults)
    bp.add_url_rule("", "page", view)
    bp.add_url_rule("/assets/<path:filename>", "asset", asset)
    for rule, endpoint, handler, methods in api.RULES:
        if rule == "/session" or rule.startswith("/action-log"):
            bp.add_url_rule("/api/v1" + rule, endpoint, handler, methods=methods)
    app.register_blueprint(bp, url_prefix=PREFIX)
