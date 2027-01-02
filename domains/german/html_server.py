"""
html_server.py — German language HTML interface. INIT-2026-0036 Language keeps partner metadata private.

Both telegram_bot.py and html_server.py import from german_domain.
Keep-all writing save: specs/keep-all-tutor-sessions.md (INIT-2026-0037).
Run: venv/bin/python3 html_server.py
     PORT=8767 venv/bin/python3 html_server.py
"""

import json
import os
import secrets
import sys
from pathlib import Path
from flask import Flask, render_template, redirect, request, jsonify, session
from flask_cors import CORS
from werkzeug.exceptions import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from core.identity import resolve_user_display_name, resolve_user_id
from core.photo_store import install_photo_route
from core.realtime_voice.bootstrap import create_bootstrap_blueprint
from core.realtime_voice.capabilities import realtime_choices
from core.realtime_voice.measurements import clean_segments, create_measurements_blueprint, measure_mode

from german_domain import (
    grok_text_on,
    GERMAN_DIR,
    GERMAN_STATE_DIR,
    DEFAULT_USER,
    get_lesen_pool,
    refresh_lesen_feed,
    lesen_action,
    LesenRefreshError,
    translate_phrase,
    save_lesen_phrase,
    get_tagebuch_prompts,
    correct_writing,
    correct_lesen_note,
    save_writing_entry,
    get_writing_sessions,
    save_note,
    get_lesen_notes,
    save_lesen_drill,
    get_phrasebook_entries,
    update_phrase_status,
    update_phrase_translation,
    hide_phrase,
    get_personas,
    get_drill_pool,
    save_drill_result,
    analyse_session,
    AnalysisUnavailable,
    save_review_session,
    get_gesprache_sessions,
    persona_to_slug,
    get_persona_memory,
    close_round,
    extend_round,
    assemble_session_prompt,
    build_session_brief,
    build_tutor_brief,
    get_last_human_session_suggestion,
    ROBERT_CHAT_ID,
    _find_persona_prompt_file,
)

BASE_DIR  = Path(__file__).parent           # domains/german/
REPO_ROOT = BASE_DIR.parent.parent          # repo root

import sys as _sys
_sys.path.insert(0, str(REPO_ROOT))
from core.get_secret import get_secret

# ── Tutor / Whereby config ────────────────────────────────────────────────────
# Guest URL — safe to show in UI and share with conversation partner
WHEREBY_ROOM_URL  = os.environ.get("WHEREBY_ROOM_URL", "https://whereby.com/roberts-german")
# Host URL — includes roomKey JWT; never rendered in templates or client-side JS.
# Accessed only server-side via /api/whereby-join redirect.
WHEREBY_HOST_URL  = os.environ.get("WHEREBY_HOST_URL", "")
# Where tutor brief tokens are persisted (readable/writable by html_server.py)
PORTAL_AUTH_DIR   = REPO_ROOT / "minimoi_portal" / "auth"

_PERSONA_VOICES = {
    "Maria":        {"legacy": "nova",  "openai": "marin", "xai": "ara"},
    "Frau Berger":  {"legacy": "nova",  "openai": "marin", "xai": "ara"},
    "Herr Fischer": {"legacy": "onyx",  "openai": "cedar", "xai": "rex"},
    "Dr. Huber":    {"legacy": "onyx",  "openai": "cedar", "xai": "rex"},
    "Stefan":       {"legacy": "onyx",  "openai": "cedar", "xai": "rex"},
    "Frau Novak":   {"legacy": "nova",  "openai": "marin", "xai": "ara"},
    "Klaus":        {"legacy": "onyx",  "openai": "cedar", "xai": "rex"},
    "Georg":        {"legacy": "onyx",  "openai": "cedar", "xai": "rex"},
    "Anna":         {"legacy": "nova",  "openai": "marin", "xai": "ara"},
}


def _persona_voices(name: str) -> dict:
    return dict(_PERSONA_VOICES.get(
        name,
        {"legacy": "alloy", "openai": "alloy", "xai": "sal"},
    ))


app = Flask(
    __name__,
    template_folder=str(BASE_DIR / "templates"),
    static_folder=str(BASE_DIR / "static"),
)
CORS(app)
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 86400  # cache static files for 1 day


# ── API answers are always JSON (#474) ───────────────────────────────────────
# The Gespräche page reads every /api/ answer as JSON. Flask's own error pages
# are HTML, so a malformed body or an unexpected exception reached the browser
# as "Unexpected token '<' ... is not valid JSON". Page routes keep Flask's
# normal behaviour.

MAX_TRANSCRIPT_CHARS = 60_000

_API_HTTP_ERRORS = {
    400: "the request body could not be read as JSON",
    413: "the request is too large",
}


@app.errorhandler(Exception)
def _api_errors_as_json(error):
    if not request.path.startswith("/api/"):
        if isinstance(error, HTTPException):
            return error
        raise error
    if isinstance(error, HTTPException):
        status = error.code or 500
        message = _API_HTTP_ERRORS.get(status, error.name.lower())
        return jsonify({"ok": False, "error": message}), status
    app.logger.exception(
        "German API request failed: path=%s error_type=%s",
        request.path,
        type(error).__name__,
    )
    return jsonify({
        "ok": False,
        "error": f"the server could not finish this request ({type(error).__name__})",
    }), 500


def _json_object_body():
    """The request's JSON object, or ``None`` when the body is not one."""
    body = request.get_json(force=True, silent=True)
    return body if isinstance(body, dict) else None


def _transcript_problem(transcript: str):
    """A JSON error response when the transcript cannot be analysed, else None."""
    if not transcript:
        return jsonify({"ok": False, "error": "transcript required"}), 400
    if len(transcript) > MAX_TRANSCRIPT_CHARS:
        return jsonify({
            "ok": False,
            "error": (
                f"transcript too long: {len(transcript)} characters, "
                f"the limit is {MAX_TRANSCRIPT_CHARS}"
            ),
            "limit": MAX_TRANSCRIPT_CHARS,
        }), 413
    return None


def _get_realtime_persona(persona_slug: str):
    """get_persona() callback for the shared realtime-voice bootstrap
    endpoint -- this function IS the allow-list of permitted personas and
    scenes for German (build spec Section 5)."""
    persona = next(
        (p for p in get_personas() if persona_to_slug(p["name"]) == persona_slug),
        None,
    )
    if not persona:
        return None
    prompt_file = _find_persona_prompt_file(persona["name"])
    prompt_txt = (
        prompt_file.read_text(encoding="utf-8").strip()
        if prompt_file and prompt_file.exists()
        else persona.get("description", f"You are {persona['name']}.")
    )
    return {
        "name": persona["name"],
        "prompt_txt": prompt_txt,
        "scenes": persona.get("speaking_prompts", {}),
        "voices": _persona_voices(persona["name"]),
    }


app.register_blueprint(create_bootstrap_blueprint(
    domain="german",
    locale="de-AT",
    get_persona=_get_realtime_persona,
    is_production=lambda: os.environ.get("MINIMOI_ROLE") != "development",
    lesson=True,
))
# What the page measured about its realtime calls; Portuguese registers the identical route.
app.register_blueprint(create_measurements_blueprint(
    domain="german", data_dir=lambda: GERMAN_STATE_DIR, user_id=lambda: _de_numeric_user_id(), is_guest=lambda: _de_is_guest(),
))

# Optional photos are stored data, not git; Portuguese installs the identical route.
install_photo_route(app, "german", BASE_DIR / "data", BASE_DIR / "static" / "photos")

_REALTIME_VOICE_STATIC_DIR = REPO_ROOT / "core" / "realtime_voice" / "static"


@app.route("/static/realtime-voice/<path:filename>")
def realtime_voice_static(filename):
    """Serves the shared realtime-voice JS controller/adapters -- one
    source of truth in core/realtime_voice/static/, not duplicated per
    domain. Portuguese registers the identical route (see
    domains/portuguese/html_server.py)."""
    from flask import send_from_directory
    return send_from_directory(_REALTIME_VOICE_STATIC_DIR, filename)


def _init_sentry():
    try:
        import sentry_sdk
        from sentry_sdk.integrations.flask import FlaskIntegration
        dsn = os.environ.get('SENTRY_DSN')
        if not dsn:
            try:
                import sys
                sys.path.insert(0, str(BASE_DIR.parent.parent))
                from core.get_secret import get_secret
                dsn = get_secret('SENTRY_DSN')
            except Exception:
                return
        sentry_sdk.init(
            dsn=dsn,
            integrations=[FlaskIntegration()],
            traces_sample_rate=0.1,
            environment=os.environ.get('FLASK_ENV', 'production'),
        )
    except ImportError:
        pass
_init_sentry()

# ── Persistent Flask secret key (needed for session during OAuth flow) ────────
# FLASK_SECRET env var takes precedence (set in Docker / AWS). Falls back to
# .flask_secret file on local Mac so existing sessions survive restarts.
_flask_secret_env = os.environ.get("FLASK_SECRET")
if _flask_secret_env:
    app.secret_key = _flask_secret_env
else:
    _secret_key_file = REPO_ROOT / ".flask_secret"
    if _secret_key_file.exists():
        app.secret_key = _secret_key_file.read_text().strip()
    else:
        app.secret_key = secrets.token_hex(32)
        _secret_key_file.write_text(app.secret_key)

# ── Google Drive OAuth config ─────────────────────────────────────────────────
GOOGLE_SCOPES        = ["https://www.googleapis.com/auth/drive.readonly"]
GOOGLE_REDIRECT_URI  = "http://localhost:8767/api/google/callback"


def _de_request_user_id():
    """Delegates to the shared resolver — see core/identity.py."""
    return resolve_user_id(request)


def _de_numeric_user_id():
    """Return a proven numeric auth identity, otherwise ``None``.

    Username fallback remains available to legacy read-only callers through the
    shared resolver, but new personal history must never be written under a
    string, ``null``, or anonymous key.
    """
    user_id = _de_request_user_id()
    if isinstance(user_id, int) and not isinstance(user_id, bool) and user_id > 0:
        return user_id
    return None


def _identity_required_response():
    return jsonify({"ok": False, "error": "identity required"}), 401


def _de_is_guest():
    """Return True if request is from a guest-tier user."""
    return request.headers.get("X-Minimoi-User-Tier") == "guest"


def _owner_required_response():
    """Refuse unless the portal says the caller is the owner; None when it does.

    For routes that reach the installation's own accounts (Google Drive, the video room) or the owner's
    tutor notes. A missing tier header is refused as well: the portal sets it on every request it forwards,
    so its absence means the request did not come through the portal.
    """
    if request.headers.get("X-Minimoi-User-Tier") != "owner":
        return jsonify({"ok": False, "error": "owner required"}), 403
    return None


# ── Tips ──────────────────────────────────────────────────────────────────────

_TIPS_FILE = REPO_ROOT / "config" / "curator" / "tips.json"

def _load_tip(slot: str):
    try:
        tips = json.loads(_TIPS_FILE.read_text()) if _TIPS_FILE.exists() else {}
        entry = tips.get(slot, {})
        return entry.get("text") if entry.get("active") else None
    except Exception:
        return None


# ── Page routes ───────────────────────────────────────────────────────────────

@app.route("/")
def index():
    return render_template("german_landing.html", active="landing",
                           tip=_load_tip("german.landing"))


@app.route("/lesen")
def lesen():
    return render_template("german_lesen.html", active="lesen",
                           tip=_load_tip("german.lesen"))


@app.route("/schreiben")
def schreiben():
    user_id = _de_numeric_user_id()
    sessions = get_writing_sessions(user_id=user_id, limit=10) if user_id else []
    prompts = get_tagebuch_prompts()
    return render_template("german_schreiben.html", active="schreiben",
                           sessions=sessions, tagebuch_prompts=prompts,
                           tip=_load_tip("german.schreiben"))


@app.route("/gesprache")
def gesprache():
    user_id = _de_numeric_user_id()
    user_key = str(user_id) if user_id is not None else "anonymous"
    personas = get_personas()
    for p in personas:
        slug = persona_to_slug(p["name"])
        p["slug"] = slug
        p["voices"] = _persona_voices(p["name"])
        p["memory"] = get_persona_memory(user_key, slug, create=user_id is not None)
    sessions = get_gesprache_sessions(limit=5, user_id=user_id)
    realtime_voice_enabled = (
        os.environ.get("VOICE_REALTIME_UI_ENABLED", "").lower()
        in {"1", "true", "yes", "on"}
        or bool(request.args.get("realtime_voice"))
    )
    learner_name = resolve_user_display_name(request)
    return render_template("german_gesprache.html", active="gesprache",
                           personas=personas, sessions=sessions,
                           whereby_room_url=WHEREBY_ROOM_URL,
                           whereby_host_available=bool(WHEREBY_HOST_URL),
                           realtime_voice_enabled=realtime_voice_enabled,
                           realtime_choices=realtime_choices("de-AT"),
                           realtime_measure=measure_mode(),
                           grok_text=grok_text_on(),
                           learner_name=learner_name,
                           is_guest=_de_is_guest(),
                           tip=_load_tip("german.gesprache"))


@app.route("/ueben")
def ueben_redirect():
    return redirect("/gesprache", code=301)


@app.route("/woerter")
def woerter():
    user_id = _de_numeric_user_id()
    entries = get_phrasebook_entries(user_id=user_id) if user_id else []
    drill_pool = get_drill_pool(user_id=user_id) if user_id else []
    return render_template("german_woerter.html", active="woerter",
                           entries=entries, drill_pool=drill_pool,
                           tip=_load_tip("german.woerter"))


@app.route("/bibliothek")
def bibliothek():
    return redirect("/woerter", code=301)


@app.route("/admin")
def admin():
    user_id = _de_numeric_user_id()
    user_key = str(user_id) if user_id is not None else "anonymous"
    personas = get_personas()
    persona_rounds = []
    for p in personas:
        slug = persona_to_slug(p["name"])
        mem = get_persona_memory(user_key, slug, create=user_id is not None)
        persona_rounds.append({
            "name": p["name"],
            "emoji": p.get("emoji", ""),
            "slug": slug,
            "current_round": mem.get("current_round", 1),
            "round_default": mem.get("round_default", 5),
            "sessions_this_round": mem.get("active_memory", {}).get("sessions_this_round", 0),
            "ready_to_archive": mem.get("ready_to_archive", False),
        })
    return render_template("german_admin.html", active="admin", persona_rounds=persona_rounds)


@app.route("/archiv")
def archiv():
    user_id = _de_numeric_user_id()
    writing_sessions = get_writing_sessions(user_id=user_id, limit=50) if user_id else []
    gesprache_sessions = get_gesprache_sessions(limit=50, user_id=user_id)
    lesen_notes = get_lesen_notes(user_id=user_id, limit=50) if user_id else []
    return render_template("german_archiv.html", active="archiv",
                           gesprache_sessions=gesprache_sessions,
                           writing_sessions=writing_sessions,
                           lesen_notes=lesen_notes,
                           tip=_load_tip("german.archiv"))


# ── Lesen API ─────────────────────────────────────────────────────────────────

@app.route("/api/lesen-category")
def api_lesen_category():
    category = request.args.get("category") or None
    articles = get_lesen_pool(category=category)
    return jsonify({"articles": articles})


@app.route("/api/lesen-refresh", methods=["POST"])
def api_lesen_refresh():
    # A request with the header entirely absent used to fall through this
    # check silently — only a present-and-wrong tier was rejected. The
    # portal proxy always sets this header for every proxied request
    # (proxy.py, X-Minimoi-User-Tier), so a genuinely missing header means
    # the request bypassed the proxy (e.g. reached this container directly
    # over the docker-compose network) rather than a legitimate caller.
    caller_tier = request.headers.get("X-Minimoi-User-Tier")
    if caller_tier != "owner":
        return jsonify({"ok": False, "error": "owner refresh required"}), 403
    try:
        result = refresh_lesen_feed()
    except LesenRefreshError as exc:
        return jsonify({
            "ok": False,
            "status": "refresh_error",
            "error": str(exc),
        }), 503
    return jsonify(result), (200 if result.get("ok") else 503)


@app.route("/api/lesen-action", methods=["POST"])
def api_lesen_action():
    body = request.get_json(force=True)
    article_id = body.get("article_id", "")
    action = body.get("action", "")
    if not article_id or action not in ("pos", "neg", "pin", "unpin"):
        return jsonify({"ok": False, "error": "invalid params"}), 400
    if _de_is_guest():
        # Guest feed actions suppressed — isolation of feed state deferred to Part 3
        return jsonify({"ok": True})
    lesen_action(article_id, action)
    return jsonify({"ok": True})


@app.route("/api/translate", methods=["POST"])
def api_translate():
    body = request.get_json(force=True)
    phrase = body.get("phrase", "").strip()
    if not phrase:
        return jsonify({"translation": "", "cached": False})
    translation, cached, timing = translate_phrase(phrase)
    return jsonify({"translation": translation, "cached": cached, "timing": timing})


@app.route("/api/save-phrase", methods=["POST"])
def api_save_phrase():
    body = request.get_json(force=True)
    german = body.get("german", "").strip()
    english = body.get("english", "").strip()
    context_sentence = body.get("context_sentence", "")
    article_title = body.get("article_title", "")
    source = body.get("source", "").strip()
    if not german:
        return jsonify({"ok": False, "error": "german required"}), 400
    scene = source if source in ('manual', 'schreiben') else 'lesen'
    user_id = _de_numeric_user_id()
    if user_id is None:
        return _identity_required_response()
    entry = save_lesen_phrase(german, english, context_sentence, article_title, scene=scene, user_id=user_id)
    return jsonify({"ok": True, "id": entry["id"]})


# ── Schreiben API ─────────────────────────────────────────────────────────────

@app.route("/api/write-correct", methods=["POST"])
def api_write_correct():
    body = request.get_json(force=True)
    text = body.get("text", "").strip()
    context = body.get("context", "")
    if not text:
        return jsonify({"corrected": "", "notes": []}), 400
    result = correct_writing(text, context)
    return jsonify(result)


@app.route("/api/write-save", methods=["POST"])
def api_write_save():
    body = request.get_json(force=True)
    user_id = _de_numeric_user_id()
    if user_id is None:
        return _identity_required_response()
    try:
        entry = save_writing_entry(
            mode=body.get("mode", "tagebuch"),
            text_original=body.get("text_original", ""),
            text_corrected=body.get("text_corrected", ""),
            notes=body.get("notes", []),
            context_title=body.get("context_title", ""),
            user_id=user_id,
        )
    except Exception:
        # An unreadable file must stay as it is; say the text was not saved
        # (specs/keep-all-tutor-sessions.md). The generic API handler would
        # only name the exception type.
        app.logger.exception("German writing save failed")
        return jsonify({"ok": False, "error": "the text was not saved"}), 500
    return jsonify({"ok": True, "id": entry["id"]})


@app.route("/api/note-save", methods=["POST"])
def api_note_save():
    body = request.get_json(force=True)
    user_id = _de_numeric_user_id()
    if user_id is None:
        return _identity_required_response()
    note = save_note(
        article_id=body.get("article_id", ""),
        article_title=body.get("article_title", ""),
        original=body.get("original", ""),
        corrected=body.get("corrected", ""),
        rewritten=body.get("rewritten", ""),
        user_id=user_id,
    )
    return jsonify({"success": True, "note_id": note["note_id"]})


@app.route("/api/lesen/correct", methods=["POST"])
def api_lesen_correct():
    body = request.get_json(force=True)
    text = body.get("text", "").strip()
    if not text:
        return jsonify({"corrected": "", "translation": "", "notes": [], "direction": "de_in"}), 400
    result = correct_lesen_note(
        text,
        article_title=body.get("article_title", ""),
        article_summary=body.get("article_summary", ""),
    )
    return jsonify(result)


@app.route("/api/lesen/drill-save", methods=["POST"])
def api_lesen_drill_save():
    body = request.get_json(force=True)
    user_id = _de_numeric_user_id()
    if user_id is None:
        return _identity_required_response()
    record = save_lesen_drill(
        article_id=body.get("article_id", ""),
        article_title=body.get("article_title", ""),
        direction=body.get("direction", "de_in"),
        original=body.get("original", ""),
        corrected=body.get("corrected", ""),
        translation=body.get("translation", ""),
        retyped=body.get("retyped", ""),
        retyped_correct=bool(body.get("retyped_correct", False)),
        user_id=user_id,
    )
    return jsonify({"success": True, "id": record["id"]})


# ── Üben API ─────────────────────────────────────────────────────────────────

@app.route("/api/drill-result", methods=["POST"])
def api_drill_result():
    body = request.get_json(force=True)
    phrase_id = body.get("phrase_id", "")
    result = body.get("result", "")
    if not phrase_id or result not in ("correct", "wrong", "skip"):
        return jsonify({"ok": False, "error": "invalid params"}), 400
    user_id = _de_numeric_user_id()
    if user_id is None:
        return _identity_required_response()
    entry = save_drill_result(phrase_id, result, user_id=user_id)
    return jsonify({"ok": bool(entry), "entry": entry})


# ── Wörter API ───────────────────────────────────────────────────────────────

@app.route("/api/phrase-update", methods=["POST"])
def api_phrase_update():
    body = request.get_json(force=True)
    phrase_id = body.get("id", "")
    new_status = body.get("status", "")
    if not phrase_id or not new_status:
        return jsonify({"ok": False, "error": "id and status required"}), 400
    user_id = _de_numeric_user_id()
    if user_id is None:
        return _identity_required_response()
    ok = update_phrase_status(phrase_id, new_status, user_id=user_id)
    return jsonify({"ok": ok})


@app.route("/api/phrase-update-translation", methods=["POST"])
def api_phrase_update_translation():
    body = request.get_json(force=True)
    phrase_id = (body.get("id") or "").strip()
    english = (body.get("english") or "").strip()
    if not phrase_id or not english:
        return jsonify({"ok": False, "error": "id and english required"}), 400
    if len(english) > 500:
        return jsonify({"ok": False, "error": "english is too long"}), 400
    user_id = _de_numeric_user_id()
    if user_id is None:
        return _identity_required_response()
    entry = update_phrase_translation(phrase_id, english, user_id=user_id)
    if not entry:
        return jsonify({"ok": False, "error": "not found"}), 404
    return jsonify({"ok": True, "english": entry["english"]})


@app.route("/api/phrase-hide", methods=["POST"])
def api_phrase_hide():
    body = request.get_json(force=True)
    phrase_id = (body.get("id") or "").strip()
    if not phrase_id:
        return jsonify({"ok": False, "error": "id required"}), 400
    user_id = _de_numeric_user_id()
    if user_id is None:
        return _identity_required_response()
    return jsonify({"ok": hide_phrase(phrase_id, user_id=user_id)})


@app.route("/api/anki-export")
def api_anki_export():
    source = request.args.get("source") or None
    status = request.args.get("status") or None
    user_id = _de_numeric_user_id()
    entries = (
        get_phrasebook_entries(source=source, status=status, user_id=user_id)
        if user_id else []
    )
    lines = ["German\tEnglish\tContext"]
    for e in entries:
        german = e.get("german", "").replace("\t", " ")
        english = e.get("english", "").replace("\t", " ")
        context = e.get("source_sentence", "").replace("\t", " ")[:200]
        lines.append(f"{german}\t{english}\t{context}")
    tsv = "\n".join(lines)
    from flask import Response
    return Response(
        tsv,
        mimetype="text/tab-separated-values",
        headers={"Content-Disposition": "attachment; filename=mein-deutsch-anki.tsv"}
    )


# ── Gespräche API ─────────────────────────────────────────────────────────────

@app.route("/api/analyse-transcript", methods=["POST"])
def api_analyse_transcript():
    body = _json_object_body()
    if body is None:
        return jsonify({"ok": False, "error": "the request body must be a JSON object"}), 400
    transcript = str(body.get("transcript") or "").strip()
    persona_name = str(body.get("persona_name") or "").strip()
    scene = str(body.get("scene") or "").strip()
    problem = _transcript_problem(transcript)
    if problem:
        return problem
    if _de_is_guest():
        return jsonify({"ok": True, "guest": True})
    user_id = _de_numeric_user_id()
    if user_id is None:
        return _identity_required_response()
    try:
        result = analyse_session(
            transcript,
            persona_name,
            scene,
            user_id=user_id,
            learner_name=resolve_user_display_name(request),
        )
    except AnalysisUnavailable as e:
        # Nothing is saved when no analysis came back (#474).
        return jsonify({"ok": False, "saved": False, "error": str(e)}), 502
    return jsonify({"ok": True, "saved": True, **result})


@app.route("/api/transcribe", methods=["POST"])
def api_transcribe():
    if "audio" not in request.files:
        return jsonify({"error": "No audio file"}), 400
    audio_file = request.files["audio"]
    try:
        import time as _t
        from openai import OpenAI as _OAI
        api_key = get_secret("OPENAI_API_KEY", "openai", "api_key")
        if not api_key:
            return jsonify({"error": "OpenAI API key not configured"}), 500
        client = _OAI(api_key=api_key)
        audio_file.stream.seek(0)
        _t0 = _t.time()
        fname = audio_file.filename or "session.webm"
        content_type = audio_file.content_type or "audio/webm"
        response = client.audio.transcriptions.create(
            model="whisper-1",
            file=(fname, audio_file.stream, content_type),
            language="de",
            response_format="text",
        )
        print(f"[TIMING] transcribe_ms={int((_t.time()-_t0)*1000)}", flush=True)
        return jsonify({"transcript": response})
    except Exception as e:
        app.logger.error(
            "German transcription failed: error_type=%s error=%s",
            type(e).__name__,
            e,
        )
        return jsonify({"error": str(e)}), 500


@app.route("/api/review", methods=["POST"])
def api_review():
    body = _json_object_body()
    if body is None:
        return jsonify({"ok": False, "error": "the request body must be a JSON object"}), 400
    transcript  = str(body.get("transcript") or "").strip()
    model       = str(body.get("model") or ("grok" if grok_text_on() else "claude")).strip()
    persona_name = str(body.get("persona_name") or "").strip()
    scene       = str(body.get("scene") or "").strip()
    source      = str(body.get("source") or "ki_sitzung").strip()
    problem = _transcript_problem(transcript)
    if problem:
        return problem

    is_guest = _de_is_guest()
    user_id = None if is_guest else _de_numeric_user_id()
    if not is_guest and user_id is None:
        return _identity_required_response()

    try:
        from core.language_review import not_reviewed, status, transcript_issue
        from providers.review_router import _parse_transcript_turns, run_review
        issue = transcript_issue(_parse_transcript_turns(transcript))
        if issue:                                              # F9: kept below, marked not reviewed; no reviewer is called
            result = {"feedback": not_reviewed(issue), "model": model}
        else:
            result = run_review(
                transcript,
                persona_name,
                scene,
                model,
                learner_name=resolve_user_display_name(request),
            )
    except Exception as e:
        return jsonify({"ok": False, "error": str(e), "model": model}), 502
    result = dict(result, reviewed=status(result.get("feedback")) == "reviewed")

    if is_guest:
        return jsonify({"ok": True, "guest": True, "saved": False, **result})

    try:
        session_id = save_review_session(
            transcript=transcript,
            persona_name=persona_name,
            scene=scene,
            feedback=result.get("feedback", {}),
            model=model,
            source=source,
            user_id=user_id,
            realtime_segments=clean_segments(body.get("realtime_segments")),
        )
        return jsonify({"ok": True, "saved": True, "session_id": session_id, **result})
    except Exception:
        # Preserve useful AI feedback while stating plainly that history was not
        # saved.  The log intentionally excludes transcript and feedback text.
        app.logger.exception(
            "German review history persistence failed for numeric user_id=%s",
            user_id,
        )
        return jsonify({
            "ok": True,
            "saved": False,
            "save_error": "history persistence failed",
            **result,
        })


@app.route("/api/gesprache/ai-turn", methods=["POST"])
def gesprache_ai_turn():
    data      = request.get_json(force=True)
    history   = data.get("history", [])
    persona   = data.get("persona", "").strip()
    scene     = data.get("scene", "").strip()
    model     = data.get("model", "grok" if grok_text_on() else "claude").strip()
    user_turn = data.get("user_turn", "")
    if not persona:
        return jsonify({"ok": False, "error": "persona required"}), 400
    try:
        import sys, os, time as _t
        sys.path.insert(0, os.path.dirname(__file__))
        from providers.review_router import run_chat_turn, ProviderError
        _t0 = _t.time()
        response = run_chat_turn(
            history,
            persona,
            scene,
            user_turn,
            model,
            learner_name=resolve_user_display_name(request),
        )
        print(f"[TIMING] ai_turn_ms={int((_t.time()-_t0)*1000)} model={model}", flush=True)
        return jsonify({"ok": True, "response": response, "model": model})
    except Exception as e:
        app.logger.error(
            "German AI turn failed: model=%s error_type=%s error=%s",
            model,
            type(e).__name__,
            e,
        )
        return jsonify({"ok": False, "error": str(e), "model": model}), 502


@app.route("/api/gesprache/speak", methods=["POST"])
def gesprache_speak():
    data  = request.get_json(force=True)
    text  = data.get("text", "").strip()
    voice = data.get("voice", "nova")   # nova/shimmer = female, onyx/echo = male
    if not text:
        return jsonify({"error": "text required"}), 400
    if voice not in ("alloy", "echo", "fable", "nova", "onyx", "shimmer"):
        voice = "nova"
    from openai import OpenAI as _OAI
    from flask import Response as _Resp
    api_key = get_secret("OPENAI_API_KEY", "openai", "api_key")
    if not api_key:
        print("[gesprache/speak] OpenAI API key not configured", flush=True)
        return jsonify({"error": "OpenAI API key not configured"}), 500
    client = _OAI(api_key=api_key, timeout=12.0)
    import time as _t
    _t0 = _t.time()

    # Open the streaming request eagerly, outside the generator, so a real
    # API failure (quota, auth, network) is caught here and returned as a
    # clean JSON error with a logged traceback -- not leaked into the lazily
    # -executed generator below, where Flask can no longer send an error
    # status once the response has started.
    try:
        ctx = client.audio.speech.with_streaming_response.create(
            model="tts-1",
            voice=voice,
            input=text,
        )
        r = ctx.__enter__()
    except Exception as e:
        print(f"[gesprache/speak] TTS request failed: {type(e).__name__}: {e}", flush=True)
        return jsonify({"error": str(e)}), 502

    _first = [True]

    def _stream():
        try:
            for chunk in r.iter_bytes(chunk_size=4096):
                if _first[0]:
                    print(f"[TIMING] tts_ttfb_ms={int((_t.time()-_t0)*1000)} chars={len(text)}", flush=True)
                    _first[0] = False
                yield chunk
        except Exception as e:
            print(f"[gesprache/speak] TTS stream interrupted: {type(e).__name__}: {e}", flush=True)
        finally:
            ctx.__exit__(None, None, None)

    return _Resp(_stream(), mimetype="audio/mpeg", direct_passthrough=True)


@app.route("/api/round-action", methods=["POST"])
def api_round_action():
    body = request.get_json(force=True)
    persona_slug = body.get("persona_slug", "").strip()
    action = body.get("action", "").strip()
    if not persona_slug or action not in ("close", "extend"):
        return jsonify({"ok": False, "error": "invalid params"}), 400
    if _de_is_guest():
        return jsonify({"ok": True, "guest": True})
    user_id = _de_numeric_user_id()
    if user_id is None:
        return _identity_required_response()
    user_key = str(user_id)
    if action == "close":
        close_round(user_key, persona_slug)
    elif action == "extend":
        extend_round(user_key, persona_slug)
    return jsonify({"ok": True})


@app.route("/api/gesprache-sessions")
def api_gesprache_sessions():
    limit = min(int(request.args.get("limit", 5)), 20)
    sessions = get_gesprache_sessions(limit=limit, user_id=_de_numeric_user_id())
    return jsonify(sessions)


@app.route("/api/gesprache-session/<stem>")
def api_gesprache_session_detail(stem):
    """Return the owner's session without internal partner metadata. Hide missing or foreign records."""
    from german_domain import _SESSIONS_DIR
    path = _SESSIONS_DIR / f"{stem}.json"
    if not path.exists():
        return jsonify({"ok": False, "error": "not found"}), 404
    data = json.loads(path.read_text())
    # Fail closed: only the owning user can fetch this session's detail.
    user_id = _de_numeric_user_id()
    if user_id is None or data.get("user_id") != user_id:
        return jsonify({"ok": False, "error": "not found"}), 404
    data.pop("partner_record", None)
    data.pop("partner_order", None)
    data.pop("partner_credential", None)
    data.pop("partner_version", None)
    return jsonify({"ok": True, "session": data})


@app.route("/api/persona-prompt")
def api_persona_prompt():
    persona_slug = request.args.get("persona", "")
    scene = request.args.get("scene", "")

    personas = get_personas()
    persona = next((p for p in personas if persona_to_slug(p["name"]) == persona_slug), None)
    if not persona:
        return jsonify({"error": "persona not found"}), 404

    user_id = _de_numeric_user_id()
    user_key = str(user_id) if user_id is not None else "anonymous"
    memory = get_persona_memory(user_key, persona_slug, create=user_id is not None)
    prompt = assemble_session_prompt(persona, scene, memory)
    brief = build_session_brief(persona, scene, memory)

    return jsonify({"prompt": prompt, "session_brief": brief})


# ── Send Grok Voice prompt to Telegram ───────────────────────────────────────

@app.route("/api/send-to-telegram", methods=["POST"])
def api_send_to_telegram():
    """Assemble the full Grok Voice system prompt and send it to Robert's
    Telegram chat via the bot. On mobile, Robert can copy the message and
    paste it directly into Grok Voice — no clipboard transfer needed."""
    import requests as _requests

    if _de_is_guest():
        return jsonify({"ok": False, "error": "Telegram nicht verfügbar im Gast-Modus."}), 403
    # The message goes to the owner's chat through the installation's bot, whoever asks, so only the owner may ask.
    refused = _owner_required_response()
    if refused:
        return refused

    data = request.json or {}
    persona_name = data.get("persona_name", "")
    scene_key    = data.get("scene_key", "")

    personas = get_personas()
    persona  = next((p for p in personas if p["name"] == persona_name), None)
    if not persona:
        return jsonify({"ok": False, "error": "persona not found"}), 404

    user_id = _de_numeric_user_id()
    if user_id is None:
        return _identity_required_response()
    user_key = str(user_id)
    memory = get_persona_memory(user_key, persona_to_slug(persona_name))
    prompt = assemble_session_prompt(persona, scene_key, memory)

    # Header line so it's easy to identify in the chat
    scene_label = scene_key.replace("_", " ").title() if scene_key else ""
    header = f"🎙 Grok Voice — {persona_name}"
    if scene_label:
        header += f" / {scene_label}"
    message = f"{header}\n\n{prompt}"

    # Telegram message limit is 4096 chars
    if len(message) > 4096:
        message = message[:4090] + "\n…"

    # rvsopenbot (bot_token) is the right choice here — it sends but does not poll,
    # so it has no message handler that could misinterpret the system prompt as a command.
    # minimoi_cmd_bot (polling_bot_token) is deliberately excluded: its message handler
    # would receive the prompt and attempt to match it against German session triggers.
    bot_token = get_secret("TELEGRAM_BOT_TOKEN", "telegram", "bot_token")
    if not bot_token:
        return jsonify({"ok": False, "error": "bot token not configured"}), 500

    resp = _requests.post(
        f"https://api.telegram.org/bot{bot_token}/sendMessage",
        json={"chat_id": ROBERT_CHAT_ID, "text": message},
        timeout=10,
    )

    if resp.ok:
        return jsonify({"ok": True})
    return jsonify({"ok": False, "error": resp.text}), 502


# ── Whereby host join — redirect only, host URL never exposed to client ───────

@app.route("/api/whereby-join")
def whereby_join():
    """Server-side redirect to Whereby host URL. Keeps the roomKey JWT off the client."""
    from flask import redirect as _redir
    refused = _owner_required_response()
    if refused:
        return refused
    if not WHEREBY_HOST_URL:
        return jsonify({"error": "Kein Raum konfiguriert."}), 404
    return _redir(WHEREBY_HOST_URL)


# ── Tutor brief — token generation (owner call from UI) ──────────────────────

@app.route("/api/tutor-brief/suggestion")
def api_tutor_brief_suggestion():
    """Return a pre-fill suggestion for the session-notes textarea.
    Pulled from the most recent human_session file — next_focus or top error.
    Returns {"suggestion": ""} when no human session exists yet.
    """
    refused = _owner_required_response()
    if refused:
        return refused
    suggestion = get_last_human_session_suggestion()
    return jsonify({"suggestion": suggestion})


@app.route("/api/tutor-brief/generate", methods=["POST"])
def api_tutor_brief_generate():
    """Generate a 48h shareable token for the pre-session tutor brief.
    Accepts optional JSON body: {"session_notes": "..."}.
    Returns token, expires, and brief_text for inline preview.
    """
    refused = _owner_required_response()
    if refused:
        return refused
    import time

    token   = secrets.token_urlsafe(16)
    expires = int(time.time()) + 48 * 3600

    # Robert's typed intent — optional; empty string is valid
    body         = request.get_json(silent=True) or {}
    session_notes = body.get("session_notes", "")

    brief = build_tutor_brief(session_notes)

    PORTAL_AUTH_DIR.mkdir(parents=True, exist_ok=True)
    briefs_file = PORTAL_AUTH_DIR / "tutor_briefs.json"
    briefs = {}
    if briefs_file.exists():
        try:
            briefs = json.loads(briefs_file.read_text())
        except Exception:
            briefs = {}

    # Prune expired tokens
    now = int(time.time())
    briefs = {k: v for k, v in briefs.items() if v.get("expires", 0) > now}

    briefs[token] = {"expires": expires, "brief": brief, "created": now}
    briefs_file.write_text(json.dumps(briefs, indent=2, ensure_ascii=False))

    return jsonify({"token": token, "expires": expires, "brief_text": brief})


# ── Tutor brief — public read-only view (no login required) ──────────────────

@app.route("/tutor-brief/<token>")
def tutor_brief(token):
    """Public shareable pre-session brief for the tutor. Token expires in 48h."""
    import time

    briefs_file = PORTAL_AUTH_DIR / "tutor_briefs.json"
    if not briefs_file.exists():
        return "Brief nicht gefunden.", 404

    try:
        briefs = json.loads(briefs_file.read_text())
    except Exception:
        return "Brief nicht gefunden.", 404

    entry = briefs.get(token)
    if not entry:
        return "Brief nicht gefunden.", 404
    if entry.get("expires", 0) < int(time.time()):
        return "Dieser Brief ist abgelaufen.", 410

    brief = entry["brief"]
    return render_template("tutor_brief.html", brief=brief)


# ── Google Drive OAuth ───────────────────────────────────────────────────────

def _google_client_config():
    client_id     = get_secret("GOOGLE_CLIENT_ID", "google_oauth", "client_id")
    client_secret = get_secret("GOOGLE_CLIENT_SECRET", "google_oauth", "client_secret")
    if not client_id or not client_secret:
        return None
    return {
        "web": {
            "client_id":     client_id,
            "client_secret": client_secret,
            "auth_uri":      "https://accounts.google.com/o/oauth2/auth",
            "token_uri":     "https://oauth2.googleapis.com/token",
            "redirect_uris": [GOOGLE_REDIRECT_URI],
        }
    }


def _get_google_credentials():
    """Return valid Credentials or None if not authorised."""
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request as GRequest

    client_id     = get_secret("GOOGLE_CLIENT_ID", "google_oauth", "client_id")
    client_secret = get_secret("GOOGLE_CLIENT_SECRET", "google_oauth", "client_secret")
    refresh_token = get_secret("GOOGLE_REFRESH_TOKEN", "google_oauth", "refresh_token")

    if not all([client_id, client_secret, refresh_token]):
        return None

    creds = Credentials(
        token=None,
        refresh_token=refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=client_id,
        client_secret=client_secret,
        scopes=GOOGLE_SCOPES,
    )
    creds.refresh(GRequest())
    return creds


@app.route("/api/google/status")
def api_google_status():
    client_id     = get_secret("GOOGLE_CLIENT_ID", "google_oauth", "client_id")
    refresh_token = get_secret("GOOGLE_REFRESH_TOKEN", "google_oauth", "refresh_token")
    return jsonify({
        "configured": bool(client_id),
        "authed":     bool(refresh_token),
    })


@app.route("/api/google/auth")
def api_google_auth():
    from google_auth_oauthlib.flow import Flow
    cfg = _google_client_config()
    if not cfg:
        return (
            "Google OAuth credentials not configured. "
            "Store client_id and client_secret in keyring under service 'google_oauth'."
        ), 503

    flow = Flow.from_client_config(cfg, scopes=GOOGLE_SCOPES,
                                   redirect_uri=GOOGLE_REDIRECT_URI)
    auth_url, state = flow.authorization_url(access_type="offline", prompt="consent")
    session["google_oauth_state"] = state
    return redirect(auth_url)


@app.route("/api/google/callback")
def api_google_callback():
    from google_auth_oauthlib.flow import Flow

    cfg = _google_client_config()
    flow = Flow.from_client_config(
        cfg, scopes=GOOGLE_SCOPES,
        redirect_uri=GOOGLE_REDIRECT_URI,
        state=session.get("google_oauth_state"),
    )
    flow.fetch_token(authorization_response=request.url)
    creds = flow.credentials
    # Persist refresh token to keyring on Mac dev; silently skip on EC2 (no keyring).
    try:
        import keyring as _kr
        _kr.set_password("google_oauth", "refresh_token", creds.refresh_token)
    except Exception:
        pass
    return redirect("/gesprache?tab=konversation&google_auth=ok")


@app.route("/api/google/latest-transcript")
def api_google_latest_transcript():
    # The refusal comes before the import: a caller who is not the owner learns nothing about this
    # installation, not even whether the Google client library is present.
    refused = _owner_required_response()
    if refused:
        return refused
    from googleapiclient.discovery import build

    creds = _get_google_credentials()
    if not creds:
        return jsonify({"error": "not_authed", "auth_url": "/api/google/auth"}), 401

    service = build("drive", "v3", credentials=creds)

    # Search for the most recently modified Google Doc with "transcript" in the name
    results = service.files().list(
        q=(
            "(name contains 'transcript' or name contains 'Transcript') "
            "and mimeType='application/vnd.google-apps.document' "
            "and trashed=false"
        ),
        orderBy="modifiedTime desc",
        pageSize=5,
        fields="files(id, name, modifiedTime)",
    ).execute()

    files = results.get("files", [])
    if not files:
        return jsonify({"error": "No transcript files found in Drive."}), 404

    # Export the newest as plain text
    file_id   = files[0]["id"]
    file_name = files[0]["name"]
    content   = service.files().export(fileId=file_id, mimeType="text/plain").execute()
    text = content.decode("utf-8") if isinstance(content, bytes) else str(content)

    return jsonify({"ok": True, "text": text, "file_name": file_name})


def _deployed_commit_sha() -> str | None:
    """Best-effort git SHA of the worktree this process is actually
    running from, so /health can make dev/prod code drift visible instead
    of silently assumed. Never raises -- a missing git binary or a
    checkout with no .git (e.g. a stripped container image) just omits
    the field rather than breaking health checks."""
    try:
        import subprocess
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(Path(__file__).resolve().parents[2]),
            capture_output=True, text=True, timeout=2,
        )
        return result.stdout.strip() if result.returncode == 0 else None
    except Exception:
        return None


def _deployed_commit_is_dirty() -> bool | None:
    """True if the running worktree has uncommitted changes -- reporting a
    commit SHA next to a dirty tree is actively misleading (the SHA names
    a state the process isn't fully running). None only if git itself
    couldn't answer (e.g. no .git present); that case already has no SHA
    to be misleading about."""
    try:
        import subprocess
        result = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(Path(__file__).resolve().parents[2]),
            capture_output=True, text=True, timeout=2,
        )
        return bool(result.stdout.strip()) if result.returncode == 0 else None
    except Exception:
        return None


_DEPLOYED_COMMIT_SHA = _deployed_commit_sha()
_DEPLOYED_COMMIT_DIRTY = _deployed_commit_is_dirty()


@app.route("/health")
def health():
    return {
        "status": "ok",
        "service": "german",
        "commit": _DEPLOYED_COMMIT_SHA,
        "dirty": _DEPLOYED_COMMIT_DIRTY,
    }


@app.route("/api/personas")
def api_personas():
    return jsonify(get_personas())

# ── Main ──────────────────────────────────────────────────────────────────────

def install_partner_tutor(settings=None):
    """INIT-2026-0036. Use injected or private trial settings. A missing or invalid setup leaves pages alone."""
    try:
        if settings is None:
            folder = os.environ.get("MINIMOI_TUTOR_DIR")
            if not folder:
                return False
            from core.domain_operations.tutor_settings import load_trial
            settings = load_trial("german", folder)
        from core.domain_operations.tutor_startup import install_tutor
        from core.domain_operations.tutor_words import german_rows
        from german_domain import (_SESSIONS_DIR, visible_word, _PHRASEBOOK_FILE, add_partner_word,
                                   remove_partner_word)
        from types import SimpleNamespace
        installed = install_tutor(app, language="german", root=_SESSIONS_DIR.parent,
                                  vocabulary_rows=lambda owner: german_rows(_PHRASEBOOK_FILE, owner),
                                  word_list=SimpleNamespace(add=add_partner_word, remove=remove_partner_word),
                                  read_word=visible_word, settings=settings)
        if installed:
            app.config["PARTNER_TUTOR"] = settings
        return installed
    except Exception:
        app.logger.warning("Partner tutor unavailable. Specialist pages remain available.")
        return False


def main():
    install_partner_tutor(app.config.get("PARTNER_TUTOR"))
    port = int(os.environ.get("PORT", 8767))
    app.run(host="0.0.0.0", port=port, debug=False)


if __name__ == "__main__":
    main()
