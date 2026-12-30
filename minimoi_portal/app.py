"""
minimoi_portal/app.py — mini-moi portal.

Public landing page + authenticated access to Curator and Mein Deutsch.
Runs on port 5001. Cloudflare Tunnel routes minimoi.ai → here.

Run: cd ~/Projects/personal-ai-agents && venv/bin/python3 minimoi_portal/app.py
     PORTAL_PORT=5001 venv/bin/python3 minimoi_portal/app.py
"""

import json
import mimetypes
import os
import secrets
import sys
import time
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

import requests as _requests

# Ensure repo root is on sys.path so `minimoi_portal` resolves as a package
sys.path.insert(0, str(Path(__file__).parent.parent))

from core.get_secret import get_secret

from flask import (
    Flask,
    Response,
    flash,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    send_file,
    send_from_directory,
    session,
    url_for,
)
from flask_cors import CORS

# ── App setup ─────────────────────────────────────────────────────────────────

BASE_DIR = Path(__file__).parent
REPO_DIR = BASE_DIR.parent

# The portal image's Python names no type for .webp, so Flask served the workshop pictures as
# application/octet-stream and "View full picture" downloaded the file (Robert, 8 Nov).
mimetypes.add_type("image/webp", ".webp")

app = Flask(
    __name__,
    template_folder=str(BASE_DIR / "templates"),
    static_folder=str(BASE_DIR / "static"),
)
CORS(app)
from core.founders_ui import install as _install_founders_ui
_install_founders_ui(app)

@app.after_request
def _no_cache_html(response):
    if "text/html" in response.content_type:
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
        response.headers["Pragma"] = "no-cache"
    return response

# Sentry — init only if DSN is configured; silent no-op otherwise
def _init_sentry():
    try:
        import sentry_sdk
        from sentry_sdk.integrations.flask import FlaskIntegration
        dsn = os.environ.get('SENTRY_DSN')
        if not dsn:
            try:
                dsn = get_secret('SENTRY_DSN')
            except Exception:
                return
        # Guild Shop floor API bodies (notes, post-its) never go to Sentry.
        from minimoi_portal.guild_mounts import sentry_before_send as _guild_before_send
        from minimoi_portal.uat_signin import scrub_sentry_event as _uat_scrub

        def sentry_before_send(event, hint):          # the UAT token header never reaches Sentry, on any path
            event = _uat_scrub(event)
            return _guild_before_send(event, hint) if event is not None else None
        sentry_sdk.init(
            dsn=dsn,
            integrations=[FlaskIntegration()],
            traces_sample_rate=0.1,
            environment=os.environ.get('FLASK_ENV', 'production'),
            before_send=sentry_before_send,
            before_send_transaction=sentry_before_send,
            include_local_variables=False,   # frame locals could hold a note's raw text
        )
    except ImportError:
        pass
_init_sentry()

# Jinja2 globals — timezone-aware so it subtracts cleanly from psycopg2 timestamps
from datetime import timezone as _tz
import re as _re
app.jinja_env.globals['now'] = lambda: datetime.now(_tz.utc)
app.jinja_env.globals['parse_dt'] = lambda s: datetime.fromisoformat(s.replace('Z', '+00:00')) if s else None

def _clean_spec_title(spec_file: str) -> str:
    """Convert a spec filename to a human-readable title.
    e.g. 'build_spec_cos_build_discipline_2026-06-12.md' → 'CoS Build Discipline'
    """
    if not spec_file:
        return ""
    name = spec_file
    # Strip directory prefix if present
    name = name.rsplit("/", 1)[-1]
    # Strip extension
    name = _re.sub(r'\.\w+$', '', name)
    # Strip date suffix (e.g. _2026-06-12 or -2026-06-12)
    name = _re.sub(r'[-_]\d{4}-\d{2}-\d{2}.*$', '', name)
    # Strip common doc-type prefixes
    for prefix in ("build_spec_", "spec_", "handoff_", "design_", "feature_", "plan_"):
        if name.lower().startswith(prefix):
            name = name[len(prefix):]
            break
    # Replace underscores/hyphens with spaces, title-case
    name = name.replace("_", " ").replace("-", " ")
    # Title-case with known abbreviation handling
    words = name.split()
    result = []
    caps = {"cos", "ai", "db", "api", "llm", "tpm", "ui", "ux", "poc"}
    for w in words:
        result.append(w.upper() if w.lower() in caps else w.capitalize())
    return " ".join(result)

app.jinja_env.filters['clean_spec_title'] = _clean_spec_title

# Load config
from minimoi_portal import config as _cfg  # noqa: E402
from domains.guild.private_paths import cos_context_path, cos_context_write_path  # noqa: E402

app.secret_key = _cfg.SECRET_KEY
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=_cfg.SESSION_LIFETIME_DAYS)
# Only send session cookie when session actually changes (login/logout).
# Without this, Flask re-sends Set-Cookie on EVERY response including images,
# which prevents browsers from caching proxied static assets.
app.config["SESSION_REFRESH_EACH_REQUEST"] = False
# Secure cookie flags — required for mobile browsers on HTTPS.
# SESSION_COOKIE_SECURE=True: only send cookie over HTTPS (not HTTP).
# SESSION_COOKIE_SAMESITE="Lax": allow cross-site navigation (normal browser links).
app.config["SESSION_COOKIE_SECURE"] = os.environ.get("SESSION_COOKIE_SECURE", "false").lower() == "true"
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_HTTPONLY"] = True

# Lazy imports
from minimoi_portal import auth as _auth          # noqa: E402
from minimoi_portal import proxy as _proxy        # noqa: E402
from minimoi_portal import csrf as _csrf          # noqa: E402
from minimoi_portal import native_review as _native_review  # noqa: E402
from minimoi_portal import guest_data as _gdata   # noqa: E402
from minimoi_portal import domain_auth as _dauth  # noqa: E402
from minimoi_portal.workspaces import (           # noqa: E402
    WORKSPACES,
    can_access_workspace,
    tour_navigation,
    workspace_navigation,
)

# Guild pages render in-process (not proxied) but share the same portal nav bar
# used by every proxied domain — call the one implementation instead of a
# hand-maintained duplicate, so nav fixes apply everywhere at once.
app.jinja_env.globals['portal_nav_html'] = _proxy._portal_nav_html

from minimoi_portal.companion import install as _install_companion
_install_companion(app, lambda: _current_user(), os.environ)


# ── Auth helpers ──────────────────────────────────────────────────────────────

def _current_user() -> dict | None:
    return session.get("user")


_RETURN_MAX = 2048


def _safe_return_path(value) -> str | None:
    """Where sign-in may send the browser back to: a path on this portal, or None.

    Only a local path qualifies: one leading "/", no scheme or host, printable
    ASCII only. Browsers drop tabs and newlines and read "\\" as "/", so
    "/\\t/x" or "/\\x" would reach another host; an encoded "//" or "\\" at
    the start is refused for the same reason.
    """
    if not isinstance(value, str) or not value or len(value) > _RETURN_MAX:
        return None
    if any(not 0x21 <= ord(ch) <= 0x7E for ch in value) or "\\" in value:
        return None
    if not value.startswith("/") or value.startswith("//"):
        return None
    parts = urlsplit(value)
    if parts.scheme or parts.netloc:
        return None
    path = unquote(parts.path)
    if path.startswith("//") or "\\" in path:
        return None
    return value


def _login_next() -> str:
    """The current page, path and query, as a return target for sign-in."""
    path = quote(request.path, safe="/!$&'()*+,;=:@-._~")
    # Keep the query exactly as sent; any byte a browser should have encoded is percent-encoded here.
    query = "".join(chr(b) if 0x21 <= b <= 0x7E else f"%{b:02X}" for b in request.query_string)
    return f"{path}?{query}" if query else path


def _require_login(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        user = _current_user()
        if not user:
            return redirect(url_for("login", next=_login_next()))
        # revoke_guest() only removed the credential — a session issued
        # before revocation stayed valid until it naturally expired, since
        # the session cookie is a client-side snapshot never re-checked
        # against guests.json. Re-validate on every request, but only for
        # guests.json-backed guests: create_guest() is the only writer of
        # that population and always names them "guest_<8 hex>", so that
        # prefix reliably distinguishes them from Postgres-backed domain/
        # family guests (magic-link login, username is their email or a
        # legacy plain name) — those guests' revocation is a separate,
        # broader identity review (issue #97 finding 3), not this fix.
        username = user.get("username", "")
        if (user.get("tier") == "guest" and username.startswith("guest_")
                and not _auth.is_guest_active(username)):
            session.clear()
            return redirect(url_for("login", next=_login_next()))
        # Enforce forced password change on every authenticated request
        if request.endpoint != "account_password":
            if _auth.check_must_change_password(user["username"]):
                return redirect(url_for("account_password", forced=1))
        return f(*args, **kwargs)
    return decorated


def _require_owner(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        user = _current_user()
        if not user:
            return redirect(url_for("login", next=_login_next()))
        if user.get("tier") != "owner":
            # Logged in but wrong tier — send to login so they can switch accounts
            return redirect(url_for("login", next=_login_next(), notice="owner_required"))
        return f(*args, **kwargs)
    return decorated


def requires_domain(domain: str):
    """Decorator: requires login + access to the named domain.
    Owners bypass the domain check. Domain users must have a row in auth.domain_access."""
    def decorator(f):
        @wraps(f)
        def decorated(*args, **kwargs):
            user = _current_user()
            if not user:
                return redirect(url_for("login", next=_login_next()))
            if user.get("tier") == "owner":
                return f(*args, **kwargs)
            auth_id = user.get("auth_id")
            if not auth_id:
                return render_template("access_denied.html", user=user), 403
            try:
                if not _dauth.has_domain_access(auth_id, domain):
                    return render_template("access_denied.html", user=user), 403
            except Exception:
                return render_template("access_denied.html", user=user), 403
            return f(*args, **kwargs)
        return decorated
    return decorator


# ── Public routes ─────────────────────────────────────────────────────────────

from minimoi_portal import uat_signin as _uat_signin  # noqa: E402
_uat_signin.install(app, session)  # staging-only UAT door; 404 everywhere else (SPEC_AUTOMATIC_UAT §2)


@app.route("/preview/")
@app.route("/preview/<path:subpath>")
def preview(subpath=""):
    """Compatibility redirect from the retired frozen-HTML preview."""
    return redirect(url_for("tour"), code=302)


@app.route("/contact")
def contact():
    """Public contact / guest access request page."""
    return render_template("contact.html", user=_current_user())


@app.route("/about")
def about():
    """Public project story, adapted from the README introduction."""
    return render_template("about.html", user=_current_user())


@app.route("/about/readme.pdf")
def about_readme_pdf():
    """Download the maintained, formatted project README."""
    return send_file(
        REPO_DIR / "README.pdf",
        mimetype="application/pdf",
        as_attachment=True,
        download_name="mini-moi-README.pdf",
    )


@app.route("/")
def landing():
    user = _current_user()
    return render_template(
        "landing.html",
        user=user,
        workspaces=workspace_navigation(user),
        tour_workspaces=tour_navigation(user),
    )


@app.route("/tour")
def tour():
    """Public, static screenshot tour. No production APIs or private data."""
    user = _current_user()
    tour_workspaces = tour_navigation(user)
    return render_template(
        "tour.html",
        user=user,
        workspaces=tour_workspaces,
    )


@app.route("/login", methods=["GET", "POST"])
def login():
    if _current_user():
        return redirect(url_for("dashboard"))

    error = None
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        user, error = _auth.authenticate(username, password)
        if user:
            session.permanent = True
            session["user"] = {
                "username": user["username"],
                "display_name": user.get("display_name", user["username"]),
                "tier": user["tier"],
            }
            # Owner/admin accounts live in users.json (no auth_id of their
            # own) but may also have a matching row in the Postgres
            # auth.users table, which is what every domain's identity
            # resolution keys off (see core/identity.py). Look it up by
            # email so downstream per-user data resolves to a stable,
            # non-string identity instead of falling back to the username.
            if user["tier"] in ("owner", "admin") and user.get("email"):
                try:
                    db_user = _dauth.get_user_by_email(user["email"])
                    if db_user:
                        session["user"]["auth_id"] = db_user["id"]
                except Exception as exc:
                    # Login still succeeds (graceful degradation to
                    # username-based identity), but a Postgres outage here
                    # used to be invisible — log only the exception type,
                    # never str(exc), since a psycopg2 connection error can
                    # leak a DSN or partial credential into logs.
                    app.logger.error(
                        "owner/admin auth_id lookup failed at login (%s) — "
                        "session falls back to username-based identity",
                        type(exc).__name__,
                    )
            if _auth.check_must_change_password(user["username"]):
                return redirect(url_for("account_password", forced=1))
            _native_review.on_password_login(app, session["user"])
            next_url = _safe_return_path(request.args.get("next")) or url_for("dashboard")
            return redirect(next_url)

    return render_template("login.html", error=error,
                           login_next=_safe_return_path(request.args.get("next")))


@app.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    if _current_user():
        return redirect(url_for("dashboard"))
    submitted = False
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        submitted = True
        if email and "@" in email:
            # Look up by email — users first, then guests
            match = None
            for u in _auth.load_users():
                if u.get("email", "").lower() == email:
                    match = u
                    break
            if not match:
                for g in _auth.load_guests():
                    if g.get("email", "").lower() == email:
                        match = g
                        break
            if match:
                req = _auth.create_reset_request(
                    match["username"], match.get("display_name", ""), email
                )
                # Action-waiting notices (spec v0.2 §3.5): record the item first; today's direct send goes unless the
                # service is on, healthy and recorded it. Off: exactly today's call.
                _notices.after_create(
                    "password_reset", _notices.record_reset(req),
                    lambda: _notify_telegram_reset_request(match.get("display_name", ""), email),
                    facts=_notices_reset_facts(req) if _notices.current() else None)
    return render_template("forgot_password.html", submitted=submitted)


@app.route("/logout")
def logout():
    review_revoked = _native_review.on_logout(app)
    session.clear()
    if not review_revoked:
        return _private((jsonify(error="Signed out in this browser. Review session revocation could not be confirmed."), 503))
    return redirect(url_for("landing"))


@app.route("/login/<token>")
def login_by_token(token):
    """One-time login link for domain users (daughters). Token is 48h, single-use."""
    if _current_user():
        return redirect(url_for("dashboard"))
    try:
        user = _dauth.consume_login_token(token)
    except Exception:
        user = None
    if not user:
        return render_template("login.html",
                               error="This link has expired or has already been used. "
                                     "Contact Robert to get a new one."), 400
    session.permanent = True
    session["user"] = {
        "username": user["email"],
        "display_name": user["name"],
        "tier": "guest",
        "auth_id": user["id"],
    }
    return redirect(url_for("profile_password"))


def _email_has_guest_account(email: str) -> bool:
    """True if email already exists in guests.json (active or expired)."""
    return any(g.get("email", "").lower() == email.lower() for g in _auth.load_guests())


@app.route("/request-access", methods=["GET", "POST"])
def request_access():
    """Domain-specific access request form (hidden domain field)."""
    if _current_user():
        return redirect(url_for("dashboard"))

    domain = request.args.get("domain", "portuguese")
    error = None

    if request.method == "POST":
        display_name = request.form.get("display_name", "").strip()
        email        = request.form.get("email", "").strip().lower()
        reason       = request.form.get("reason", "").strip()
        domain       = request.form.get("domain", "portuguese")

        if not display_name:
            error = "Please enter your name."
        elif not email or "@" not in email:
            error = "Please enter a valid email address."
        else:
            # Only send verification email if the address doesn't already have an account.
            # Either way we show "Check your email" — never leak account existence.
            if not _email_has_guest_account(email):
                token = _auth.create_verification(email, display_name, reason, domain)
                verify_url = f"{_cfg.BASE_URL}/guest/verify/{token}"
                print(f"📧 Verification token for {email}: {token}")  # dev convenience
                _send_email(
                    to=email,
                    subject="Verify your mini-moi access request",
                    body=(
                        f"Hi {display_name},\n\n"
                        f"Click the link below to confirm your email and submit your access request:\n\n"
                        f"  {verify_url}\n\n"
                        f"This link expires in 24 hours. If you didn't request access, ignore this email.\n\n"
                        f"— mini-moi"
                    ),
                )
            return render_template("request_access.html", submitted=True, domain=domain)

    return render_template("request_access.html", error=error, domain=domain)


@app.route("/guest/verify/<token>")
def guest_verify_email(token):
    """Confirm an email address and queue the access request for Robert."""
    data = _auth.consume_verification(token)
    if not data:
        return render_template("verify_email.html", expired=True)
    row = _log_guest_request(data["name"], data["email"], data.get("reason", ""), domain=data.get("domain", "portuguese"))
    # Recorded only when this call inserted or re-opened the guild row (review B1); otherwise the direct send goes.
    _notices.after_create(
        "guest_access",
        _notices.record_guest(data["email"], guild=row, app=data.get("domain", "portuguese")) if row else None,
        lambda: _notify_telegram_new_request(data["name"], data["email"], domain=data.get("domain", "portuguese")),
        app=data.get("domain", "portuguese"), refs=("guild:",))
    print(f"✅ Email verified and request queued: {data['email']} ({data['name']})")
    return render_template("verify_email.html", verified=True, name=data["name"])


@app.route("/profile/password", methods=["GET", "POST"])
@_require_login
def profile_password():
    """Set or change password after first login via token."""
    user = _current_user()
    auth_id = user.get("auth_id")
    if not auth_id:
        return redirect(url_for("dashboard"))

    error = None
    success = False

    if request.method == "POST":
        password = request.form.get("password", "")
        confirm  = request.form.get("confirm", "")
        if len(password) < 8:
            error = "Password must be at least 8 characters."
        elif password != confirm:
            error = "Passwords do not match."
        else:
            try:
                _dauth.set_password(auth_id, password)
                success = True
            except Exception:
                error = "Could not save password — please try again."

    return render_template("profile_password.html", user=user, error=error, success=success)


@app.route("/register", methods=["GET", "POST"])
def register():
    """
    Self-service guest registration.
    Creates a pending account and notifies Robert via Telegram.
    """
    if _current_user():
        return redirect(url_for("dashboard"))

    error = None
    if request.method == "POST":
        display_name = request.form.get("display_name", "").strip()
        email        = request.form.get("email", "").strip().lower()
        password     = request.form.get("password", "")

        if not display_name:
            error = "Please enter your name."
        elif not email or "@" not in email:
            error = "Please enter a valid email address."
        elif len(password) < 8:
            error = "Password must be at least 8 characters."
        else:
            pending = _auth.create_pending(display_name, email, password)
            reason = request.form.get("reason", "").strip()
            row = _log_guest_request(display_name, email, reason)
            _notices.after_create(
                "guest_access", _notices.record_guest(email, pending=pending, guild=row),
                lambda: _notify_telegram_new_request(display_name, email),
                facts={"requested_at": pending.get("requested_at")},
                refs=("pending:",) + (("guild:",) if row else ()))
            return render_template("register.html", pending=True)

    return render_template("register.html", error=error)


def _notify_telegram_new_request(display_name: str, email: str, domain: str = "portuguese") -> None:
    """Fire a Telegram message to Robert when a new guest requests access."""
    try:
        token   = get_secret("TELEGRAM_BOT_TOKEN", "telegram", "polling_bot_token")
        chat_id = 8379221702
        text = (
            f"🔔 <b>Access Request</b>\n\n"
            f"<b>Name:</b> {display_name}\n"
            f"<b>Email:</b> {email}\n"
            f"<b>Domain:</b> {domain.title()}\n\n"
            f"Approve at:\n"
            f"{_cfg.BASE_URL}/guild/operate"
        )
        _requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": text, "parse_mode": "HTML",
                  "disable_web_page_preview": True},
            timeout=10,
        )
    except Exception as e:
        print(f"⚠️  Telegram notification failed: {e}")


# ── Dashboard ─────────────────────────────────────────────────────────────────

from minimoi_portal import handoff_exhibit as _exhibit


@app.get("/app/handoffs")
@_require_login
@_require_owner
def handoff_example():
    return _exhibit.page(_current_user(), _auth)


@app.route("/dashboard")
@_require_login
def dashboard():
    user = _current_user()
    return render_template(
        "dashboard.html",
        user=user,
        workspaces=workspace_navigation(user),
    )


# ── Curator proxy (owner + family only; guests get deep dive HTML only) ───────

@app.route("/app/curator")
@app.route("/app/curator/")
@_require_login
def curator_root():
    user = _current_user()
    if not can_access_workspace(user, "curator"):
        return render_template("access_denied.html", user=user), 403
    if user["tier"] == "guest":
        return _proxy.proxy_to(_cfg.CURATOR_BACKEND, "briefing", "/app/curator", user=user)
    return _proxy.proxy_to(_cfg.CURATOR_BACKEND, "/", "/app/curator", user=user)


@app.route("/app/curator/guest/feedback", methods=["POST"])
@_require_login
def curator_guest_feedback():
    """Portal-level guest feedback — /guest/feedback gets rewritten to this path by the proxy."""
    return guest_feedback()


@app.route("/app/curator/<path:path>", methods=["GET", "POST", "DELETE", "PATCH"])
@_require_login
def curator_proxy(path):
    user = _current_user()
    if not can_access_workspace(user, "curator"):
        return render_template("access_denied.html", user=user), 403
    if user["tier"] == "guest":
        # Allow briefing page, library, static assets, deep dive, and scan
        if path.startswith(("briefing", "curator_library", "interests/", "static/", "deepdive")):
            return _proxy.proxy_to(_cfg.CURATOR_BACKEND, path, "/app/curator", user=user)
        return redirect(url_for("curator_root"))
    return _proxy.proxy_to(_cfg.CURATOR_BACKEND, path, "/app/curator", user=user)


# ── Top-level Curator static-file passthroughs ────────────────────────────────
# Several links inside Curator pages are built via JS template literals or
# direct hrefs that land at the portal top-level (not under /app/curator/).
# These catch-alls forward them to the Curator backend transparently.

@app.route("/interests/<path:path>")
@_require_login
def interests_passthrough(path):
    user = _current_user()
    return _proxy.proxy_to(_cfg.CURATOR_BACKEND, "interests/" + path, "/app/curator", user=user)

# /research/* and /api/research/* — linked from JS-generated HTML in the
# briefing (Topics strip hrefs, Leanings links) which the proxy can't rewrite.
@app.route("/research", methods=["GET", "POST"])
@app.route("/research/", methods=["GET", "POST"])
@app.route("/research/<path:path>", methods=["GET", "POST", "DELETE", "PATCH"])
@_require_login
def research_passthrough(path=""):
    user = _current_user()
    sub = ("research/" + path) if path else "research"
    return _proxy.proxy_to(_cfg.CURATOR_BACKEND, sub, "/app/curator", user=user)

# /deepdive and /api/* — JS builds these as variable URLs so the proxy
# regex can't rewrite them; forward them straight to the Curator backend.
# proxy_to() already appends request.query_string automatically.
@app.route("/deepdive", methods=["GET"])
@_require_login
def deepdive_passthrough():
    user = _current_user()
    return _proxy.proxy_to(_cfg.CURATOR_BACKEND, "deepdive", "/app/curator", user=user)

@app.route("/feedback", methods=["GET", "POST"])
@_require_login
def feedback_passthrough():
    user = _current_user()
    return _proxy.proxy_to(_cfg.CURATOR_BACKEND, "feedback", "/app/curator", user=user)

@app.route("/api/<path:path>", methods=["GET", "POST", "DELETE", "PATCH"])
@_require_login
def api_passthrough(path):
    user = _current_user()
    return _proxy.proxy_to(_cfg.CURATOR_BACKEND, "api/" + path, "/app/curator", user=user)

# curator_priorities.html, curator_library.html, curator_intelligence.html,
# curator_index.html — linked directly from within Curator pages
_CURATOR_TOP_LEVEL = {
    "curator_priorities.html",
    "curator_library.html",
    "curator_intelligence.html",
    "curator_briefing.html",
    "curator_index.html",
}

# Phone push (#787): off unless MINIMOI_PUSH=on; off, nothing is registered and nothing runs. Registered before the
# catch-all below, so /sw.js and /manifest.webmanifest are served without a sign-in (a redirect breaks a service worker).
# Its owner POSTs take the Shop floor's or Confer's CSRF token ("cos_web_csrf" is COS_CSRF_SESSION_KEY, defined below).
from minimoi_portal import push as _push  # noqa: E402
from minimoi_portal.guild_ui.security import CSRF_SESSION_KEY as _GUILD_CSRF_SESSION_KEY  # noqa: E402
_push.install(app, os.environ, base_url=_cfg.BASE_URL, require_owner=_require_owner, current_user=_current_user,
              csrf_keys=(_GUILD_CSRF_SESSION_KEY, "cos_web_csrf"))


@app.route("/<path:filename>")
@_require_login
def curator_static_passthrough(filename):
    if filename in _CURATOR_TOP_LEVEL:
        user = _current_user()
        return _proxy.proxy_to(_cfg.CURATOR_BACKEND, filename, "/app/curator", user=user)
    from flask import abort
    abort(404)


# ── Chief of Staff proxy (owner only — no auth at CoS service layer yet) ─────
# Browser writes use the portal's write guard, the same one as the Shop floor
# API (minimoi_portal/csrf.py): the per-session token in X-CSRF-Token, a
# same-origin Sec-Fetch-Site, a matching Origin, and the expected content
# type (JSON; multipart for the audio upload). The token reaches Confer in
# its page bootstrap as <meta name="minimoi-csrf-token">. A write that fails
# the guard never reaches cos-scheduler. Reads are unchanged.

COS_CSRF_SESSION_KEY = "cos_web_csrf"
COS_CSRF_META = "minimoi-csrf-token"
_COS_MULTIPART_PATHS = {"ui/transcribe", "ui/upload"}
# Chief of Staff's direct voice (Spec 165 v0.3 §6.7): every route of hers is under this one prefix. Its POSTs are always
# CSRF-checked here and then given the verified-write marker, whatever MINIMOI_COS_WRITE_GUARD says; its reads need the
# owner only and are never cached. The portal needs no CoS flag: with her voice off, cos-scheduler has no such route.
COS_DIRECT_VOICE_PREFIX = "api/realtime-voice/direct/"


def _cos_write_guard_on() -> bool:
    """Whether /app/cos writes need the portal's CSRF token. The guard is paired with Confer's page script (domains/cos), which sends the
    token; production runs the earlier Confer script, which sends none, so production keeps the earlier contract until the two ship
    together (MINIMOI_COS_WRITE_GUARD=on turns it on there). A staging origin has the paired script and the guard on; the variable
    overrides either way."""
    flag = os.environ.get("MINIMOI_COS_WRITE_GUARD")
    if flag is not None and flag.strip():
        return flag.strip().lower() in _guild_mounts.FLAG_VALUES_ON
    return _guild_mounts.is_staging_origin(_cfg.BASE_URL, os.environ)


def _cos_page_meta():
    """Confer always renders the CSRF meta tag (Spec 165 v0.3 §6.7): her direct voice's writes are always checked, so the
    page must always have the token. Where the legacy guard is off, nothing else reads it: the earlier page script sends
    none and its writes are forwarded as before."""
    return {COS_CSRF_META: _csrf.token(COS_CSRF_SESSION_KEY)}


def _cos_write_refused(path: str):
    """None when this /app/cos write may be forwarded; otherwise the 403."""
    kind = _csrf.MULTIPART if path.strip("/") in _COS_MULTIPART_PATHS else _csrf.JSON
    why = _csrf.refusal(COS_CSRF_SESSION_KEY, _cfg.BASE_URL, content=kind)
    if not why:
        return None
    message = f"This request could not be verified ({why}). Reload the page and try again."
    return jsonify({"error": "csrf", "message": message, "reply": message}), 403


# Work cards in CoS Actions (B4, Blue Lantern 5 Nov): Robert approves or declines the work MC delegated where he works
# with CoS, not on a separate Guild page. Served by the portal itself (never forwarded to cos-scheduler): the owner gate,
# then for a decision the same CoS write guard as Actions (token, same origin, JSON); then the reviewed admission logic
# (guild_ui.tasks_owner_api), which signs each task-service call for this owner over its exact bytes and approves only
# the card digest the page showed, once, for 15 minutes. Nothing here can approve without his click.
_WORK_CARD_DECISIONS = {"approve": "admit", "decline": "decline_admission"}


from minimoi_portal import cos_progress as _cos_progress


@app.route("/app/cos/review-progress", methods=["GET"])
@_require_owner
def cos_review_progress():
    principal = (_current_user() or {}).get("username")
    if not _cos_progress.enabled() or not principal or principal != os.getenv("MINIMOI_MC_TOOLS_PRINCIPAL"):
        return _private((jsonify(error="not_found"), 404))
    try:
        if request.args.get("recent") == "1":
            return _private(jsonify(requests=_cos_progress.recent(app.extensions[_guild_mounts.NEXT_NAME], principal)))
        if "request" in request.args:
            config = app.extensions[_guild_mounts.NEXT_NAME]
            result = _cos_progress.lookup(config, principal, request.args["request"])
            if result is None:
                return _private((jsonify(error="not_found"), 404))
        else:
            result = _cos_progress.replica()
        return _private(jsonify(result))
    except Exception:
        return _private((jsonify(error="progress_unavailable"), 503))


@app.route("/app/cos/work-cards", methods=["GET"])
@_require_owner
def cos_work_cards():
    from minimoi_portal.guild_ui import tasks_owner_api as _tasks_owner
    response = make_response(_tasks_owner.admissions(user=_current_user()))
    response.headers["Cache-Control"] = "no-store, private"
    return response


@app.route("/app/cos/work-cards/<decision>", methods=["POST"])
@_require_owner
def cos_work_card_decision(decision):
    from minimoi_portal.guild_ui import tasks_owner_api as _tasks_owner
    action = _WORK_CARD_DECISIONS.get(decision)
    if action is None:
        return jsonify({"error": "not_found", "message": "No such decision."}), 404
    if request.content_length is None or request.content_length > 4096:
        return jsonify({"error": "invalid", "message": "Send one work card decision."}), 413
    refused = _cos_write_refused("work-cards")
    if refused is not None:
        return refused
    body = request.get_json(silent=True)
    response = make_response(_tasks_owner.decide_admission(action, body, user=_current_user()))
    response.headers["Cache-Control"] = "no-store, private"
    return response


# Task proposals in the CoS chat (1.2 Beta): the same reviewed confirm and decline as the Guild task view, behind the same
# gates as work cards above. Nothing here can confirm without his click on the exact proposal shown.
_PROPOSAL_DECISIONS = {"confirm": "confirm", "decline": "decline"}


@app.route("/app/cos/task-proposals", methods=["GET"])
@_require_owner
def cos_task_proposals():
    from minimoi_portal.guild_ui import tasks_owner_api as _tasks_owner
    response = make_response(_tasks_owner.cos_proposals(user=_current_user()))
    response.headers["Cache-Control"] = "no-store, private"
    return response


@app.route("/app/cos/task-proposals/<decision>", methods=["POST"])
@_require_owner
def cos_task_proposal_decision(decision):
    from minimoi_portal.guild_ui import tasks_owner_api as _tasks_owner
    action = _PROPOSAL_DECISIONS.get(decision)
    if action is None:
        return jsonify({"error": "not_found", "message": "No such decision."}), 404
    if request.content_length is None or request.content_length > 4096:
        return jsonify({"error": "invalid", "message": "Send one proposal decision."}), 413
    refused = _cos_write_refused("task-proposals")
    if refused is not None:
        return refused
    body = request.get_json(silent=True)
    response = make_response(_tasks_owner.decide_proposal(action, body, user=_current_user()))
    response.headers["Cache-Control"] = "no-store, private"
    return response


@app.route("/app/cos")
@app.route("/app/cos/")
@_require_owner
def cos_root():
    user = _current_user()
    return _proxy.proxy_to(_cfg.COS_BACKEND, "ui", "/app/cos", user=user, head_meta=_cos_page_meta(),
                           head_tags=_cos_progress.tags(_push.head_tags()))


@app.route("/app/cos/<path:path>", methods=["GET", "POST"])
@_require_owner
def cos_proxy(path):
    user = _current_user()
    if path.startswith("internal/cos/v1/native-review/"):
        return _private((jsonify(error="not_found"), 404))
    direct_voice = path.strip("/").startswith(COS_DIRECT_VOICE_PREFIX)
    if request.method != "GET":
        managed_voice = path.strip("/").startswith("api/realtime-voice/managed/")
        in_flight = path.strip("/").startswith("ui/api/in-flight/")      # In flight's writes reach the CoS store
        refused = (_cos_write_refused(path)
                   if (_cos_write_guard_on() or managed_voice or direct_voice or in_flight) else None)
        if refused is not None:
            return refused
        # F3: every owner write reaching CoS carries the portal's signed assertion, made here after the owner gate
        # (and, for voice and In flight, the CSRF gate). CoS refuses any write without one (default deny).
        # Proxy forwarding strips every browser-supplied X-Minimoi-* and X-Portal-* value first.
        answer = _proxy.proxy_to(_cfg.COS_BACKEND, path, "/app/cos", user=user, verified_cos_voice_write=True)
        return _private(answer) if direct_voice else answer
    answer = _proxy.proxy_to(_cfg.COS_BACKEND, path, "/app/cos", user=user, head_meta=_cos_page_meta(),
                             head_tags=_cos_progress.tags(_push.head_tags()))
    return _private(answer) if direct_voice else answer


def _private(answer):
    """Her direct-voice answers are the owner's own records: never stored by any cache (§6.7)."""
    response = make_response(answer)
    response.headers["Cache-Control"] = "no-store, private"
    return response


# ── IoT Connect reference demo (owner only in v0.9 — Spec #154 §4.1) ────────
# IoT Connect is the Guild / Prototype Lab reference demo, launched from
# Guild → Experiment. It is a separately bounded application stack (see
# docker-compose.iotconnect.prod.yml), proxied here under /app/iotconnect.
# Identity boundary (Spec #154 §4.3): the portal authenticates the session,
# strips any client-supplied X-Minimoi-* (done for every backend) AND the
# app's local X-Demo-* persona headers, then forwards its own verified
# X-Minimoi-* identity. The hosted app runs in minimoi_proxy mode and maps
# only the owner to its administrator / customer-persona capabilities.
# No guest, admin-tier, domain-grant, or share-link access in this release.
# Base-path contract (Spec #154 §5): the hosted app runs with
# IOTCONNECT_ROOT_PATH=/app/iotconnect and emits prefixed URLs; the portal
# forwards the full prefixed path (forward_prefix) and its rewrite pass is
# idempotent, so nothing is double-prefixed and static mounts resolve.

_IOTCONNECT_STRIP = ("x-demo-",)


@app.route("/app/iotconnect")
@app.route("/app/iotconnect/")
@_require_owner
def iotconnect_root():
    user = _current_user()
    return _proxy.proxy_to(_cfg.IOTCONNECT_BACKEND, "/", "/app/iotconnect",
                           user=user, strip_header_prefixes=_IOTCONNECT_STRIP,
                           forward_prefix=True)


@app.route("/app/iotconnect/<path:path>", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
@_require_owner
def iotconnect_proxy(path):
    user = _current_user()
    return _proxy.proxy_to(_cfg.IOTCONNECT_BACKEND, path, "/app/iotconnect",
                           user=user, strip_header_prefixes=_IOTCONNECT_STRIP,
                           forward_prefix=True)


# Retired /app/connecthq path — kept for exactly one release as a permanent
# redirect so bookmarks and the previous release's emitted URLs still land.
# Nothing is proxied here: the request is redirected to the same path under
# /app/iotconnect with its query string intact, and the real route does the
# authentication and proxying.

@app.route("/app/connecthq")
@app.route("/app/connecthq/")
@app.route("/app/connecthq/<path:path>",
           methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
def connecthq_legacy_redirect(path=""):
    target = _cfg.HOSTED_PORTAL_PATH + (f"/{path}" if path else "")
    if request.query_string:
        target = f"{target}?{request.query_string.decode('utf-8', 'ignore')}"
    return redirect(target, code=301)


# ── Mein Deutsch proxy (owner + family full; guest: lesen only, no admin) ────

@app.route("/app/german")
@app.route("/app/german/")
@_require_login
def german_root():
    user = _current_user()
    # German is owner+family (full) / guest (restricted) — not domain-access
    # gated. auth_id alone isn't a valid signal here: owner/admin now get a
    # real auth_id too (from the A3 identity migration), so checking tier
    # instead of "has auth_id" avoids denying the owner. This is meant to
    # keep out Portuguese-only one-time-link guests (tier=guest, auth_id
    # set, no German access intended).
    if not can_access_workspace(user, "german"):
        return render_template("access_denied.html", user=user), 403
    return _proxy.proxy_to(_cfg.GERMAN_BACKEND, "/", "/app/german", user=user)


@app.route("/app/german/<path:path>", methods=["GET", "POST"])
@_require_login
def german_proxy(path):
    user = _current_user()
    # See german_root above — tier check, not raw auth_id presence.
    if not can_access_workspace(user, "german"):
        return render_template("access_denied.html", user=user), 403
    # Portal-level admin paths — pass through to portal, not the domain server
    if path in ("admin/guests", "admin/reset-password"):
        return redirect(url_for("admin_guests"))
    if user["tier"] == "guest":
        _GUEST_ALLOWED = ("lesen", "schreiben", "woerter", "archiv", "gesprache", "static/", "api/")
        if path.startswith("admin"):
            return render_template("guest_restricted.html", section="Admin")
        if not any(path.startswith(p) for p in _GUEST_ALLOWED):
            return render_template("guest_restricted.html", section="this section")
    return _proxy.proxy_to(_cfg.GERMAN_BACKEND, path, "/app/german", user=user)


# ── Guest briefing view ───────────────────────────────────────────────────────

@app.route("/guest/briefing")
@_require_login
def guest_briefing():
    """Redirect legacy /guest/briefing URL to the unified curator briefing."""
    return redirect(url_for("curator_root"))

def _guest_briefing_legacy():
    """Kept for reference — was the old guest-only briefing page."""
    user = _current_user()
    if user.get("auth_id"):
        return render_template("access_denied.html", user=user), 403

    latest_file = REPO_DIR / "data" / "curator" / "curator_latest.json"
    articles = []
    briefing_date = None

    if latest_file.exists():
        try:
            data = json.loads(latest_file.read_text())
            raw = data if isinstance(data, list) else data.get("articles", [])
            for a in raw[:20]:
                articles.append({
                    "hash_id":  a.get("hash_id", ""),
                    "rank":     a.get("rank", ""),
                    "title":    a.get("title", ""),
                    "url":      a.get("url", a.get("link", "")),
                    "source":   a.get("source", ""),
                    "category": a.get("category", ""),
                    "summary":  a.get("summary", ""),
                })
            briefing_date = data.get("date") if isinstance(data, dict) else None
        except Exception:
            pass

    # Load this guest's existing feedback so buttons show correct state
    user_feedback = _gdata.get_user_feedback(user["username"])

    return render_template(
        "guest_briefing.html",
        user=user,
        articles=articles,
        briefing_date=briefing_date,
        user_feedback=user_feedback,
    )


# ── Guest interaction API ─────────────────────────────────────────────────────

@app.route("/guest/feedback", methods=["POST"])
@_require_login
def guest_feedback():
    """Like, dislike, or save an article. Returns updated state."""
    user = _current_user()
    if user.get("auth_id"):
        return jsonify({"error": "Forbidden"}), 403
    body = request.get_json(silent=True) or {}
    hash_id = body.get("hash_id", "").strip()
    action  = body.get("action", "").strip()

    if not hash_id or action not in ("like", "dislike", "save"):
        return jsonify({"error": "Invalid request"}), 400

    state = _gdata.record_feedback(user["username"], hash_id, action)
    return jsonify({"success": True, "message": f"Article {action}d", **state})


@app.route("/guest/comment", methods=["POST"])
@_require_login
def guest_comment():
    """Add a comment on an article."""
    user = _current_user()
    if user.get("auth_id"):
        return jsonify({"error": "Forbidden"}), 403
    body = request.get_json(silent=True) or {}
    hash_id = body.get("hash_id", "").strip()
    text    = body.get("text", "").strip()

    if not hash_id or not text:
        return jsonify({"error": "Invalid request"}), 400

    comment = _gdata.add_comment(user["username"], user["display_name"], hash_id, text)
    return jsonify({"success": True, "comment": comment})


@app.route("/guest/deep-dive", methods=["POST"])
@_require_login
def guest_deep_dive():
    """
    Trigger a fresh deep dive for an article.
    Calls the Curator backend's /deepdive endpoint.
    Takes ~30-60s — the browser waits (threaded Flask handles concurrent requests).
    Returns {success, html_path} on completion.
    """
    user = _current_user()
    if user.get("auth_id"):
        return jsonify({"error": "Forbidden"}), 403
    body = request.get_json(silent=True) or {}
    hash_id = body.get("hash_id", "").strip()
    title   = body.get("title", "").strip()
    summary = body.get("summary", "").strip()

    if not hash_id:
        return jsonify({"success": False, "message": "Missing article ID"}), 400

    # Build interest string from article metadata
    interest = f"Deep dive on: {title}"
    if summary:
        interest += f". Context: {summary[:300]}"

    try:
        resp = _requests.get(
            f"{_cfg.CURATOR_BACKEND}/deepdive",
            params={"hash_id": hash_id, "interest": interest},
            timeout=90,
        )
        result = resp.json()
        if result.get("success") and result.get("html_path"):
            return jsonify({"success": True, "html_path": result["html_path"]})
        return jsonify({
            "success": False,
            "message": result.get("message", "Deep dive did not complete"),
        })
    except _requests.exceptions.Timeout:
        return jsonify({"success": False, "message": "Timed out — try again"}), 504
    except Exception as e:
        return jsonify({"success": False, "message": str(e)}), 500


# ── Admin: guest management (owner only) ──────────────────────────────────────

@app.route("/admin/guests")
@_require_owner
def admin_guests():
    guests  = _auth.list_guests()
    pending = _auth.load_pending()
    users   = _auth.load_users()
    # All accounts for the password reset dropdown: permanent users first, then active guests
    all_accounts = (
        [{"username": u["username"], "label": f"{u.get('display_name', u['username'])} ({u.get('email', u['username'])}) — {u['tier']}"} for u in users]
        + [{"username": g["username"], "label": f"{g.get('display_name', g['username'])} ({g['username']}) — guest"} for g in guests if not g.get("expired")]
    )
    reset_requests = _auth.load_reset_requests()
    return render_template("admin_guests.html", user=_current_user(),
                           guests=guests, pending=pending, users=users,
                           all_accounts=all_accounts, reset_requests=reset_requests)


@app.route("/admin/reset-requests/approve/<req_id>", methods=["POST"])
@_require_owner
def admin_reset_request_approve(req_id):
    import secrets as _secrets
    req = next((r for r in _auth.load_reset_requests() if r["id"] == req_id), None)
    if not req:
        flash("Reset request expired or not found.", "error")
        return redirect(url_for("admin_guests"))

    # Block if account is expired — must renew from Operate first
    guest = next((g for g in _auth.list_guests() if g["username"] == req["username"]), None)
    if guest and guest.get("expired"):
        flash(f"Account for {req['email']} is expired — renew it from Operate before sending a password.", "error")
        return redirect(url_for("admin_guests"))

    if not _auth.consume_reset_request(req_id):
        flash("Reset request expired.", "error")
        return redirect(url_for("admin_guests"))

    temp_pw = _secrets.token_urlsafe(8)
    username = req["username"]
    if not _auth.reset_user_password(username, temp_pw):
        _auth.reset_guest_password(username, temp_pw)
    _auth.set_must_change_password(username)

    name = req.get("display_name", "")
    body = f"""Hi {name},

Your temporary password for mini-moi is:

  {temp_pw}

Sign in at {_cfg.BASE_URL}/login — you'll be asked to set a new password immediately after logging in.

mini-moi
"""
    _send_email(req["email"], "Your temporary mini-moi password", body)
    flash(f"Temporary password sent to {req['email']}.", "success")
    return redirect(url_for("admin_guests"))


@app.route("/admin/reset-requests/dismiss/<req_id>", methods=["POST"])
@_require_owner
def admin_reset_request_dismiss(req_id):
    _auth.consume_reset_request(req_id)
    flash("Reset request dismissed.", "success")
    return redirect(url_for("admin_guests"))


@app.route("/admin/guests/approve/<token>", methods=["POST"])
@_require_owner
def admin_guests_approve(token):
    guest = _auth.approve_pending(token)
    if guest:
        email_sent = _send_approval_email(guest)
        _notify_telegram_approved(guest, email_sent=email_sent)
    return redirect(url_for("admin_guests"))


def _notify_telegram_reset_request(display_name: str, email: str) -> None:
    """Notify Robert that a guest requested a password reset."""
    try:
        token   = get_secret("TELEGRAM_BOT_TOKEN", "telegram", "polling_bot_token")
        chat_id = 8379221702
        guest   = next((g for g in _auth.list_guests()
                        if g.get("email", "").lower() == email.lower()), None)
        expired_flag = "\n⚠️ <b>EXPIRED ACCOUNT</b> — renew before sending password" if guest and guest.get("expired") else ""
        text = (
            f"🔑 <b>Password reset request</b>\n\n"
            f"<b>Name:</b> {display_name}\n"
            f"<b>Email:</b> {email}"
            f"{expired_flag}\n\n"
            f"Approve at:\n{_cfg.BASE_URL}/guild/operate"
        )
        _requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": text, "parse_mode": "HTML",
                  "disable_web_page_preview": True},
            timeout=10,
        )
    except Exception as e:
        print(f"⚠️  Telegram reset notification failed: {e}")


def _notify_telegram_approved(guest: dict, email_sent: bool = True, temp_password: str = "") -> None:
    """Fire a Telegram reminder to Robert when he approves a guest.

    email_sent reflects what actually happened — this message used to
    unconditionally claim "Approval email sent" even when the SMTP send
    had failed, giving Robert false confidence the guest could log in
    rather than no signal at all. When it failed and a temp password
    exists (Guild Grant path), include it so Robert can share it directly.
    """
    try:
        token   = get_secret("TELEGRAM_BOT_TOKEN", "telegram", "polling_bot_token")
        chat_id = 8379221702
        name    = guest.get("display_name", "Guest")
        email   = guest.get("email", "(no email)")
        if email_sent:
            status_line = "Approval email sent — they can now sign in at minimoi.ai"
        elif temp_password:
            status_line = (
                f"⚠️ Approval email FAILED to send — share this temporary "
                f"password with them directly: <code>{temp_password}</code>"
            )
        else:
            status_line = "⚠️ Approval email FAILED to send — let them know their access was approved another way"
        text = (
            f"✅ <b>Guest approved: {name}</b>\n\n"
            f"<b>Email:</b> {email}\n\n"
            f"{status_line}"
        )
        _requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": text, "parse_mode": "HTML"},
            timeout=10,
        )
    except Exception as e:
        print(f"⚠️  Telegram approval notification failed: {e}")


def _send_email(to: str, subject: str, body: str) -> bool:
    """Send via Zoho SMTP. All settings from config — no hardcoded values.

    Returns whether the send actually succeeded — every failure mode here
    (missing SMTP password, auth failure, connection error) used to be
    swallowed and reported identically to success at the call site, so a
    guest-approval Telegram notification could confidently claim "email
    sent" when it never left the server.
    """
    import smtplib, ssl
    from email.mime.text import MIMEText

    try:
        smtp_password = (
            os.environ.get("SMTP_PASSWORD")
            or get_secret("ZOHO_SMTP_PASSWORD", "zoho_smtp", "no-reply")
        )
        if not smtp_password:
            print("⚠️  SMTP password not found")
            return False

        msg = MIMEText(body)
        msg["Subject"] = subject
        msg["From"]    = _cfg.SMTP_FROM
        msg["To"]      = to

        ctx = ssl.create_default_context()
        with smtplib.SMTP_SSL(_cfg.SMTP_HOST, _cfg.SMTP_PORT, context=ctx) as smtp:
            smtp.login(_cfg.SMTP_USER, smtp_password)
            smtp.send_message(msg)

        print(f"✅ Email sent to {to}")
        return True
    except Exception as e:
        print(f"⚠️  Email failed: {e}")
        return False


def _send_approval_email(guest: dict, temp_password: str = "") -> bool:
    """Send a guest approval email from no-reply@minimoi.ai via Zoho.

    Returns whether it actually sent — see _send_email.
    """
    to_email = guest.get("email", "")
    if not to_email:
        return False
    name = guest.get("display_name", "there")
    if temp_password:
        pw_line = f"Your temporary password is: {temp_password}\n\nPlease change it after you log in."
    else:
        pw_line = "Use the email address and password you chose when you registered."
    body = f"""Hi {name},

Your access to mini-moi has been approved! You can sign in now at:

  {_cfg.BASE_URL}/login

{pw_line}

Welcome,
Robert
"""
    return _send_email(to_email, "You're in — mini-moi access approved", body)


# MC's invite tool delivers a Confirmed invite's one-time password exactly as the Operate grant path does
# (guild_ui/mc_tools_wiring.py): the approval email, and the owner's Telegram notice.
app.extensions["mc_invite_delivery"] = (_send_approval_email, _notify_telegram_approved)


def _send_login_link_email(email: str, name: str, token: str) -> bool:
    """Send one-time login link via AWS SES. Returns True on success."""
    from utils.role import is_production
    link = f"{_cfg.BASE_URL}/login/{token}"
    try:
        import boto3
        ses = boto3.client("ses", region_name="us-east-1")
        ses.send_email(
            Source="noreply@minimoi.ai",
            Destination={"ToAddresses": [email]},
            Message={
                "Subject": {"Data": "Your mini-moi access is ready"},
                "Body": {
                    "Text": {"Data": (
                        f"Hi {name},\n\n"
                        f"Your access has been approved.\n\n"
                        f"Click here to log in (link expires in 48 hours):\n"
                        f"{link}\n\n"
                        f"You'll be able to set your password after logging in.\n\n"
                        f"mini-moi"
                    )}
                },
            },
        )
        return True
    except Exception as e:
        print(f"⚠️  SES login link email failed: {e}", flush=True)
        if not is_production():
            print(f"🔗 DEV login link: {link}", flush=True)
        return False


@app.route("/admin/guests/reject/<token>", methods=["POST"])
@_require_owner
def admin_guests_reject(token):
    _auth.reject_pending(token)
    return redirect(url_for("admin_guests"))


@app.route("/admin/guests/create", methods=["POST"])
@_require_owner
def admin_guests_create():
    display_name = request.form.get("display_name", "Guest").strip()
    password     = request.form.get("password", "").strip()
    expires_days = max(1, int(request.form.get("expires_days", 7) or 7))

    if not password:
        return redirect(url_for("admin_guests"))

    expires_at = (datetime.now(timezone.utc) + timedelta(days=expires_days)).isoformat()
    guest = _auth.create_guest(display_name, expires_at, password)
    return render_template(
        "admin_guests.html",
        user=_current_user(),
        guests=_auth.list_guests(),
        new_guest=guest,
        new_password=password,
    )


@app.route("/admin/guests/revoke/<username>", methods=["POST"])
@_require_owner
def admin_guests_revoke(username):
    _auth.revoke_guest(username)
    return redirect(url_for("admin_guests"))


@app.route("/admin/guests/extend/<username>", methods=["POST"])
@_require_owner
def admin_guests_extend(username):
    days = int(request.form.get("days", 7))
    _auth.extend_guest(username, days=days)
    return redirect(url_for("admin_guests"))


@app.route("/admin/reset-password", methods=["POST"])
@_require_owner
def admin_reset_password():
    target   = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    confirm  = request.form.get("confirm", "")

    if not target:
        flash("Select a user.", "error")
        return redirect(url_for("admin_guests"))
    if password != confirm:
        flash("Passwords do not match.", "error")
        return redirect(url_for("admin_guests"))
    if len(password) < 8:
        flash("Password must be at least 8 characters.", "error")
        return redirect(url_for("admin_guests"))

    # Check permanent users first, then active guests
    users       = _auth.load_users()
    target_user = next((u for u in users if u["username"] == target), None)
    if target_user:
        _auth.reset_user_password(target, password)
    else:
        guests      = _auth.load_guests()
        target_user = next((g for g in guests if g["username"] == target), None)
        if not target_user:
            flash("User not found.", "error")
            return redirect(url_for("admin_guests"))
        _auth.reset_guest_password(target, password)

    name = target_user.get("display_name", target)
    flash(f"Password updated for {name}.", "success")
    return redirect(url_for("admin_guests"))


@app.route("/account/password", methods=["GET", "POST"])
@_require_login
def account_password():
    user = _current_user()
    forced = bool(request.args.get("forced"))
    if request.method == "GET":
        return render_template("account_password.html", user=user, forced=forced)

    current_pw = request.form.get("current_password", "")
    new_pw     = request.form.get("password", "")
    confirm    = request.form.get("confirm", "")
    forced     = request.form.get("forced") == "1"

    if new_pw != confirm:
        flash("New passwords do not match.", "error")
        return render_template("account_password.html", user=user, forced=forced)
    if len(new_pw) < 8:
        flash("Password must be at least 8 characters.", "error")
        return render_template("account_password.html", user=user, forced=forced)

    # Skip current-password check when using a forced temp password
    if not forced:
        verified, err = _auth.authenticate(user["username"], current_pw)
        if not verified:
            flash("Current password is incorrect.", "error")
            return render_template("account_password.html", user=user, forced=forced)

    # Update in whichever store the user lives in
    if not _auth.reset_user_password(user["username"], new_pw):
        _auth.reset_guest_password(user["username"], new_pw)

    _auth.clear_must_change_password(user["username"])
    flash("Password updated.", "success")
    return redirect(url_for("dashboard"))


# ── Guild domain (owner-only) ─────────────────────────────────────────────────

@app.template_filter('score_color')
def score_color(score):
    """Color-code opportunity fit scores using the Curator palette."""
    try:
        s = float(score)
        if s >= 8.0: return '#8b5e2a'
        if s >= 6.0: return '#b8860b'
    except (TypeError, ValueError):
        pass
    return '#9e9080'


# File-first build queue — source of truth for UI; DB is analytics/archive only.
# Every write goes through domains/guild/queue_store.py (lock, unchanged-check,
# atomic replace, read-back, receipt); there is no plain writer in the portal.
from domains.guild import queue_store as _qstore  # noqa: E402

# Read-only fallback when GUILD_QUEUE_PATH is unset: the repository copy, shown
# with a "Save is off" notice. The store refuses writes in that case (M2).
_BQ_REPO_COPY = Path(__file__).parent.parent / "data" / "guild" / "build_queue.json"
_GUILD_QUEUE_PATH = _cfg.GUILD_QUEUE_PATH
_BUILD_QUEUE_STATUSES = _qstore.STATUSES   # includes rework (Guild 1.1 slice 2, spec §4.2)
_BUILD_QUEUE_ACTIVE_STATUSES = ("spec_ready", "in_build")


def _bq_read_path() -> Path:
    return Path(_GUILD_QUEUE_PATH) if _GUILD_QUEUE_PATH else _BQ_REPO_COPY


def _queue_store() -> "_qstore.QueueStore":
    return _qstore.QueueStore(_GUILD_QUEUE_PATH)


def _read_build_queue() -> tuple[list, str | None]:
    """Validating read for the queue pages: ``(items, None)``, or ``([], why)``
    when the file is missing, unreadable or corrupt. The pages then show the
    queue as UNKNOWN, never as an empty queue with zero items."""
    try:
        items = _qstore.QueueStore(str(_bq_read_path())).read_items()
    except _qstore.QueueUnavailable as exc:
        return [], str(exc)
    except OSError as exc:
        return [], f"the queue file could not be opened ({_qstore.reason_class(exc)})"
    if not all(isinstance(item, dict) for item in items):
        return [], "the queue file has an entry that is not an item"
    return items, None


def _queue_state(unreadable: str | None = None) -> dict:
    """Where the queue pages read from, whether Save is on, open Checks, and
    whether the queue file could be read at all."""
    store = _queue_store()
    problem = store.write_problem()
    checks, checks_unreadable = [], False
    if _GUILD_QUEUE_PATH:
        try:
            checks = store.unresolved_checks()
        except OSError:
            checks_unreadable = True
    return {
        "writable": problem is None,
        "reason": problem,
        "source": "live" if _GUILD_QUEUE_PATH else "repository copy",
        "checks": checks,
        "checks_unreadable": checks_unreadable,
        "unreadable": unreadable,
    }


def _queue_csrf_token() -> str:
    token = session.get("queue_csrf")
    if not token:
        token = secrets.token_urlsafe(24)
        session["queue_csrf"] = token
    return token


def _queue_csrf_ok() -> bool:
    token = session.get("queue_csrf")
    sent = request.form.get("csrf_token", "")
    return bool(token) and secrets.compare_digest(sent, token)


app.jinja_env.globals.update(
    queue_item_digest=_qstore.item_digest,
    queue_csrf_token=_queue_csrf_token,
    queue_idempotency_key=lambda: secrets.token_hex(12),
)

# Fixed sentences only: the redirect carries a result code, an item id and a
# receipt id, never user text (spec §6.4).
_QUEUE_BANNERS = {
    "saved": ("ok", "Saved · verified · receipt {receipt}"),
    "conflict": ("warn", "#{item} changed since you opened it. Here is the current state; Save again if you still want it"),
    "busy": ("warn", "Another save is in progress. Nothing was changed. Try again in a moment"),
    "uncertain": ("bad", "Save not verified — check #{item}."),
    "unavailable": ("bad", "The queue can't be read, so nothing was saved"),
    "refused": ("bad", "Save is off on this portal: the live queue folder is not attached. Nothing was saved"),
    "stale": ("warn", "This page was out of date; reload and try again"),
    "csrf": ("warn", "This form could not be verified; reload the page and try again. Nothing was changed"),
    "not_found": ("warn", "#{item} is not in the queue. Nothing was saved"),
    "failed": ("bad", "The queue could not be written, so nothing was saved. The live queue is unchanged"),
    "idempotency_mismatch": ("warn", "This form was already used to save a different change. Nothing was saved; reload the page and try again"),
    "invalid": ("warn", "That change is not allowed. Nothing was saved"),
    "unchanged": ("ok", "Nothing changed on #{item}, so nothing was saved"),
    # No stage was chosen: clearing blocked/rework whose stage was never
    # recorded, or an item whose stored status is not one the page knows.
    "pick_stage": ("warn", "Choose a stage for #{item}: the stage before blocked or rework was never recorded. Nothing was saved"),
    "pick_stage_unknown": ("warn", "Choose a stage for #{item}: its stored status is not a stage the page knows. Nothing was saved"),
    "checked": ("ok", "Marked checked"),
}
_QUEUE_RESULT_PARAMS = ("save", "receipt", "item", "audit")
# Shown instead of "Saved · verified" when the link's receipt is not a
# completed Save in the journal (a hand-made or stale link): neutral, no claim.
_QUEUE_UNCONFIRMED = ("warn", "This link's Save result could not be confirmed in the journal, so no result is shown")


def _queue_banner() -> dict | None:
    import re
    code = request.args.get("save", "")
    if code not in _QUEUE_BANNERS:
        return None
    kind, text = _QUEUE_BANNERS[code]
    item = request.args.get("item", "")
    # ASCII digits only: str.isdigit() and \d accept Unicode digits such as
    # "²", which int() rejects (review R1).
    item = item if re.fullmatch(r"[0-9]{1,9}", item) else "?"
    receipt = request.args.get("receipt", "")
    if not re.fullmatch(r"q-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{6}", receipt):
        receipt = "?"
    audit_failed = False
    if code == "saved":
        # "Saved · verified" only for a receipt the journal shows as completed
        # for this item; the URL alone proves nothing (review S4).
        found = None
        if receipt != "?" and item != "?":
            found = _queue_store().find_receipt(receipt, int(item))
        if found is None:
            kind, text = _QUEUE_UNCONFIRMED
            return {"kind": kind, "text": text}
        audit_failed = found.get("audit") == "failed"
    text = text.format(item=item, receipt=receipt)
    if audit_failed:
        text += " · history not recorded"
    return {"kind": kind, "text": text}


def _queue_redirect(code: str, item_id: int | None = None,
                    receipt: str | None = None, audit: str | None = None):
    """Back to the page the form came from, with the result.

    Only the referrer's path and query are reused, and only under /guild/build,
    so the redirect is always relative to this site (the Host header behind
    nginx or the tunnel need not match the browser's)."""
    from urllib.parse import parse_qsl, urlencode, urlparse
    ref = urlparse(request.referrer or "")
    if ref.path.startswith("/guild/build"):
        path = ref.path
        query = [(k, v) for k, v in parse_qsl(ref.query) if k not in _QUEUE_RESULT_PARAMS]
    else:
        path, query = url_for("guild_build"), []
    query.append(("save", code))
    if item_id is not None:
        query.append(("item", str(item_id)))
    if receipt:
        query.append(("receipt", receipt))
    if audit == "failed":
        query.append(("audit", "failed"))
    return redirect(path + "?" + urlencode(query))


def _queue_audit_insert(item_id: int, from_status, to_status, note) -> str:
    """Best-effort audit row, bounded to ~2 s. The queue store reports and logs
    a failure beside the receipt; it is never a condition of "saved"."""
    db_url = os.environ.get("DATABASE_URL")
    if not db_url:
        return "skipped"
    import psycopg2
    conn = psycopg2.connect(db_url, connect_timeout=2, options="-c statement_timeout=2000")
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO guild.design_log_transitions "
                "(design_log_id, from_status, to_status, triggered_by, reason) "
                "VALUES (%s,%s,%s,'robert',%s)",
                (item_id, from_status, to_status, note),
            )
        conn.commit()
    finally:
        conn.close()
    return "ok"


def _guild_db_query(sql, params=None):
    """Run a SELECT against the personal_agents DB. Returns list of dicts."""
    import psycopg2, psycopg2.extras
    db_url = os.environ["DATABASE_URL"]
    conn = psycopg2.connect(db_url, cursor_factory=psycopg2.extras.RealDictCursor)
    with conn.cursor() as cur:
        cur.execute(sql, params or [])
        rows = list(cur.fetchall())
    conn.close()
    return rows


def _guild_db_execute(sql, params=None, *, returning=False):
    """Run an INSERT/UPDATE/DELETE against the personal_agents DB. With ``returning``, the rows its RETURNING gave."""
    import psycopg2
    db_url = os.environ["DATABASE_URL"]
    conn = psycopg2.connect(db_url)
    with conn.cursor() as cur:
        cur.execute(sql, params or [])
        rows = cur.fetchall() if returning else None
    conn.commit()
    conn.close()
    return rows


def _career_deadline(career_focus: dict) -> str:
    """Format the deadline from cos_context career_focus for display."""
    raw = career_focus.get("deadline", "")
    if not raw:
        return ""
    try:
        from datetime import datetime
        return datetime.strptime(raw, "%Y-%m-%d").strftime("%b %-d, %Y")
    except Exception:
        return raw


def _log_guest_request(name: str, email: str, reason: str, domain: str = "portuguese") -> dict | None:
    """Log a guest access request to guild.guest_requests. Silent on failure.

    Returns the row this call inserted or re-opened ({"id", "requested_at"}), or None: the insert failed, or the email's
    row is already requested or granted, so no new open request exists (review B1: the direct notice must then go)."""
    try:
        rows = _guild_db_execute(
            "INSERT INTO guild.guest_requests (name, email, reason, domain, status) VALUES (%s, %s, %s, %s, 'requested')"
            " ON CONFLICT (email) DO UPDATE SET"
            " name=EXCLUDED.name, status='requested',"
            " reason=EXCLUDED.reason, requested_at=NOW(), actioned_at=NULL"
            " WHERE guild.guest_requests.status = 'rejected'"
            " RETURNING id, requested_at",
            [name, email, reason or "", domain], returning=True
        )
    except Exception:
        return None
    if not rows:
        return None
    try:   # a re-opened request starts unsnoozed (#821); before migration 011 there is no column to clear
        _guild_db_execute("UPDATE guild.guest_requests SET snoozed_until = NULL WHERE id = %s", [rows[0][0]])
    except Exception as e:
        if getattr(e, "pgcode", None) != _UNDEFINED_COLUMN:
            print(f"⚠️  guest request {rows[0][0]}: could not clear its snooze: {type(e).__name__}")
    return {"id": rows[0][0], "requested_at": rows[0][1]}


_GUEST_REQUESTS_SQL = (
    "SELECT id, name, email, reason, domain, requested_at, status, actioned_at{extra}"
    " FROM guild.guest_requests"
    " ORDER BY CASE status WHEN 'requested' THEN 0 ELSE 1 END,"
    " requested_at DESC"
)
_UNDEFINED_COLUMN = "42703"  # PostgreSQL: undefined_column
GUEST_SNOOZE_DAYS = 7        # the Snooze button's one choice (#821)


def _get_guest_requests() -> list:
    """Return guest requests sorted: pending first, then actioned, newest first. Each row has snoozed_until once
    migration 011 is applied; before that the rows simply lack the key (the page then hides Snooze)."""
    try:
        try:
            return _guild_db_query(_GUEST_REQUESTS_SQL.format(extra=", snoozed_until"))
        except Exception as e:
            if getattr(e, "pgcode", None) != _UNDEFINED_COLUMN:
                raise
            return _guild_db_query(_GUEST_REQUESTS_SQL.format(extra=""))
    except Exception:
        return []


def _update_guest_request_status(req_id: int, status: str) -> None:
    _guild_db_execute(
        "UPDATE guild.guest_requests SET status=%s, actioned_at=NOW() WHERE id=%s",
        [status, req_id]
    )


def _guild_primary_on() -> bool:
    """Does /guild send the owner to the new Shop floor? On a staging origin that is the default (MINIMOI_GUILD_PRIMARY=0
    turns it off). On production it is a second, explicit act: off until MINIMOI_GUILD_PRIMARY is set on, so activating the
    mount alone leaves today's /guild landing and every old page where they are."""
    if GUILD_MOUNTS.get("guild_next") != "on":
        return False
    flag = os.environ.get("MINIMOI_GUILD_PRIMARY")
    if _guild_mounts.is_staging_origin(_cfg.BASE_URL, os.environ):
        return (flag if flag is not None else "1").lower() in _guild_mounts.FLAG_VALUES_ON
    if _guild_mounts.is_production_activation(_cfg.BASE_URL, os.environ):
        return (flag or "").strip().lower() in _guild_mounts.FLAG_VALUES_ON
    return False


@app.route("/guild")
@app.route("/guild/")
@_require_owner
def guild_landing():
    # Entry-only dev cutover: deep legacy routes and every POST keep their
    # original contracts. Turning the flag off restores the old landing.
    if _guild_primary_on():
        return redirect("/guild-next/", code=302)
    return render_template("guild/guild_landing.html", user=_current_user())


@app.route("/guild/open")
@_require_owner
def guild_open():
    # The portal bar's Guild link: his chat where the new Guild is primary, otherwise this host's own Guild entry.
    return redirect("/guild-next/guild/build" if _guild_primary_on() else "/guild", code=302)


@app.route("/guild-previous")
@_require_owner
def guild_previous():
    from flask import abort
    if not (GUILD_MOUNTS.get("guild_next") == "on"
            and (_guild_mounts.is_staging_origin(_cfg.BASE_URL, os.environ)
                 or _guild_mounts.is_production_activation(_cfg.BASE_URL, os.environ))):
        abort(404)
    return render_template("guild/guild_landing.html", user=_current_user())


@app.route("/guild/guests/<username>/extend", methods=["POST"])
@_require_owner
def guild_guest_extend(username):
    days = int(request.form.get("days", 7))
    _auth.extend_guest(username, days=days)
    return redirect(url_for("guild_operate"))


@app.route("/guild/guests/<username>/revoke", methods=["POST"])
@_require_owner
def guild_guest_revoke(username):
    _auth.revoke_guest(username)
    return redirect(url_for("guild_operate"))


@app.route("/guild/guest-requests/<int:req_id>/status", methods=["POST"])
@_require_owner
def update_guest_request_status(req_id):
    status = request.form.get("status")
    if status not in ("granted", "rejected"):
        return redirect(url_for("guild_operate"))

    if status == "granted":
        rows = _guild_db_query(
            "SELECT name, email, domain FROM guild.guest_requests WHERE id=%s", [req_id]
        )
        if rows:
            req = rows[0]
            try:
                import secrets as _secrets
                temp_pw = _secrets.token_urlsafe(10)[:10]
                expires_at = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()
                guest = _auth.create_guest(
                    display_name=req["name"],
                    expires_at_iso=expires_at,
                    password=temp_pw,
                    email=req["email"],
                )
                guest["must_change_password"] = True
                email_sent = _send_approval_email(guest, temp_password=temp_pw)
                _notify_telegram_approved(guest, email_sent=email_sent, temp_password=temp_pw)
                print(f"✅ Guild Grant: created guest {guest['username']} for {req['email']}")
            except Exception as e:
                print(f"⚠️  Guild Grant provisioning failed for request {req_id}: {e}")

    _update_guest_request_status(req_id, status)
    return redirect(url_for("guild_operate"))


@app.route("/guild/guest-requests/<int:req_id>/snooze", methods=["POST"])
@_require_owner
def snooze_guest_request(req_id):
    """Snooze a pending request for GUEST_SNOOZE_DAYS: Chief of Staff's guest reminder skips it until then (#821).
    The same owner check and form token as the other owner POSTs on the Guild pages."""
    if not _queue_csrf_ok():
        return "This form expired. Reload the Operate page and try again.", 403
    try:
        _guild_db_execute(
            "UPDATE guild.guest_requests SET snoozed_until = NOW() + make_interval(days => %s)"
            " WHERE id = %s AND status = 'requested'",
            [GUEST_SNOOZE_DAYS, req_id],
        )
    except Exception as e:
        if getattr(e, "pgcode", None) != _UNDEFINED_COLUMN:
            raise
        return "Snooze needs database migration 011, which this host does not have yet.", 409
    return redirect(url_for("guild_operate"))


@app.route("/guild/operate")
@_require_owner
def guild_operate():
    guests          = _auth.list_guests()
    guest_requests  = _get_guest_requests()
    ops = {}
    try:
        ops = _requests.get("http://localhost:8768/status", timeout=2).json()
    except Exception:
        ops = {"state": "unreachable", "error": True}
    # Annotate reset requests with account expiry status
    raw_reset = _auth.load_reset_requests()
    guest_by_username = {g["username"]: g for g in guests}
    reset_requests = []
    for r in raw_reset:
        g = guest_by_username.get(r["username"])
        reset_requests.append({
            **r,
            "account_expired": bool(g and g.get("expired")),
            "account_missing": g is None,
        })
    return render_template(
        "guild/operate.html",
        user=_current_user(),
        guests=guests,
        guest_requests=guest_requests,
        snooze_ready=any("snoozed_until" in r for r in guest_requests),
        snooze_days=GUEST_SNOOZE_DAYS,
        now_utc=datetime.now(timezone.utc),
        reset_requests=reset_requests,
        ops=ops,
    )


@app.route("/guild/reset-requests/<req_id>/send-password", methods=["POST"])
@_require_owner
def guild_reset_send_password(req_id):
    """Send temp password for an active (non-expired) account."""
    import secrets as _secrets
    req = next((r for r in _auth.load_reset_requests() if r["id"] == req_id), None)
    if not req:
        return redirect(url_for("guild_operate"))
    guest = next((g for g in _auth.list_guests() if g["username"] == req["username"]), None)
    if not guest or guest.get("expired"):
        return redirect(url_for("guild_operate"))
    if not _auth.consume_reset_request(req_id):
        return redirect(url_for("guild_operate"))
    temp_pw = _secrets.token_urlsafe(8)
    _auth.reset_guest_password(req["username"], temp_pw)
    _auth.set_must_change_password(req["username"])
    _send_email(
        req["email"],
        "Your temporary mini-moi password",
        f"Hi {req.get('display_name', '')},\n\nYour temporary password for mini-moi is:\n\n  {temp_pw}\n\nSign in at {_cfg.BASE_URL}/login — you'll be asked to set a new password immediately after.\n\nmini-moi\n",
    )
    return redirect(url_for("guild_operate"))


@app.route("/guild/reset-requests/<req_id>/dismiss", methods=["POST"])
@_require_owner
def guild_reset_dismiss(req_id):
    _auth.consume_reset_request(req_id)
    return redirect(url_for("guild_operate"))


@app.route("/guild/guests/<username>/renew-and-reset", methods=["POST"])
@_require_owner
def guild_guest_renew_and_reset(username):
    """Extend an expired account and send a temp password in one action."""
    import secrets as _secrets
    req_id = request.form.get("req_id", "")
    days   = int(request.form.get("days", 30))
    _auth.extend_guest(username, days=days)
    req = next((r for r in _auth.load_reset_requests()
                if r["id"] == req_id or r["username"] == username), None)
    if req:
        _auth.consume_reset_request(req["id"])
        temp_pw = _secrets.token_urlsafe(8)
        _auth.reset_guest_password(username, temp_pw)
        _auth.set_must_change_password(username)
        _send_email(
            req["email"],
            "Your temporary mini-moi password",
            f"Hi {req.get('display_name', '')},\n\nYour account has been renewed and your temporary password is:\n\n  {temp_pw}\n\nSign in at {_cfg.BASE_URL}/login — you'll be asked to set a new password immediately after.\n\nmini-moi\n",
        )
    return redirect(url_for("guild_operate"))


@app.route("/guild/improve")
@_require_owner
def guild_improve():
    # Improve is a placeholder until it gets its own spec. The reference demo
    # card PR #193 put here now lives in Experiment (Spec #155 §7), which owns
    # the runtime join and the health probe; Improve does neither.
    return render_template("guild/improve.html", user=_current_user())


# ── Guild Experiment workspace — read-only projection, G1 (Spec #155) ────────

_EXPERIMENT_STAGES = ("idea", "tinkering", "built", "operational")
_EXPERIMENT_REQUIRED = ("initiative_id", "title", "summary", "experiment_stage",
                        "scope", "updated_at", "domains")
_EXPERIMENT_MAX_WARNINGS = 10
_EXPERIMENT_HEALTH_TTL_SECONDS = 30.0
_EXPERIMENT_HEALTH_TIMEOUT = 1.5
_EXPERIMENT_FILTERS = ("stage", "scope", "domain")

# Module-level probe cache: {"checked": float (time.time()), "result": dict|None}.
# A plain dict rather than an lru_cache so a test can clear it outright.
_experiment_health_cache = {"checked": 0.0, "result": None}


def _experiment_row(raw, placeholder_ids):
    """Validate one projected row; return (row, error) with exactly one set.

    Only the approved fields of spec §4.1 are carried through — anything else
    in the file (URLs in particular) is dropped, never rendered.
    """
    if not isinstance(raw, dict):
        return None, "row is not an object"
    missing = [f for f in _EXPERIMENT_REQUIRED if not raw.get(f)]
    if missing:
        return None, f"row missing required field(s): {', '.join(missing)}"
    stage = raw["experiment_stage"]
    if stage not in _EXPERIMENT_STAGES:
        return None, f"row {raw['initiative_id']}: unknown stage {stage!r}"
    if not isinstance(raw["domains"], list):
        return None, f"row {raw['initiative_id']}: domains must be a list"
    planning_url = raw.get("planning_url")
    return {
        "initiative_id": str(raw["initiative_id"]),
        "title": str(raw["title"]),
        "summary": str(raw["summary"]),
        "experiment_stage": stage,
        "scope": str(raw["scope"]),
        "updated_at": str(raw["updated_at"]),
        "next_step": str(raw["next_step"]) if raw.get("next_step") else "",
        "domains": [str(d) for d in raw["domains"]],
        "planning_url": str(planning_url) if planning_url else None,
        "placeholder": str(raw["initiative_id"]) in placeholder_ids,
        "stale": _experiment_is_stale(str(raw["updated_at"])),
    }, None


def _experiment_is_stale(updated_at: str) -> bool:
    """True past the configured threshold (an indicator, not a second status)."""
    try:
        parsed = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
    except ValueError:
        return False
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - parsed).days > _cfg.GUILD_EXPERIMENT_STALE_DAYS


def _load_experiment_projection():
    """Read the non-authoritative Planning Studio projection (spec §3.3, §6).

    Returns (rows, warnings, generated_at, available). A missing or invalid
    file yields available=False so the page still renders with "working
    register unavailable"; a single malformed row is skipped with a warning.
    """
    warnings, generated_at = [], None
    try:
        data = json.loads(Path(_cfg.GUILD_EXPERIMENT_PROJECTION).read_text(encoding="utf-8"))
    except Exception:
        return [], warnings, None, False
    if isinstance(data, dict):
        raw_generated = data.get("generated_at")
        generated_at = str(raw_generated) if raw_generated else None
    if not isinstance(data, dict) or not isinstance(data.get("rows"), list):
        return [], warnings, generated_at, False

    raw_placeholders = data.get("placeholder_ids")
    placeholder_ids = ({str(i) for i in raw_placeholders}
                       if isinstance(raw_placeholders, list) else set())
    rows = []
    for raw in data["rows"]:
        row, error = _experiment_row(raw, placeholder_ids)
        if error:
            if len(warnings) < _EXPERIMENT_MAX_WARNINGS:
                warnings.append(error)
            continue
        rows.append(row)
    rows.sort(key=lambda r: r["updated_at"], reverse=True)
    return rows, warnings, generated_at, True


def _experiment_health():
    """Server-side health probe for the joined demo (spec §4.2, §6).

    1.5 s timeout, result cached for 30 s, never raises: a refused, slow, or
    non-200 probe yields ok=False with the reason. The browser never probes.
    """
    now = time.time()
    cached = _experiment_health_cache["result"]
    if cached is not None and (now - _experiment_health_cache["checked"]) < _EXPERIMENT_HEALTH_TTL_SECONDS:
        return cached
    try:
        response = _requests.get(_cfg.IOTCONNECT_HEALTH_URL, timeout=_EXPERIMENT_HEALTH_TIMEOUT)
        ok = response.status_code == 200
        detail = ("HTTP 200 OK" if ok
                  else f"health check returned HTTP {response.status_code}")
    except Exception as exc:
        ok = False
        detail = f"health check failed: {type(exc).__name__}: {exc}"
    result = {
        "ok": ok,
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "detail": detail,
    }
    _experiment_health_cache["result"] = result
    _experiment_health_cache["checked"] = now
    return result


_EXPERIMENT_SURFACE_LABELS = (
    ("launch", "Launch demo", "Demo unavailable"),
    ("admin", "Admin workbench", "Admin workbench"),
    ("billing_workbench", "Billing workbench", "Billing workbench"),
    ("swagger", "Swagger", "Swagger"),
)


def _experiment_actions(row, health):
    """The always-visible action group for a runtime-joined row (spec §5.2).

    Healthy: the four configured surfaces. Unhealthy: the same four actions,
    every one pointing at the Guild-owned diagnostic page — the browser is
    never sent to a backend that is not answering.
    """
    if not health["ok"]:
        diagnostic = url_for("guild_experiment_unavailable",
                             initiative_id=row["initiative_id"])
        return [{"key": key, "label": down_label, "href": diagnostic,
                 "external": False, "primary": key == "launch"}
                for key, _up, down_label in _EXPERIMENT_SURFACE_LABELS]
    surfaces = _cfg.iotconnect_surfaces()
    external = _cfg.iotconnect_surface_is_external()
    return [{"key": key, "label": up_label, "href": surfaces[key],
             "external": external, "primary": key == "launch"}
            for key, up_label, _down in _EXPERIMENT_SURFACE_LABELS]


def _experiment_is_joined(row):
    """The runtime join is by initiative id (config), not by domain tag (§3.2).

    Stage is never part of the join: an operational row that is not the
    configured initiative is simply not joined, and renders in the Operational
    section with no release label, no runtime state, and no surface actions —
    an em dash, exactly like a non-joined matrix row. The Operational section
    still uses the same action markup, so promoting the configured initiative
    (G3) needs no separate template.
    """
    return row["initiative_id"] == _cfg.IOTCONNECT_INITIATIVE_ID


# An approved, immutable release tag — the only release label that can promote
# the joined row to Operational (Spec #155 §3.2: stage is derived from runtime
# deployment facts, never from the projection file). A candidate label such as
# "revision 7 candidate" is deliberately not a tag and never promotes.
# The single release-tag grammar lives in config (the workflow and the deploy
# script carry the byte-identical POSIX ERE) — Codex release review 1, P1.
_EXPERIMENT_RELEASE_TAG = _re.compile(_cfg.RELEASE_TAG_PATTERN)


def _experiment_release_is_tagged(label) -> bool:
    """True only for an approved immutable iotconnect-v<major>.<minor>.<patch>[-prerelease] tag.

    Full match, never a prefix match: `iotconnect-v0.9.0evil`,
    `iotconnect-v0.9.0/../../x`, `iotconnect-v0.9.0-`, a trailing newline or a
    trailing space are all rejected.
    """
    return bool(label) and bool(_EXPERIMENT_RELEASE_TAG.fullmatch(str(label)))


def _experiment_join_runtime(rows, health):
    """Attach the deployment-owned runtime facts to the joined row, in place.

    Stage promotion (Spec #155): the joined row becomes "operational" when the
    configured release label is an approved immutable tag AND the server-side
    health check is ok — a tagged, deployed, answering demo. Otherwise the
    projection's own stage stands, so a candidate build or a failing health
    check leaves the row in the working matrix.
    """
    for row in rows:
        joined = _experiment_is_joined(row)
        row["joined"] = joined
        row["release_label"] = _cfg.IOTCONNECT_RELEASE_LABEL if joined else None
        row["actions"] = _experiment_actions(row, health) if joined else []
        if (joined and health["ok"]
                and _experiment_release_is_tagged(_cfg.IOTCONNECT_RELEASE_LABEL)):
            row["experiment_stage"] = "operational"


def _experiment_facet_values(rows, facet):
    if facet == "domain":
        values = {d for row in rows for d in row["domains"]}
    else:
        key = "experiment_stage" if facet == "stage" else "scope"
        values = {row[key] for row in rows}
    return sorted(v for v in values if v)


def _experiment_filters(rows, args):
    """Server-side stage/scope/domain filters, kept for deep links (spec §5.2).

    The page itself sorts and filters client-side; these query parameters
    remain so a saved or shared URL still narrows the table server-side.
    Exact match, case-insensitive; a value not present in the rows is ignored
    rather than emptying the matrix.
    """
    selected = {}
    for facet in _EXPERIMENT_FILTERS:
        values = _experiment_facet_values(rows, facet)
        requested = (args.get(facet) or "").strip()
        match = next((v for v in values if v.casefold() == requested.casefold()), None)
        if requested and match:
            selected[facet] = match

    def matches(row):
        for facet, value in selected.items():
            if facet == "domain":
                if value.casefold() not in {d.casefold() for d in row["domains"]}:
                    return False
            else:
                key = "experiment_stage" if facet == "stage" else "scope"
                if row[key].casefold() != value.casefold():
                    return False
        return True

    return [r for r in rows if matches(r)], selected


@app.route("/guild/experiment")
@app.route("/guild/experiment/")
@_require_owner
def guild_experiment():
    # One working page from idea to operational. Planning Studio owns the
    # record; this only renders a projection of it (Spec #155 §3.1), joined by
    # initiative id to deployment-owned runtime configuration (§3.2, §4.2).
    rows, warnings, generated_at, available = _load_experiment_projection()
    health = _experiment_health()
    _experiment_join_runtime(rows, health)
    operational = [r for r in rows if r["experiment_stage"] == "operational"]
    working = [r for r in rows if r["experiment_stage"] != "operational"]
    working, selected = _experiment_filters(working, request.args)
    return render_template(
        "guild/experiment.html",
        user=_current_user(),
        operational=operational,
        working=working,
        warnings=warnings,
        generated_at=generated_at,
        register_available=available,
        release_label=_cfg.IOTCONNECT_RELEASE_LABEL,
        health=health,
        selected_filters=selected,
    )


@app.route("/guild/experiment/unavailable/<initiative_id>")
@_require_owner
def guild_experiment_unavailable(initiative_id):
    """Guild-owned diagnostic page for an unhealthy demo (spec §5.2). HTTP 503.

    Never a blank page, a raw 503 body, or a hang: the failed check, its URL,
    and the time it was taken, with a link back to the workspace.
    """
    rows, _warnings, _generated_at, _available = _load_experiment_projection()
    row = next((r for r in rows if r["initiative_id"] == initiative_id), None)
    health = _experiment_health()
    return render_template(
        "guild/experiment_unavailable.html",
        user=_current_user(),
        row=row,
        initiative_id=initiative_id,
        health=health,
        health_url=_cfg.IOTCONNECT_HEALTH_URL,
    ), (503 if row else 404)


# Rooms UI preview (Rooms package U): owner-only, simulated fixtures only.
# Serves the prototype's static preview straight from the image, so there is one
# source (domains/records/static/v2). It reads no
# Records store and calls no API; every screen and action is labelled simulated.
_ROOMS_PREVIEW_DIR = (Path(__file__).resolve().parent.parent / "domains" / "records" / "static" / "v2")
_ROOMS_PREVIEW_ASSETS = "/guild/rooms-preview/assets/"


@app.route("/guild/rooms-preview/")
@_require_owner
def guild_rooms_preview():
    page = _ROOMS_PREVIEW_DIR / "preview.html"
    if not page.is_file():
        return Response("The Rooms preview is not included in this build.", status=404, mimetype="text/plain")
    html = page.read_text(encoding="utf-8").replace("/static/v2/", _ROOMS_PREVIEW_ASSETS)
    return Response(html, mimetype="text/html")


@app.route("/guild/rooms-preview/assets/<path:filename>")
@_require_owner
def guild_rooms_preview_asset(filename):
    # The live HTTP adapter is never part of the preview; send_from_directory
    # refuses any path that escapes the preview directory (404).
    if filename.endswith("adapter_http.js"):
        return Response("Not part of the preview.", status=404, mimetype="text/plain")
    return send_from_directory(_ROOMS_PREVIEW_DIR, filename)


@app.route("/guild/career")
@app.route("/guild/career/positions")
@_require_owner
def guild_career():
    status_filter   = request.args.get('status', 'all')
    geo_filter      = request.args.get('geo', 'all')
    type_filter     = request.args.get('type', 'all')
    priority_filter = request.args.get('priority', 'all')

    conditions, params = [], []
    if status_filter != 'all':
        conditions.append("status = %s")
        params.append(status_filter)
    if type_filter != 'all':
        conditions.append("opportunity_type = %s")
        params.append(type_filter)
    if geo_filter != 'all':
        conditions.append("LOWER(COALESCE(geo,'')) LIKE %s")
        params.append(f'%{geo_filter.lower()}%')
    if priority_filter == 'starred':
        conditions.append("priority = TRUE")

    where_clause = ("WHERE " + " AND ".join(conditions)) if conditions else ""
    sql = (
        "SELECT id, title, company, geo, url, opportunity_type, "
        "fit_score, fit_narrative, warm_lead, warm_lead_contacts, "
        "cos_notes, status, priority, close_reason, closed_at, source, created_at "
        "FROM pipeline.items "
        f"{where_clause} "
        "ORDER BY priority DESC NULLS LAST, fit_score DESC NULLS LAST, created_at DESC"
    )
    try:
        opportunities = _guild_db_query(sql, params or None)
    except Exception:
        opportunities = []

    # Read targeting criteria from cos_context.json (read-only, no fallback needed)
    try:
        import json as _json
        _ctx = _json.loads(cos_context_path().read_text())
        targeting = _ctx.get("career_focus", {})
    except Exception:
        targeting = {}

    deadline = _career_deadline(targeting)

    return render_template(
        "guild/career_focus.html",
        opportunities=opportunities,
        total=len(opportunities),
        status_filter=status_filter,
        geo_filter=geo_filter,
        type_filter=type_filter,
        priority_filter=priority_filter,
        deadline=deadline,
        targeting=targeting,
    )


@app.route("/guild/career/active")
@_require_owner
def guild_career_active():
    sql = (
        "SELECT id, title, company, geo, url, opportunity_type, "
        "fit_score, fit_narrative, warm_lead, warm_lead_contacts, "
        "cos_notes, status, priority, close_reason, closed_at, created_at "
        "FROM pipeline.items "
        "WHERE (priority = TRUE AND status = 'applied') "
        "OR status = 'reviewing' "
        "OR status = 'interview' "
        "OR (status = 'closed' AND closed_at > NOW() - INTERVAL '5 days') "
        "ORDER BY priority DESC NULLS LAST, fit_score DESC NULLS LAST, created_at DESC"
    )
    try:
        positions = _guild_db_query(sql)
    except Exception:
        positions = []

    try:
        import json as _json
        _cf = _json.loads(cos_context_path().read_text()).get("career_focus", {})
    except Exception:
        _cf = {}

    return render_template("guild/career_active.html", positions=positions, deadline=_career_deadline(_cf))


@app.route("/guild/career/positions/<int:opp_id>/status", methods=["POST"])
@_require_owner
def update_position_status(opp_id):
    new_status   = request.form.get("status", "").strip()
    close_reason = request.form.get("close_reason", "").strip() or None
    referrer     = request.form.get("_referrer", "positions")
    valid = {"suggested", "reviewing", "applied", "interview", "closed", "rejected"}
    if new_status in valid:
        try:
            if new_status == "closed":
                _guild_db_execute(
                    "UPDATE pipeline.items SET status=%s, close_reason=%s, closed_at=NOW() WHERE id=%s",
                    (new_status, close_reason, opp_id)
                )
                if close_reason == "accepted":
                    try:
                        import requests as _req
                        _req.post(f"{_cfg.COS_BACKEND.rstrip('/')}/event",
                                  json={"type": "search_complete"}, timeout=2)
                    except Exception as e:
                        import logging
                        logging.getLogger(__name__).warning("CoS event post failed: %s", e)
            else:
                _guild_db_execute(
                    "UPDATE pipeline.items SET status=%s WHERE id=%s",
                    (new_status, opp_id)
                )
        except Exception:
            pass
    dest = "guild_career_active" if referrer == "active" else "guild_career"
    return redirect(url_for(dest))


@app.route("/guild/career/positions/<int:opp_id>/priority", methods=["POST"])
@_require_owner
def toggle_position_priority(opp_id):
    referrer = request.form.get("_referrer", "positions")
    try:
        _guild_db_execute(
            "UPDATE pipeline.items SET priority = NOT COALESCE(priority, FALSE) WHERE id=%s",
            (opp_id,)
        )
    except Exception:
        pass
    dest = "guild_career_active" if referrer == "active" else "guild_career"
    return redirect(url_for(dest))


@app.route("/guild/career/positions/add", methods=["POST"])
@_require_owner
def add_position():
    title            = request.form.get("title", "").strip()
    company          = request.form.get("company", "").strip() or None
    geo              = request.form.get("geo", "").strip() or None
    opportunity_type = request.form.get("opportunity_type", "employment").strip()
    url              = request.form.get("url", "").strip() or None
    status           = request.form.get("status", "applied").strip()
    priority         = request.form.get("priority") == "1"

    valid_status = {"suggested", "reviewing", "applied", "interview", "closed", "rejected"}
    valid_type   = {"employment", "contract", "advisory"}
    if not title:
        return redirect(url_for("guild_career"))
    if status not in valid_status:
        status = "applied"
    if opportunity_type not in valid_type:
        opportunity_type = "employment"

    try:
        _guild_db_execute(
            "INSERT INTO pipeline.items "
            "(title, company, geo, opportunity_type, url, status, priority, source, context, created_by) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, 'manual', 'career', 'robert')",
            (title, company, geo, opportunity_type, url, status, priority)
        )
    except Exception:
        pass
    return redirect(url_for("guild_career"))


@app.route("/guild/career-focus/edit")
@_require_owner
def guild_career_focus_edit():
    ctx_path = cos_context_path()
    try:
        ctx = json.loads(ctx_path.read_text())
    except Exception:
        ctx = {}
    cf = ctx.get("career_focus", {})
    return render_template(
        "guild/career_focus_editor.html",
        goal_text=cf.get("goal_text", cf.get("urgency_note", "")),
        deadline=cf.get("deadline", ""),
        deadline_label=cf.get("deadline_label", ""),
        milestones=cf.get("milestones", []),
        user=_current_user(),
    )


@app.route("/guild/career-focus/save", methods=["POST"])
@_require_owner
def guild_career_focus_save():
    ctx_path = cos_context_path()
    try:
        ctx = json.loads(ctx_path.read_text())
    except Exception:
        return jsonify({"status": "error", "message": "Could not read config"}), 500

    data = request.get_json(silent=True) or {}
    cf = ctx.setdefault("career_focus", {})

    goal_text = (data.get("goal_text") or "").strip()[:120]
    deadline = (data.get("deadline") or "").strip()
    deadline_label = (data.get("deadline_label") or "").strip()[:60]
    milestones = data.get("milestones", [])

    if not goal_text:
        return jsonify({"status": "error", "message": "Goal text is required"}), 400
    if not deadline:
        return jsonify({"status": "error", "message": "Deadline date is required"}), 400

    # Validate and sanitise milestones
    clean_milestones = []
    for i, m in enumerate(milestones[:20]):
        label = (m.get("label") or "").strip()[:60]
        date = (m.get("date") or "").strip()
        status = m.get("status", "pending") if m.get("status") in ("pending", "completed") else "pending"
        if not label or not date:
            continue
        clean_milestones.append({
            "id": m.get("id") or f"m{i+1}",
            "date": date,
            "label": label,
            "domain": "career",
            "status": status,
        })

    cf["goal_text"] = goal_text
    cf["urgency_note"] = goal_text  # keep in sync for dashboard display
    cf["deadline"] = deadline
    cf["deadline_label"] = deadline_label
    cf["milestones"] = clean_milestones

    try:
        target = cos_context_write_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(ctx, indent=2, ensure_ascii=False))
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

    return jsonify({"status": "ok"})


# ── Build Clarity ─────────────────────────────────────────────────────────────

@app.route("/guild/build")
@_require_owner
def guild_build():
    status_filter = request.args.get('status', 'active')
    if status_filter not in {'active', 'all', *_BUILD_QUEUE_STATUSES}:
        status_filter = 'active'
    all_items, unreadable = _read_build_queue()
    items = all_items
    if status_filter == 'active':
        # rework (Guild 1.1 slice 2) is trouble, not terminal: it stays in Active.
        terminal = {'done', 'cancelled', 'superseded', 'deferred'}
        items = [i for i in items if i.get('status') not in terminal]
    elif status_filter in _qstore.TROUBLE:
        items = [i for i in items if i.get('status') == status_filter]
    elif status_filter != 'all':
        # A stage filter also lists the items held at that stage by a
        # condition ("in build · blocked" is in build), as the Shop floor does.
        items = [i for i in items if i.get('status') == status_filter
                 or (i.get('status') in _qstore.TROUBLE and i.get('trouble_from') == status_filter)]
    # Sort: most recently transitioned first (items without timestamp go last)
    items.sort(key=lambda i: i.get('last_transition_at') or '', reverse=True)
    # Spec GitHub URLs: resolve each spec_file to its GitHub address (read time, no network).
    from minimoi_portal.guild_ui.adapters.queue_reader import spec_github as _spec_github
    spec_github_urls = {}
    for item in items:
        sf = item.get("spec_file")
        if sf and isinstance(sf, str):
            url = _spec_github(sf)
            if url:
                spec_github_urls[sf] = url
    # Derive condition / condition_from for raw queue items (fix #888-2):
    # the legacy page reads items via _read_build_queue which returns raw dicts,
    # not through queue_reader.normalize. Derive the same fields here so the
    # template can display condition badges and avoid selecting a disabled option.
    # The display fields go into a separate map, never onto the item: the forms'
    # unchanged-check digest is item_digest(item) and must hash the stored item
    # exactly as it is in the file (an extra key makes every Save a conflict).
    from minimoi_portal.guild_ui.adapters.queue_reader import TROUBLE as _TROUBLE
    from minimoi_portal.guild_ui.adapters.queue_reader import issue_link as _issue_link
    display = {}
    for item in items:
        raw_st = item.get("status")
        trouble_from = item.get("trouble_from")
        known_from = trouble_from if isinstance(trouble_from, str) and trouble_from in _BUILD_QUEUE_STATUSES \
            and trouble_from not in _TROUBLE else ""
        if raw_st in _TROUBLE:
            cond, stage = raw_st, known_from
        else:
            cond, stage = "", (raw_st if raw_st in _BUILD_QUEUE_STATUSES else "")
        display[item.get("id")] = {"condition": cond, "stage": stage,
                                   "issue": _issue_link(item.get("github_issue"))}
    return render_template("guild/build_log.html", items=items, display=display,
                           status_filter=status_filter, user=_current_user(),
                           spec_github_urls=spec_github_urls,
                           queue_state=_queue_state(unreadable), save_banner=_queue_banner())


@app.route("/guild/build/queue")
@_require_owner
def guild_build_queue():
    status_rank = {status: rank for rank, status in enumerate(_BUILD_QUEUE_ACTIVE_STATUSES)}
    all_items, unreadable = _read_build_queue()
    items = [
        item for item in all_items
        if item.get("status") in _BUILD_QUEUE_ACTIVE_STATUSES
    ]
    # Newest first within each of the two deliberately small active columns.
    items.sort(key=lambda item: item.get("last_transition_at") or "", reverse=True)
    items.sort(key=lambda item: status_rank[item["status"]])
    return render_template("guild/build_queue.html", items=items,
                           user=_current_user(),
                           queue_state=_queue_state(unreadable), save_banner=_queue_banner())


@app.route("/guild/build/spec/<path:filename>")
@_require_owner
def guild_build_spec(filename):
    import markdown as _md
    from pathlib import Path
    import re
    if not re.match(r'^[\w\-\. ()]+\.md$', filename):
        return "Not found", 404
    repo_root = Path(__file__).parent.parent
    from minimoi_portal.guild_ui.references import resolve as _resolve_reference
    spec_path = _resolve_reference(filename, root=repo_root)
    if not spec_path:
        return render_template("guild/spec_detail.html",
                               content="<p><em>Spec file not found.</em></p>",
                               filename=filename, user=_current_user())
    raw = spec_path.read_text()
    content = _md.markdown(raw, extensions=["fenced_code", "tables"])
    return render_template("guild/spec_detail.html", content=content,
                           filename=filename, user=_current_user())


@app.route("/guild/build/spec/<path:filename>/raw")
@_require_owner
def guild_build_spec_raw(filename):
    from pathlib import Path
    from flask import Response
    import re
    if not re.match(r'^[\w\-\. ()]+\.md$', filename):
        return "Not found", 404
    repo_root = Path(__file__).parent.parent
    from minimoi_portal.guild_ui.references import resolve as _resolve_reference
    spec_path = _resolve_reference(filename, root=repo_root)
    if not spec_path:
        return "Not found", 404
    raw = spec_path.read_text()
    return Response(
        raw,
        mimetype="text/plain",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'}
    )


@app.route("/guild/build/items/<int:item_id>/check")
@_require_owner
def guild_build_check(item_id):
    """Re-run the spec readiness check and return current failures as JSON."""
    from pathlib import Path
    items, unreadable = _read_build_queue()
    if unreadable:
        return jsonify({"error": "the queue can't be read; treat it as unknown",
                        "reason": unreadable}), 503
    item = next((i for i in items if i.get('id') == item_id), None)
    if not item:
        return jsonify({"error": "not found"}), 404
    spec_file = item.get("spec_file")
    if not spec_file:
        return jsonify({"error": "no spec file attached to this entry"}), 400
    repo_root = Path(__file__).parent.parent
    from minimoi_portal.guild_ui.references import resolve as _resolve_reference
    spec_path = _resolve_reference(spec_file, root=repo_root)
    if not spec_path:
        return jsonify({"error": f"{spec_file} not found", "failures": [f"file missing: {spec_file}"]})
    content = spec_path.read_text()
    _lower = content.lower()
    failures = []
    if "## definition of done" not in _lower:
        failures.append("missing ## Definition of Done section")
    if "## commit" not in _lower:
        failures.append("missing ## Commit section")
    current_status = "spec_ready" if not failures else "design"
    json_status = item.get("status")
    return jsonify({
        "spec_file": spec_file,
        "current_status": current_status,
        "db_status": json_status,
        "stale": json_status != current_status,
        "failures": failures,
    })


@app.route("/guild/build/roadmap")
@_require_owner
def guild_build_roadmap():
    import markdown as _md
    import subprocess
    import re as _re
    roadmap_path = Path(__file__).parent.parent / "ROADMAP.md"

    # Git last-modified date
    try:
        result = subprocess.run(
            ["git", "log", "-1", "--format=%ci", "ROADMAP.md"],
            capture_output=True, text=True,
            cwd=str(Path(__file__).parent.parent)
        )
        last_modified = result.stdout.strip()[:10] if result.stdout.strip() else None
    except Exception:
        last_modified = None
    if not last_modified:
        try:
            from datetime import datetime as _dt
            last_modified = _dt.fromtimestamp(roadmap_path.stat().st_mtime).strftime('%Y-%m-%d')
        except Exception:
            last_modified = None

    try:
        raw = roadmap_path.read_text()
        content = _md.markdown(raw, extensions=["fenced_code", "tables"])
    except Exception:
        content = "<p><em>Roadmap file not found.</em></p>"

    # Status badges + row classes — process <tr> blocks to add row-level classes
    _STATUS = {
        'target':      ('status-target',      'target'),
        'queued':      ('status-queued',       'queued'),
        'in_progress': ('status-in-progress',  'in progress'),
        'done':        ('status-done',         'done'),
    }

    def _process_row(m):
        row_html = m.group(0)
        row_classes = []
        if _re.search(r'<td><strong>[^<]+</strong></td>', row_html):
            row_classes.append('row-parent')
        elif _re.search(r'<td>·', row_html):
            row_classes.append('row-child')
        for val, (cls, label) in _STATUS.items():
            if f'<td>{val}</td>' in row_html:
                row_html = row_html.replace(
                    f'<td>{val}</td>',
                    f'<td><span class="status-badge {cls}">{label}</span></td>'
                )
                row_classes.append(f'row-{val}')
                break
        if row_classes:
            row_html = row_html.replace('<tr>', f'<tr class="{" ".join(row_classes)}">', 1)
        return row_html

    content = _re.sub(r'<tr>.*?</tr>', _process_row, content, flags=_re.DOTALL)

    # Source doc links — link cells that exactly match a docs/ filename
    try:
        _docs_files = {f.name for f in (Path(__file__).parent.parent / "docs").iterdir()
                       if f.is_file() and f.suffix == '.md'}
    except OSError:
        _docs_files = set()
    _gh_base = "https://github.com/robertvanstedum/personal-ai-agents/blob/main/docs/"

    def _linkify(m):
        cell = m.group(1).strip()
        if cell in _docs_files:
            return f'<td><a href="{_gh_base}{cell}" target="_blank">{cell}</a></td>'
        return m.group(0)

    content = _re.sub(r'<td>([^<]+)</td>', _linkify, content)

    # Domain cards — wrap domain ## sections in a card div (skip "How this works")
    def _wrap_domain(m):
        heading = m.group(1)
        if 'How this works' in heading:
            return heading
        return f'</div><div class="roadmap-domain">{heading}'
    content = _re.sub(r'(<h2>[^<]+</h2>)', _wrap_domain, content)
    # Replace FIRST </div> prefix (before first real domain card) cleanly
    content = content.replace('</div><div class="roadmap-domain">', '<div class="roadmap-domain">', 1)
    content += '</div>'  # close last card

    # Section h3 styling — discussion first (contains "agreed"), then agreed
    content = _re.sub(
        r'<h3>([^<]*[Dd]iscussion[^<]*)</h3>',
        r'<h3 class="h3-discussion">\1</h3>',
        content
    )
    content = _re.sub(
        r'<h3>([^<]*[Aa]greed[^<]*)</h3>',
        r'<h3 class="h3-agreed">\1</h3>',
        content
    )

    return render_template("guild/build_roadmap.html", content=content,
                           last_modified=last_modified, user=_current_user())


@app.route("/guild/build/items/<int:item_id>/status", methods=["POST"])
@_require_owner
def update_build_status(item_id):
    """Owner status Save through the queue store: verified, with a receipt."""
    if not _queue_csrf_ok():
        return _queue_redirect("csrf", item_id)
    # Build Log item 177, condition model: the form posts a stage ("status") and
    # a condition. With a condition, the item is saved as blocked or rework and
    # the chosen stage becomes its trouble_from, so a stage change made in the
    # same Save is kept. Without one, the stage is saved (which clears any
    # condition). An empty stage is only allowed while a condition is kept: it
    # leaves an unrecorded trouble_from as it is.
    condition = (request.form.get('condition') or '').strip()
    stage = (request.form.get('status') or '').strip()
    note = request.form.get('note') or None
    trouble = set(_qstore.TROUBLE)
    stage_arg = None
    if condition:
        if condition not in trouble:
            return _queue_redirect("invalid", item_id)
        if stage and (stage not in _BUILD_QUEUE_STATUSES or stage in trouble):
            return _queue_redirect("invalid", item_id)
        if not stage:
            # A condition holds a stage. With none chosen, the current status is
            # used; an unknown one is never stored as trouble_from.
            items, _unreadable = _read_build_queue()
            current = next((i for i in items if i.get("id") == item_id), None)
            if isinstance(current, dict) and current.get("status") not in _BUILD_QUEUE_STATUSES:
                return _queue_redirect("pick_stage_unknown", item_id)
        new_status, stage_arg = condition, (stage or None)
    elif not stage:
        items, _unreadable = _read_build_queue()
        current = next((i for i in items if i.get("id") == item_id), None)
        held = isinstance(current, dict) and current.get("status") in trouble
        return _queue_redirect("pick_stage" if held else "pick_stage_unknown", item_id)
    else:
        # A plain status post (older forms that still list blocked) works as before.
        new_status = stage
    if new_status not in _BUILD_QUEUE_STATUSES:
        return _queue_redirect("invalid", item_id)
    expect = request.form.get('expect_item_digest') or None
    if not expect:
        return _queue_redirect("stale", item_id)
    user = _current_user() or {}
    result = _queue_store().save_status(
        item_id, new_status,
        expect_item_digest=expect,
        note=note,
        principal=user.get("username", "owner"),
        via="legacy",
        idempotency_key=request.form.get("idempotency_key") or None,
        audit=lambda _item, old, new: _queue_audit_insert(item_id, old, new, note),
        stage=stage_arg,
    )

    # On done/deferred, ask dev_agent to archive the spec file. Runs after the
    # store released its lock, and only for a new verified Save.
    item = result.current_item or {}
    if result.ok and not result.repeated and new_status in ('done', 'deferred') \
            and item.get('spec_file'):
        try:
            _requests.post(
                'http://localhost:8771/archive-spec',
                json={'spec_file': item['spec_file']},
                timeout=2,
            )
        except Exception:
            pass

    return _queue_redirect(result.result, item_id, receipt=result.receipt_id,
                           audit=result.audit)


@app.route("/guild/build/items/<int:item_id>/edit", methods=["POST"])
@_require_owner
def edit_build_item(item_id):
    """Update spec_title, summary, github_issue — the human-editable metadata fields.

    Same store and journal as the status Save; no audit row, as before. An
    empty field is left unchanged, as before."""
    if not _queue_csrf_ok():
        return _queue_redirect("csrf", item_id)
    expect = request.form.get('expect_item_digest') or None
    if not expect:
        return _queue_redirect("stale", item_id)
    fields = {}
    for name in _qstore.EDITABLE_FIELDS:
        value = request.form.get(name, '').strip() or None
        if value is not None:
            fields[name] = value
    if not fields:
        return _queue_redirect("unchanged", item_id)
    user = _current_user() or {}
    result = _queue_store().edit_metadata(
        item_id, fields,
        expect_item_digest=expect,
        principal=user.get("username", "owner"),
        via="legacy",
        idempotency_key=request.form.get("idempotency_key") or None,
    )
    return _queue_redirect(result.result, item_id, receipt=result.receipt_id)


@app.route("/guild/build/items/<int:item_id>/comment", methods=["POST"])
@_require_owner
def comment_build_item(item_id):
    """The owner's comment on an item (#882): same store, digest check, journal
    and receipt as the status Save; the status is left as it is."""
    if not _queue_csrf_ok():
        return _queue_redirect("csrf", item_id)
    expect = request.form.get('expect_item_digest') or None
    if not expect:
        return _queue_redirect("stale", item_id)
    text = (request.form.get('comment') or '').strip()
    if not text or len(text) > _qstore.COMMENT_MAX:
        return _queue_redirect("invalid", item_id)
    user = _current_user() or {}
    result = _queue_store().add_comment(
        item_id, text,
        expect_item_digest=expect,
        principal=user.get("username", "owner"),
        via="legacy",
        idempotency_key=request.form.get("idempotency_key") or None,
    )
    return _queue_redirect(result.result, item_id, receipt=result.receipt_id)


@app.route("/guild/build/checks/<op_id>/checked", methods=["POST"])
@_require_owner
def mark_build_queue_check(op_id):
    """Clear an unverified-Save Check after the owner has looked at the item."""
    import re
    if not _queue_csrf_ok() or not re.fullmatch(r"[0-9a-f]{32}", op_id):
        return _queue_redirect("csrf")
    user = _current_user() or {}
    code = _queue_store().mark_checked(op_id, user.get("username", "owner"))
    return _queue_redirect(code if code in _QUEUE_BANNERS else "invalid")


@app.route("/guild/build/items/<int:item_id>/history")
@_require_owner
def build_item_history(item_id):
    """Return transition history for a design_log item as JSON.

    Uses the queue store's file journal (the same source the Shop floor Build
    Log uses) so an item created by queue_store.create_item() shows only its
    own history, not transitions from an older database row that happened to
    share the same numeric id (#177 item 6).
    """
    from datetime import datetime
    from minimoi_portal.guild_ui.adapters.queue_reader import history_text
    try:
        entries = _queue_store().item_journal(item_id)
    except Exception as exc:  # an unreadable journal is an error, never "no history"
        app.logger.warning("build_item_history: journal unreadable for #%s: %s", item_id, exc)
        return jsonify({"error": "unreadable",
                        "message": "History unknown: the journal could not be read."}), 503
    history = []
    for e in entries:
        at_raw = e.get("at") or ""
        try:
            at_text = datetime.fromisoformat(at_raw.replace("Z", "+00:00")).strftime("%b %d %H:%M") if at_raw else "—"
        except (ValueError, AttributeError, TypeError):
            at_text = str(at_raw) or "—"
        history.append({
            "op": e.get("op") or "",
            "what": history_text(e),       # always text: edit rows' dicts are spelled out
            "by": e.get("principal") or "—",
            "reason": e.get("reason_to") or "",
            "at": at_text,
        })
    return jsonify(history)


@app.route("/guild/build/items/new", methods=["POST"])
@_require_owner
def new_build_item():
    """Manually seed a design_log row — for specs Design/Dev missed or hand-entered work."""
    spec_title   = request.form.get('spec_title',   '').strip()
    spec_file    = request.form.get('spec_file',    '').strip() or None
    summary      = request.form.get('summary',      '').strip() or None
    github_issue = request.form.get('github_issue', '').strip() or None
    status       = request.form.get('status', 'idea')
    # rework needs a reason and history (Guild 1.1 slice 2): never a starting status.
    valid_status = set(_BUILD_QUEUE_STATUSES) - {'done', 'superseded', 'rework'}
    if not spec_title:
        return redirect(url_for('guild_build'))
    if status not in valid_status:
        status = 'idea'
    try:
        rows = _guild_db_query(
            "INSERT INTO guild.design_log "
            "(event_type, doc_type, spec_title, spec_file, summary, github_issue, "
            " agent_source, status, last_transition_at) "
            "VALUES ('manual_entry','spec',%s,%s,%s,%s,'robert',%s,NOW()) RETURNING id",
            (spec_title, spec_file, summary, github_issue, status)
        )
        new_id = rows[0]['id'] if rows else None
        if new_id:
            _guild_db_execute(
                "INSERT INTO guild.design_log_transitions "
                "(design_log_id, from_status, to_status, triggered_by, reason) "
                "VALUES (%s, NULL, %s, 'robert', 'manually seeded from /guild/build')",
                (new_id, status)
            )
    except Exception:
        pass
    return redirect(url_for('guild_build'))


# ── Guild Docs ────────────────────────────────────────────────────────────────

_DOCS_DIR = Path(__file__).parent.parent / "docs"
_DR_DIR   = _DOCS_DIR / "decision-records"
_REPO_DIR = Path(__file__).parent.parent

def _docs_git_date(rel_path: str) -> str | None:
    try:
        r = subprocess.run(
            ["git", "log", "-1", "--format=%ci", rel_path],
            capture_output=True, text=True,
            cwd=str(Path(__file__).parent.parent)
        )
        return r.stdout.strip()[:10] if r.stdout.strip() else None
    except Exception:
        return None

def _docs_read_meta(path: Path) -> dict:
    """Return {title, subtitle} from the first two lines of a markdown file."""
    try:
        lines = path.read_text().splitlines()
    except Exception:
        return {"title": path.stem, "subtitle": ""}
    title = next((l.lstrip("# ").strip() for l in lines if l.startswith("# ")), path.stem)
    subtitle = next((l.lstrip("*").rstrip("*").strip() for l in lines[1:6]
                     if l.strip() and not l.startswith("#")), "")
    return {"title": title, "subtitle": subtitle}

_DOCS_CORE = {
    "ROADMAP.md", "SERVICES.md", "WORKSPACE-SETUP.md",
    "LLM_REGISTRY.md", "GERMAN.md", "GUILD.md", "DB_SCHEMA.md",
}

def _docs_group_files(files):
    order = ["Core", "Curator", "German", "Guild", "Infrastructure", "Process", "Portfolio", "Releases"]
    groups = {k: [] for k in order}
    for f in files:
        n = f.name
        parent = f.parent.name
        if n in _DOCS_CORE:
            groups["Core"].append(f)
        elif parent == "releases" or "_RELEASE" in n:
            groups["Releases"].append(f)
        elif parent in ("portfolio", "test-reports") or n.startswith(("CASE_STUDY", "CASE-STUDY", "AI_TOOLS", "CURATOR_ENHANCEMENT", "phase3c")):
            groups["Portfolio"].append(f)
        elif n.startswith(("GERMAN", "GESPRACHE", "LANGUAGE_CASE")):
            groups["German"].append(f)
        elif n.startswith(("GUILD", "COS_", "OPS_")):
            groups["Guild"].append(f)
        elif n.startswith(("CURATOR", "curator", "BUILD_WS", "PLAN_WS", "PLAN_Cost", "FEATURE_", "INTELLIGENCE_", "DESIGN_SESSION_INTEL", "NEXT_PHASE")):
            groups["Curator"].append(f)
        elif n.startswith(("DECISION_RECORD", "DESIGN_SESSION_PROMPT", "HANDOFF", "DESIGN_UI", "OPENCLAW")):
            groups["Process"].append(f)
        elif n.startswith(("AWS_", "CODE_", "LEARNING_", "PLAN_")) or parent in ("poc", "design"):
            groups["Infrastructure"].append(f)
        else:
            groups["Infrastructure"].append(f)
    return {k: v for k, v in groups.items() if v}

def _dr_parse_frontmatter(path: Path) -> dict:
    try:
        text = path.read_text()
    except Exception:
        return {}
    if not text.startswith("---"):
        return {}
    end = text.find("---", 3)
    if end == -1:
        return {}
    fm = {}
    for line in text[3:end].splitlines():
        if ":" in line:
            k, _, v = line.partition(":")
            fm[k.strip()] = v.strip()
    title = next((l.lstrip("# ").strip() for l in text[end+3:].splitlines()
                  if l.startswith("# ")), path.stem)
    fm["title"] = title
    return fm


@app.route("/guild/docs")
@_require_owner
def guild_docs():
    try:
        _skip = _DR_DIR.resolve()
        files = sorted(
            [
                f for f in _DOCS_DIR.rglob("*.md")
                if f.is_file()
                and not str(f.resolve()).startswith(str(_skip))
                and f.name != "README.md"
            ],
            key=lambda f: f.name
        )
    except Exception:
        files = []
    groups = _docs_group_files(files)
    entries = {}

    # Prepend repo README to Core
    readme = _REPO_DIR / "README.md"
    readme_meta = _docs_read_meta(readme) if readme.exists() else {"title": "Project README"}
    entries["Core"] = [{
        "filename": "_readme",
        "title": readme_meta["title"] or "Project README",
        "date": _docs_git_date("README.md"),
    }]

    for group, gfiles in groups.items():
        if group not in entries:
            entries[group] = []
        for f in gfiles:
            meta = _docs_read_meta(f)
            rel = str(f.relative_to(_DOCS_DIR))
            entries[group].append({
                "filename": rel,
                "title": meta["title"],
                "date": _docs_git_date(f"docs/{rel}"),
            })
    dr_count = len([f for f in _DR_DIR.iterdir()
                    if f.is_file() and f.suffix == ".md" and f.name != "README.md"]) \
               if _DR_DIR.exists() else 0
    return render_template("guild/docs_list.html", entries=entries,
                           dr_count=dr_count, user=_current_user())


@app.route("/guild/docs/decisions")
@_require_owner
def guild_docs_decisions():
    drs = []
    if _DR_DIR.exists():
        for f in sorted(_DR_DIR.iterdir(), reverse=True):
            if not f.is_file() or f.suffix != ".md" or f.name == "README.md":
                continue
            fm = _dr_parse_frontmatter(f)
            date = f.name[3:13] if f.name.startswith("dr_") and len(f.name) > 13 else None
            drs.append({
                "filename": f"decision-records/{f.name}",
                "title": fm.get("title", f.stem),
                "subtitle": fm.get("subtitle", ""),
                "date": date,
                "domain": fm.get("domain", ""),
                "status": fm.get("status", "active"),
                "dr_type": fm.get("dr-type", "design"),
                "lora_candidate": fm.get("lora-candidate", "no") == "yes",
            })
    return render_template("guild/docs_decisions.html", records=drs, user=_current_user())


@app.route("/guild/docs/_readme")
@_require_owner
def guild_docs_readme():
    import markdown as _md
    target = _REPO_DIR / "README.md"
    if not target.exists():
        return "Not found", 404
    raw = target.read_text()
    content = _md.markdown(raw, extensions=["fenced_code", "tables"])
    date = _docs_git_date("README.md")
    gh_url = "https://github.com/robertvanstedum/personal-ai-agents/blob/main/README.md"
    return render_template("guild/docs_reader.html", content=content,
                           filename="README.md", date=date, gh_url=gh_url,
                           user=_current_user())


@app.route("/guild/docs/<path:filename>")
@_require_owner
def guild_docs_reader(filename):
    import markdown as _md
    # Path traversal guard: resolved path must be inside docs/.
    # Use is_relative_to (true path containment) — a raw string prefix match
    # would let a sibling like docs-private/ slip past via '..' (M3).
    try:
        target = (_DOCS_DIR / filename).resolve()
        if not target.is_relative_to(_DOCS_DIR.resolve()):
            return "Not found", 404
        if not target.exists() or target.suffix != ".md":
            return "Not found", 404
    except Exception:
        return "Not found", 404

    raw = target.read_text()
    content = _md.markdown(raw, extensions=["fenced_code", "tables"])
    date = _docs_git_date(f"docs/{filename}")
    gh_url = f"https://github.com/robertvanstedum/personal-ai-agents/blob/main/docs/{filename}"
    return render_template("guild/docs_reader.html", content=content,
                           filename=filename, date=date, gh_url=gh_url,
                           user=_current_user())


@app.route("/app/portuguese")
@app.route("/app/portuguese/")
@_require_login
def portuguese_root():
    user = _current_user()
    # H2: deny (not allow) when auth_id is missing. Legacy JSON-based guests
    # have no auth_id (only owner/admin get one backfilled at login, see
    # /login), so the old "auth_id and not has_access" check silently let
    # them through. Owner/admin bypass, same as the rest of this file.
    if not can_access_workspace(user, "portuguese"):
        return render_template("access_denied.html", user=user), 403
    return _proxy.proxy_to(_cfg.PORTUGUESE_BACKEND, "/", "/app/portuguese",
                           user=user)


@app.route("/app/portuguese/<path:path>", methods=["GET", "POST"])
@_require_login
def portuguese_proxy(path):
    user = _current_user()
    # H2: deny (not allow) when auth_id is missing — see portuguese_root above.
    if not can_access_workspace(user, "portuguese"):
        return render_template("access_denied.html", user=user), 403
    # Portal-level admin paths — pass through to portal, not the domain server
    if path in ("admin/guests", "admin/reset-password"):
        return redirect(url_for("admin_guests"))
    if path.startswith("admin") and user.get("tier") != "owner":
        return render_template("access_denied.html", user=user), 403
    return _proxy.proxy_to(_cfg.PORTUGUESE_BACKEND, path, "/app/portuguese",
                           user=user)


@app.route("/guild/users")
@_require_owner
def guild_users():
    """Admin: list all domain users with access."""
    try:
        users = _dauth.list_users_with_access()
    except Exception:
        users = []
    return render_template("guild/users.html", users=users, user=_current_user())


# ── Guild Shop floor (/guild-next) and prototype (/guild-proto), staging only ──
# Registered only when MINIMOI_GUILD_NEXT / MINIMOI_GUILD_PROTO are set (the
# staging override); unset in production, so nothing is registered and both
# prefixes answer 404. A switched-on mount that fails answers 503 there and
# never falls back. See minimoi_portal/guild_mounts.py.
from minimoi_portal import guild_mounts as _guild_mounts  # noqa: E402

GUILD_MOUNTS = _guild_mounts.mount_all(
    app,
    environ=os.environ,
    owner_guard=_require_owner,
    current_user=_current_user,
    queue_path=_GUILD_QUEUE_PATH,
    operations_status_url=_cfg.GUILD_OPERATIONS_STATUS_URL,
    records_db=_cfg.GUILD_RECORDS_DB,
    base_url=_cfg.BASE_URL,
    audit=lambda item_id, old, new, note: _queue_audit_insert(item_id, old, new, note),
    database_url=lambda: os.environ.get("DATABASE_URL"),
)
_native_review.install(
    app, os.environ, current_user=_current_user, auth=_auth, cos_origin=_cfg.COS_BACKEND,
    base_url=_cfg.BASE_URL, cos_csrf_key=COS_CSRF_SESSION_KEY,
    mc_prefix=_guild_mounts.NEXT_PREFIX, mc_mount=_guild_mounts.NEXT_NAME,
)


# ── Rooms (Records) at /app/records, dev only (Guild 1.1 slice 4, spec §6) ──
# Rooms identity (draft 3): there is no second sign-in. The portal's own login is
# the identity; a Rooms binding (a data file the owner controls, checked live on
# every call) says which Records principal a signed-in account acts as, and the
# bridge sends Records one signed assertion per request. Installed only when
# BASE_URL is the dev origin and RECORDS_BACKEND names the one allowed internal origin.
from minimoi_portal import records_bridge as _records_bridge  # noqa: E402
from minimoi_portal import rooms_identity as _rooms_identity  # noqa: E402


def _rooms_account_active(user) -> bool:
    """The signed-in account must still exist and be active (a removed, demoted or deactivated account loses Rooms at once): a permanent account
    with the same tier in users.json, an unexpired guest, or a domain user whose auth.users row is active."""
    name, tier, auth_id = (user or {}).get("username"), (user or {}).get("tier"), (user or {}).get("auth_id")
    if not name:
        return False
    if any(u.get("username") == name and u.get("tier") == tier for u in _auth.load_users()):
        return True
    if auth_id:
        row = _dauth.get_user_by_id(auth_id)
        return bool(row and row.get("is_active", True) and row.get("email") == name)
    return any(g.get("username") == name and not g.get("expired") for g in _auth.list_guests())


_ROOMS_ACCESS = _rooms_identity.RoomsAccess(os.environ.get("MINIMOI_ROOMS_ACCESS_DIR", _records_bridge.ACCESS_DIR_DEFAULT))


def _rooms_accounts():
    """The mini-moi accounts the owner may grant Rooms to (never a list in code): permanent accounts, active guests, and signed-in domain users
    (their session username is their e-mail). A source that cannot be read raises, so the screen says 'unavailable' instead of showing fewer."""
    seen, out = set(), []
    for u in _auth.load_users():
        out.append({"username": u["username"], "label": u.get("display_name") or u["username"], "tier": u.get("tier", "")})
    for g in _auth.list_guests():
        if not g.get("expired") and g.get("username"):
            out.append({"username": g["username"], "label": g.get("display_name") or g["username"], "tier": "guest"})
    try:
        for u in _dauth.list_users_with_access():
            if u.get("is_active", True) and u.get("email"):
                out.append({"username": u["email"], "label": u.get("name") or u["email"], "tier": "domain"})
    except Exception as exc:
        app.logger.warning("rooms access: domain users not listed (%s)", type(exc).__name__)
    return [a for a in out if not (a["username"] in seen or seen.add(a["username"]))]


RECORDS_BRIDGE = _records_bridge.install_configured(
    app, base_url=_cfg.BASE_URL, environ=os.environ, require_login=_require_login, require_owner=_require_owner,
    identity={"access": _ROOMS_ACCESS,
              "key_file": os.environ.get("RECORDS_PORTAL_KEY_FILE", _records_bridge.KEY_FILE_DEFAULT),
              "current_user": _current_user, "account_active": _rooms_account_active})
app.extensions["rooms_access"] = _ROOMS_ACCESS
app.extensions["rooms_accounts"] = _rooms_accounts

from minimoi_portal import records_machine_bridge as _records_machine_bridge  # noqa: E402
_records_machine_bridge.install_configured(app, base_url=_cfg.BASE_URL, environ=os.environ)

# Machine Ask uses its own live agent registry; portal sign-in conveys no grant.
from minimoi_portal import vault_bridge as _vault_bridge  # noqa: E402
_vault_bridge.install_if_dev(app, base_url=_cfg.BASE_URL, environ=os.environ)


# Action-waiting notices (spec v0.2): off unless MINIMOI_ACTION_NOTICES is record or on. Off, install() touches nothing
# and every create path calls today's direct Telegram send exactly as before.
from minimoi_portal import action_waiting as _notices  # noqa: E402
_notices.install(app, os.environ, base_url=_cfg.BASE_URL)


def _notices_reset_facts(req: dict) -> dict:
    """What the safe direct notice may say about a reset (no name or email): when, until when, expired account."""
    try:
        at = datetime.fromisoformat(req["requested_at"]).timestamp()
    except (KeyError, TypeError, ValueError):
        return {}
    guest = next((g for g in _auth.list_guests() if g.get("username") == req.get("username")), None)
    return {"requested_at": at, "expires_at": at + 48 * 3600, "account_expired": bool(guest and guest.get("expired"))}


@app.route("/health")
def health():
    from minimoi_portal.proving_marker import marker
    result = {"status": "ok", "service": "portal"}
    proving = marker(_cfg.BASE_URL, os.environ)
    if proving is not None:
        result["proving"] = proving
    return result

# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    port = _cfg.PORT
    debug = os.environ.get("FLASK_DEBUG", "false").lower() == "true"
    _notices.start()                 # the one sweep thread; nothing when the notices service is off
    _push.start()                    # the phone push thread (#787); nothing when MINIMOI_PUSH is off
    from minimoi_portal.guild_ui import escalations as _escalations
    _escalations.start()             # the escalation rules and their sending; nothing when MINIMOI_ESCALATIONS is off
    from minimoi_portal.guild_ui import cube as _cube
    _cube.start()                    # the server's own events into the record; nothing when MINIMOI_CUBE_PRODUCERS is off
    app.run(host="0.0.0.0", port=port, debug=False, threaded=True)


if __name__ == "__main__":
    main()
