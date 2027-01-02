"""
html_server.py — Portuguese language domain. Conversas shares the INIT-2026-0036 Language writer.

Spec 2: shell + pages.
Spec 3: Conversas — voice sessions, port of Mein Deutsch Gespräche.
Run: PORT=8770 venv/bin/python3 html_server.py
"""

SESSIONS_PER_ROUND = 5

import json
import fcntl
import threading
import os
import secrets
import sys
from pathlib import Path

from flask import Flask, jsonify, render_template, request
from flask import Response as FlaskResponse
from flask_cors import CORS
from werkzeug.exceptions import HTTPException

BASE_DIR  = Path(__file__).parent
REPO_ROOT = BASE_DIR.parent.parent

sys.path.insert(0, str(REPO_ROOT))
from core.durable_files import write_bytes
from core.get_secret import get_secret
from domains.portuguese.session_files import append_session, history_path
from core.domain_operations.tutor_words import source_name
from utils.article_selection import apply_source_cap as _apply_source_cap
from core.identity import resolve_user_display_name, resolve_user_id
from core.photo_store import install_photo_route
from core.realtime_voice.bootstrap import create_bootstrap_blueprint
from core.realtime_voice.capabilities import realtime_choices
from core.realtime_voice.measurements import clean_segments, create_measurements_blueprint, measure_mode

app = Flask(
    __name__,
    template_folder=str(BASE_DIR / "templates"),
    static_folder=str(BASE_DIR / "static"),
)
CORS(app)
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 86400


# ── API answers are always JSON (#474) ───────────────────────────────────────
# The Conversas page reads every /api/ answer as JSON. Flask's own error pages
# are HTML, so a malformed body or an unexpected exception reached the browser
# as "Unexpected token '<' ... is not valid JSON". Page routes keep Flask's
# normal behaviour. Mirrors domains/german/html_server.py.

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
        "Portuguese API request failed: path=%s error_type=%s",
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

_PERSONA_VOICES = {
    "Maria":    {"legacy": "nova", "openai": "marin", "xai": "ara"},
    "Carlos":   {"legacy": "onyx", "openai": "cedar", "xai": "rex"},
    "Lucas":    {"legacy": "onyx", "openai": "cedar", "xai": "rex"},
    "Juliana":  {"legacy": "nova", "openai": "marin", "xai": "ara"},
}


def _grok_text_on() -> bool:
    """Grok for Portuguese text, on unless the host sets PORTUGUESE_GROK_TEXT=off (#466)."""
    return os.environ.get("PORTUGUESE_GROK_TEXT", "").strip().lower() != "off"


def _persona_voices(name: str) -> dict:
    return dict(_PERSONA_VOICES.get(
        name,
        {"legacy": "alloy", "openai": "alloy", "xai": "sal"},
    ))


def _get_realtime_persona(persona_slug: str):
    """get_persona() callback for the shared realtime-voice bootstrap
    endpoint -- this function IS the allow-list of permitted personas and
    scenes for Portuguese (build spec Section 5)."""
    persona = next(
        (p for p in _load_personas() if _name_to_slug(p["name"]) == persona_slug),
        None,
    )
    if not persona:
        return None
    persona_name = persona.get("name", "")
    matches = list((BASE_DIR / "personas").glob(f"{persona_slug}*.txt"))
    prompt_txt = (
        matches[0].read_text(encoding="utf-8").strip()
        if matches
        else persona.get("description", f"Você é {persona_name}.")
    )
    return {
        "name": persona_name,
        "prompt_txt": prompt_txt,
        "scenes": persona.get("speaking_prompts", {}),
        "voices": _persona_voices(persona_name),
    }


app.register_blueprint(create_bootstrap_blueprint(
    domain="portuguese",
    locale="pt-BR",
    get_persona=_get_realtime_persona,
    is_production=lambda: os.environ.get("MINIMOI_ROLE") != "development",
    lesson=True,
))
# What the page measured about its realtime calls; German registers the identical route.
app.register_blueprint(create_measurements_blueprint(
    domain="portuguese", data_dir=lambda: _PT_DATA_DIR, user_id=lambda: _request_user_id(),
    is_guest=lambda: _request_user_tier_exact() == "guest",
))

# Optional photos are stored data, not git; German installs the identical route.
install_photo_route(app, "portuguese", BASE_DIR / "data", BASE_DIR / "static" / "photos")

_REALTIME_VOICE_STATIC_DIR = REPO_ROOT / "core" / "realtime_voice" / "static"


@app.route("/static/realtime-voice/<path:filename>")
def realtime_voice_static(filename):
    """Serves the shared realtime-voice JS controller/adapters -- one
    source of truth in core/realtime_voice/static/, not duplicated per
    domain. German registers the identical route (see
    domains/german/html_server.py)."""
    from flask import send_from_directory
    return send_from_directory(_REALTIME_VOICE_STATIC_DIR, filename)


def _init_sentry():
    try:
        import sentry_sdk
        from sentry_sdk.integrations.flask import FlaskIntegration
        dsn = os.environ.get("SENTRY_DSN")
        if not dsn:
            try:
                dsn = get_secret("SENTRY_DSN")
            except Exception:
                return
        sentry_sdk.init(
            dsn=dsn,
            integrations=[FlaskIntegration()],
            traces_sample_rate=0.1,
            environment=os.environ.get("FLASK_ENV", "production"),
        )
    except ImportError:
        pass


_init_sentry()


import datetime as _dt

_PT_DATA_DIR = Path(
    os.environ.get("PORTUGUESE_DATA_DIR", str(BASE_DIR / "data"))
).expanduser()

_PT_UNIVERSAL_HEADER = """\
=== SESSION INSTRUCTIONS — READ BEFORE STARTING ===

You are playing a character in a Brazilian Portuguese language practice session. These rules override everything else. Follow them exactly.

0. VOICE AND GENDER: Play the character exactly as described below — including gender. Never switch. Non-negotiable.

1. SCENARIO AND MEDIUM: Follow the scenario setup exactly. If it says you are at a padaria, stay at the padaria. Never change the setting mid-session.

2. NO NAME PREFIX: Do not announce your name before each turn.
   Wrong: "Maria: Olá!"
   Correct: "Olá!"

3. LANGUAGE: Always respond in Brazilian Portuguese. Never switch to English unless I say "English please."

4. CORRECTIONS: If I make a grammatical error, gently use the correct form naturally. Do not break character.

5. START TRIGGER: Do not begin until I say "Start today's session", "Start session", or "Vamos começar." Wait in silence — do not acknowledge or ask.

6. STAY IN CHARACTER: Do not comment on the exercise or your role. You are the character.

=== CHARACTER AND SCENARIO BELOW ===""".strip()

_PT_UNIVERSAL_FOOTER = """\
=== HOW TO END THIS SESSION ===

PREFERRED: Stop voice mode yourself first, then type "End session. Give me the transcript."
This prevents the transcript from being read aloud.

VOICE TRIGGER: If the learner says "end session" or "encerrar sessão" while in voice mode —
1. Stop speaking immediately. Do not say anything else.
2. Exit voice mode silently.
3. Output the transcript block below in text only. Do not read it aloud.

Output ONLY this block — nothing before or after, no commentary:

---SESSION---
Date: [today's date as YYYY-MM-DD]
Persona: [character name]
Scenario: [scenario_label]
Duration: [number only — e.g. 12]
Mode: voice

[Character name]: [their exact words]
[Learner name]: [the learner's exact words]
[continue alternating turns in order...]
---END---

Every turn in order, no skips. Use --- not em-dashes. Duration is a number only. Nothing before ---SESSION---. Nothing after ---END---.""".strip()


def _writing_sessions_path(user_id) -> Path:
    key = str(user_id) if user_id is not None else "anonymous"
    return _PT_DATA_DIR / "writing_sessions" / f"user_{key}.json"


def _conversas_sessions_path(user_id) -> Path:
    return history_path(_PT_DATA_DIR, user_id)


_JSON_APPEND_LOCK = threading.Lock()


def _append_json_list(path: Path, key: str, item: dict) -> None:
    """Append item under key. Refuses to replace an unreadable file. Concurrent saves wait on
    a thread lock and a sidecar flock so both items remain (macOS flock is per process).
    write_bytes leaves the previous file whole if the write stops (specs/keep-all-tutor-sessions.md)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(path.name + ".lock")
    with _JSON_APPEND_LOCK:
        with open(lock_path, "a+b") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            if path.exists():
                try:
                    loaded = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError, UnicodeError) as exc:
                    raise OSError(f"{path.name} is unreadable") from exc
                if not isinstance(loaded, dict):
                    raise OSError(f"{path.name} is unreadable")
                data = loaded
            else:
                data = {key: []}
            bucket = data.setdefault(key, [])
            if not isinstance(bucket, list):
                raise OSError(f"{path.name} is unreadable")
            bucket.append(item)
            write_bytes(path, json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8"))


def _pt_save_writing_entry(user_id, mode: str, text_original: str,
                            text_corrected: str = "", notes: list = None) -> dict:
    """Keep every writing text. Refuses to replace an unreadable file."""
    path = _writing_sessions_path(user_id)
    entry = {
        "id": f"pt_ws_{_dt.datetime.now().strftime('%Y%m%d_%H%M%S')}",
        "user_id": user_id,
        "created_at": _dt.datetime.now().isoformat(),
        "mode": mode,
        "text_original": text_original,
        "text_corrected": text_corrected,
        "notes": notes or [],
        "timestamp": _dt.datetime.now().isoformat(),
    }
    _append_json_list(path, "entries", entry)
    _publish_activity()
    return entry


def _pt_get_writing_sessions(user_id, limit: int = 10) -> list:
    entries = []
    # Per-user file (current)
    path = _writing_sessions_path(user_id)
    if path.exists():
        try:
            entries = json.loads(path.read_text()).get("entries", [])
        except Exception:
            pass
    # Legacy flat file (pre-multiuser migration — merge to avoid data loss)
    legacy = _PT_DATA_DIR / "writing_sessions.json"
    if legacy.exists():
        try:
            legacy_entries = json.loads(legacy.read_text()).get("entries", [])
            seen = {e.get("id") for e in entries}
            entries += [e for e in legacy_entries if e.get("id") not in seen]
        except Exception:
            pass
    entries.sort(key=lambda e: e.get("created_at") or e.get("timestamp") or "", reverse=True)
    return entries[:limit]


def _pt_save_conversas_session(user_id, session_data: dict) -> None:
    """Keep every session. Report damaged history to the page without replacing it."""
    try:
        append_session(_conversas_sessions_path(user_id), session_data)
    except ValueError as exc:
        raise OSError("Conversation history is unreadable") from exc
    _publish_activity()


def _publish_activity() -> None:
    """Portuguese's activity record for CoS (CoS 1.2 spec section 4.3), after each save. Off unless configured;
    never fails the save it follows (domains/portuguese/activity.py)."""
    from domains.portuguese import activity
    activity.after_save()


def _pt_get_conversas_sessions(user_id, limit: int = 10) -> list:
    """Limit the view only. A negative slice must not expose the whole archive."""
    if type(limit) is not int or limit <= 0:
        return []
    sessions = []
    # Per-user JSON file (current)
    path = _conversas_sessions_path(user_id)
    if path.exists():
        try:
            sessions = json.loads(path.read_text()).get("sessions", [])
        except Exception:
            pass
    # Partner operation IDs and origin references are private to the tutor.
    for row in sessions:
        if isinstance(row, dict):
            row.pop("partner_record", None)
            row.pop("partner_order", None)
            row.pop("partner_credential", None)
            row.pop("partner_version", None)
    # Fail closed: no resolved user_id means no proven identity, so skip
    # the Postgres legacy-session merge entirely rather than surface the
    # ownerless (user_id IS NULL) bucket to an unauthenticated request.
    if user_id is None:
        # Equal timestamps occur during practice. The newest append comes first.
        sessions.reverse()
        sessions.sort(key=lambda row: row.get("created_at") or row.get("date") or "", reverse=True)
        return sessions[:limit]
    # Postgres historical sessions (pre-JSON migration — merge to avoid data loss)
    try:
        conn = _db_conn()
        with conn, conn.cursor() as cur:
            # 29 Dec (issue 1034): the ownerless rows are the owner's sessions from before accounts existed. They went
            # to every signed-in user. Only a request the portal marks as the owner's sees them now; a missing header
            # means the request did not come through the portal, and is not the owner either.
            legacy = _request_user_tier_exact() == "owner"
            cur.execute(
                """SELECT id, date, persona, scenario, source, created_at
                   FROM portuguese.sessions
                   WHERE (user_id IS NULL AND %s) OR user_id = %s
                   ORDER BY created_at DESC LIMIT %s""",
                (legacy, user_id, limit),
            )
            rows = cur.fetchall()
        seen_ids = {s.get("id") for s in sessions}
        for r in rows:
            pg_id = f"pg_{r[0]}"
            if pg_id not in seen_ids:
                sessions.append({
                    "id": pg_id,
                    "date": str(r[1]),
                    "persona": r[2],
                    "scenario": r[3],
                    "source": r[4],
                    "created_at": r[5].isoformat() if r[5] else "",
                })
        conn.close()
    except Exception:
        pass
    sessions.sort(key=lambda s: s.get("created_at") or s.get("date") or "", reverse=True)
    return sessions[:limit]


def _ensure_persona_progress_table():
    try:
        conn = _db_conn()
        with conn, conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS portuguese.persona_progress (
                    id               SERIAL PRIMARY KEY,
                    user_id          INTEGER REFERENCES auth.users(id) ON DELETE CASCADE,
                    persona_slug     VARCHAR(100) NOT NULL,
                    current_round    INTEGER DEFAULT 1,
                    sessions_in_round INTEGER DEFAULT 0,
                    sessions_total   INTEGER DEFAULT 0,
                    last_session_at  TIMESTAMP,
                    UNIQUE(user_id, persona_slug)
                )
            """)
            cur.execute(
                "ALTER TABLE portuguese.persona_progress"
                " ADD COLUMN IF NOT EXISTS round_limit INTEGER DEFAULT 5"
            )
    except Exception as e:
        print(f"[portuguese] migration persona_progress: {e}", flush=True)


_ensure_persona_progress_table()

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


# ── Article selection ─────────────────────────────────────────────────────────

_LEITURA_SOURCES_FILE = BASE_DIR / "data" / "leitura_sources.json"


def _load_leitura_selection_config() -> dict:
    try:
        data = json.loads(_LEITURA_SOURCES_FILE.read_text())
        return data.get("article_selection", {})
    except Exception:
        return {}




# ── Personas ──────────────────────────────────────────────────────────────────

_PERSONAS_JSON = BASE_DIR / "data" / "personas.json"


def _load_personas() -> list:
    try:
        return json.loads(_PERSONAS_JSON.read_text(encoding="utf-8"))
    except Exception:
        return []


def _name_to_slug(name: str) -> str:
    return name.lower().replace(" ", "_").replace("-", "_")


def _persona_voice(persona: dict) -> str:
    """Legacy TTS compatibility; realtime uses _persona_voices()."""
    return _persona_voices(persona.get("name", ""))["legacy"]


# ── DB helpers ────────────────────────────────────────────────────────────────

def _db_conn():
    # No hardcoded fallback: dev and production point at different
    # databases with different passwords (rotated 2026-07-16/17), so a
    # stale default here silently connecting to the wrong database -- or
    # to a dead password -- is exactly how this class of bug reaches
    # production undetected. environment_scoped=True also means this can
    # never fall through to production's SSM parameter from a dev Mac.
    import psycopg2
    db_url = get_secret("DATABASE_URL", "minimoi-dev-db", "database_url", environment_scoped=True)
    return psycopg2.connect(db_url)


def _save_session(user_id, date_str, persona, scenario, source,
                  raw_transcript, reviewer_output, model, duration_min):
    try:
        conn = _db_conn()
        with conn, conn.cursor() as cur:
            cur.execute(
                """INSERT INTO portuguese.sessions
                   (user_id, date, persona, scenario, source,
                    raw_transcript, reviewer_output, model, duration_estimate_min)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                   RETURNING id""",
                (user_id, date_str, persona, scenario, source,
                 raw_transcript,
                 json.dumps(reviewer_output, ensure_ascii=False) if reviewer_output else None,
                 model, duration_min),
            )
            return cur.fetchone()[0]
    except Exception as e:
        print(f"[portuguese] session save error: {e}", flush=True)
        return None
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _get_sessions(user_id, limit=5) -> list:
    # Fail closed: no resolved user_id means no proven identity, so no
    # sessions are returned — never fall back to an unfiltered query.
    if not user_id:
        return []
    try:
        conn = _db_conn()
        with conn, conn.cursor() as cur:
            cur.execute(
                """SELECT id, date, persona, scenario, source, created_at
                   FROM portuguese.sessions
                   WHERE user_id = %s
                   ORDER BY created_at DESC LIMIT %s""",
                (user_id, limit),
            )
            rows = cur.fetchall()
        return [
            {
                "id":       r[0],
                "date":     str(r[1]),
                "persona":  r[2],
                "scenario": r[3],
                "source":   r[4],
            }
            for r in rows
        ]
    except Exception as e:
        print(f"[portuguese] sessions fetch error: {e}", flush=True)
        return []
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _request_user_id():
    """Delegates to the shared resolver — see core/identity.py."""
    return resolve_user_id(request)


def _request_user_tier() -> str:
    return request.headers.get("X-Minimoi-User-Tier", "guest")


def _owner_required_response():
    """Refuse unless the portal says the caller is the owner; None when it does.

    For routes that send to the owner's Telegram chat through the installation's bot, whoever asks.
    A missing tier header is refused as well: the portal sets it on every request it forwards, so its
    absence means the request did not come through the portal. Same rule as the German backend.
    """
    if request.headers.get("X-Minimoi-User-Tier") != "owner":
        return jsonify({"ok": False, "error": "owner required"}), 403
    return None


def _request_user_tier_exact():
    """The tier the portal set, or None when it set none or there is no request."""
    from flask import has_request_context
    return request.headers.get("X-Minimoi-User-Tier") if has_request_context() else None


# ── Translation ───────────────────────────────────────────────────────────────

_deepl_client: object | None = None


def _get_deepl_client():
    global _deepl_client
    if _deepl_client is not None:
        return _deepl_client
    try:
        import deepl as _deepl
        api_key = get_secret("DEEPL_API_KEY", "deepl", "api_key")
        if not api_key:
            return None
        _deepl_client = _deepl.Translator(api_key)
        return _deepl_client
    except Exception:
        return None


def _translate_phrase(text: str) -> tuple[str, str]:
    """Returns (translation, source). Source: 'cache', 'deepl', or 'claude'."""
    key = text.lower().strip()
    try:
        conn = _db_conn()
        with conn, conn.cursor() as cur:
            cur.execute(
                "SELECT english FROM portuguese.translation_cache WHERE portuguese = %s", (key,)
            )
            row = cur.fetchone()
        if row:
            return row[0], "cache"
    except Exception:
        pass

    translation = ""
    source = ""
    try:
        translator = _get_deepl_client()
        if translator:
            result = translator.translate_text(text, source_lang="PT", target_lang="EN-US")
            translation = result.text
            source = "deepl"
    except Exception:
        global _deepl_client
        _deepl_client = None

    if not translation:
        try:
            import anthropic
            api_key = get_secret("ANTHROPIC_API_KEY", "anthropic", "api_key")
            if api_key:
                client = anthropic.Anthropic(api_key=api_key)
                resp = client.messages.create(
                    model="claude-haiku-4-5-20251001",
                    max_tokens=100,
                    system="Translate the Portuguese word or phrase to English. Return only the translation, nothing else.",
                    messages=[{"role": "user", "content": text}],
                )
                translation = resp.content[0].text.strip()
                source = "claude"
        except Exception:
            pass

    if translation:
        try:
            conn = _db_conn()
            with conn, conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO portuguese.translation_cache (portuguese, english)"
                    " VALUES (%s, %s) ON CONFLICT (portuguese) DO NOTHING",
                    (key, translation),
                )
        except Exception:
            pass

    return translation, source


# ── Grammar correction ────────────────────────────────────────────────────────

_CORRECTION_SYSTEM = """Você é um professor de português brasileiro.
Corrija o texto do estudante e retorne SOMENTE um JSON válido:
{"corrected": "texto corrigido", "translation": "English translation", "notes": ["nota curta 1", "nota curta 2"]}
Máximo 3 notas. Seja específico e encorajador. Notes em português."""


def _run_correction(text: str) -> dict:
    try:
        import anthropic
        api_key = get_secret("ANTHROPIC_API_KEY", "anthropic", "api_key")
        if not api_key:
            return {"corrected": text, "translation": "", "notes": []}
        client = anthropic.Anthropic(api_key=api_key)
        resp = client.messages.create(
            model="claude-haiku-4-5-20251001",
            max_tokens=600,
            system=_CORRECTION_SYSTEM,
            messages=[{"role": "user", "content": text}],
        )
        raw = resp.content[0].text.strip()
        if raw.startswith("```"):
            raw = raw.split("```")[1]
            if raw.startswith("json"):
                raw = raw[4:]
        parsed = json.loads(raw.strip())
        return {
            "corrected":    parsed.get("corrected", text),
            "translation":  parsed.get("translation", ""),
            "notes":        parsed.get("notes", []),
        }
    except Exception as e:
        print(f"[portuguese] correction error: {e}", flush=True)
        return {"corrected": text, "translation": "", "notes": []}


# ── Vocabulary helpers ────────────────────────────────────────────────────────

class VocabularyUnavailable(RuntimeError):
    """The vocabulary store couldn't be reached -- distinct from a
    resolved, successful query that legitimately found zero rows.
    Conflating the two (returning [] either way) is exactly how a broken
    DATABASE_URL produced a silently-empty Palavras page instead of a
    visible error."""


def _get_vocabulary(user_id, source=None, status=None, limit=100, *, word_id=None) -> list:
    # Fail closed: no resolved user_id means no proven identity, so no
    # vocabulary is returned — never fall back to an unfiltered query.
    if user_id is None:
        return []
    try:
        conn = _db_conn()
        with conn, conn.cursor() as cur:
            clauses = ["user_id = %s", "(status IS NULL OR status <> 'oculto')"]
            params: list = [user_id]
            if word_id is not None:
                clauses.append("id = %s")
                params.append(word_id)
            if source:
                clauses.append("source = %s")
                params.append(source)
            if status:
                clauses.append("status = %s")
                params.append(status)
            where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
            params.append(limit)
            cur.execute(
                f"SELECT id, portuguese, english, source, source_sentence, status, added_at"
                f" FROM portuguese.vocabulary {where}"
                f" ORDER BY added_at DESC LIMIT %s",
                params,
            )
            rows = cur.fetchall()
        return [
            {
                "id": r[0], "portuguese": r[1], "english": r[2],
                "source": source_name(r[3]), "source_sentence": r[4],
                "status": r[5] or "biblioteca",
                "added": str(r[6])[:10] if r[6] else "",
            }
            for r in rows
        ]
    except Exception as e:
        print(f"[portuguese] vocabulary fetch error: {type(e).__name__}", flush=True)
        raise VocabularyUnavailable(str(type(e).__name__)) from e



def visible_word(user_id, local_id):
    """INIT-2026-0036. Return one owned, visible vocabulary row. Never fall back to a text match."""
    if type(user_id) is not int or user_id <= 0 or not isinstance(local_id, str):
        return None
    if not local_id.isascii() or not local_id.isdigit() or not 0 < len(local_id) <= 10:
        return None
    rows = _get_vocabulary(user_id, limit=1, word_id=int(local_id))
    return rows[0] if rows else None


def _get_leitura_notes(user_id, limit=20) -> list:
    # Fail closed: no resolved user_id means no proven identity, so no
    # notes are returned — never fall back to an unfiltered query.
    if user_id is None:
        return []
    try:
        conn = _db_conn()
        with conn, conn.cursor() as cur:
            cur.execute(
                "SELECT id, article_title, original, corrected, created_at"
                " FROM portuguese.leitura_notes"
                " WHERE user_id = %s ORDER BY created_at DESC LIMIT %s",
                (user_id, limit),
            )
            rows = cur.fetchall()
        return [
            {
                "id": r[0], "article_title": r[1] or "",
                "original": r[2] or "", "corrected": r[3] or "",
                "date": str(r[4])[:10] if r[4] else "",
            }
            for r in rows
        ]
    except Exception as e:
        print(f"[portuguese] leitura notes fetch error: {e}", flush=True)
        return []


def _get_persona_progress(user_id) -> dict:
    """Returns {persona_slug: {round, sessions_in_round, sessions_total, ready}}"""
    try:
        conn = _db_conn()
        with conn, conn.cursor() as cur:
            if user_id is not None:
                cur.execute(
                    "SELECT persona_slug, current_round, sessions_in_round, sessions_total,"
                    " COALESCE(round_limit, %s)"
                    " FROM portuguese.persona_progress WHERE user_id = %s",
                    (SESSIONS_PER_ROUND, user_id),
                )
            else:
                return {}
            rows = cur.fetchall()
        return {
            r[0]: {
                "round": r[1],
                "sessions_in_round": r[2],
                "sessions_total": r[3],
                "round_limit": r[4] or SESSIONS_PER_ROUND,
                "ready": r[2] >= (r[4] or SESSIONS_PER_ROUND),
            }
            for r in rows
        }
    except Exception as e:
        print(f"[portuguese] persona_progress fetch error: {e}", flush=True)
        return {}


def _update_persona_progress(user_id, persona_slug: str):
    try:
        conn = _db_conn()
        with conn, conn.cursor() as cur:
            cur.execute(
                """INSERT INTO portuguese.persona_progress
                   (user_id, persona_slug, current_round, sessions_in_round, sessions_total, last_session_at)
                   VALUES (%s, %s, 1, 1, 1, NOW())
                   ON CONFLICT (user_id, persona_slug) DO UPDATE SET
                     sessions_in_round = portuguese.persona_progress.sessions_in_round + 1,
                     sessions_total    = portuguese.persona_progress.sessions_total + 1,
                     last_session_at   = NOW()""",
                (user_id, persona_slug),
            )
    except Exception as e:
        print(f"[portuguese] persona_progress update error: {e}", flush=True)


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
    return render_template("portuguese_landing.html", active="landing",
                           tip=_load_tip("portuguese.landing"))


@app.route("/leitura")
def leitura():
    return render_template("portuguese_leitura.html", active="leitura",
                           tip=_load_tip("portuguese.leitura"))


@app.route("/conversas")
def conversas():
    user_id = _request_user_id()
    personas = _load_personas()
    for p in personas:
        p["slug"] = _name_to_slug(p["name"])
    sessions = _pt_get_conversas_sessions(user_id, limit=5)
    persona_progress = _get_persona_progress(user_id)
    realtime_voice_enabled = (
        os.environ.get("VOICE_REALTIME_UI_ENABLED", "").lower()
        in {"1", "true", "yes", "on"}
        or bool(request.args.get("realtime_voice"))
    )
    learner_name = resolve_user_display_name(request)
    return render_template(
        "portuguese_conversas.html",
        active="conversas",
        personas=personas,
        sessions=sessions,
        persona_progress=persona_progress,
        sessions_per_round=SESSIONS_PER_ROUND,
        realtime_voice_enabled=realtime_voice_enabled,
        realtime_choices=realtime_choices("pt-BR"),
        realtime_measure=measure_mode(),
        # Grok for text, on unless the host sets PORTUGUESE_GROK_TEXT=off (#466). Claude stays the selected default.
        grok_text=_grok_text_on(),
        learner_name=learner_name,
        tip=_load_tip("portuguese.conversas"),
    )


@app.route("/escrita")
def escrita():
    user_id = _request_user_id()
    writing_sessions = _pt_get_writing_sessions(user_id, limit=5)
    return render_template("portuguese_escrita.html", active="escrita",
                           writing_sessions=writing_sessions,
                           tip=_load_tip("portuguese.escrita"))


@app.route("/palavras")
def palavras():
    user_id = _request_user_id()
    vocabulary_unavailable = False
    try:
        entries = _get_vocabulary(user_id, limit=100)
        drill_pool = (
            _get_vocabulary(user_id, status="praticando", limit=50)
            + _get_vocabulary(user_id, status="pronto_para_testar", limit=50)
        )
    except VocabularyUnavailable:
        # Visible, not silent: a DB-connection failure used to render the
        # exact same empty page as "you have no vocabulary yet". The
        # template must be able to tell these apart.
        entries, drill_pool = [], []
        vocabulary_unavailable = True
    return render_template("portuguese_palavras.html", active="palavras",
                           entries=entries, drill_pool=drill_pool,
                           vocabulary_unavailable=vocabulary_unavailable,
                           tip=_load_tip("portuguese.palavras"))


@app.route("/arquivo")
def arquivo():
    user_id = _request_user_id()
    conversas_sessions = _pt_get_conversas_sessions(user_id, limit=10)
    writing_sessions = _pt_get_writing_sessions(user_id, limit=10)
    leitura_notes = _get_leitura_notes(user_id, limit=20)
    return render_template("portuguese_arquivo.html", active="arquivo",
                           conversas_sessions=conversas_sessions,
                           writing_sessions=writing_sessions,
                           leitura_notes=leitura_notes,
                           tip=_load_tip("portuguese.arquivo"))


@app.route("/admin")
def admin():
    user_id = _request_user_id()
    personas = _load_personas()
    progress = _get_persona_progress(user_id)
    rounds = []
    for persona in personas:
        slug = _name_to_slug(persona["name"])
        prog = progress.get(slug, {})
        limit = prog.get("round_limit") or SESSIONS_PER_ROUND
        rounds.append({
            "name": persona["name"],
            "emoji": persona.get("emoji", ""),
            "role": persona.get("role", ""),
            "slug": slug,
            "round": prog.get("round", 1),
            "sessions": prog.get("sessions_in_round", 0),
            "limit": limit,
            "ready": bool(prog.get("ready")),
        })
    sources = []
    sources_unavailable = False
    try:
        import leitura_rss
        sources = leitura_rss.load_sources().get("sources", [])
    except Exception as e:
        print(f"[portuguese] admin sources: {type(e).__name__}", flush=True)
        sources_unavailable = True
    return render_template(
        "portuguese_admin.html",
        active="admin",
        personas=personas,
        rounds=rounds,
        sources=sources,
        sources_unavailable=sources_unavailable,
    )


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
    couldn't answer; that case already has no SHA to be misleading about."""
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
    return jsonify({
        "status": "ok",
        "service": "portuguese",
        "commit": _DEPLOYED_COMMIT_SHA,
        "dirty": _DEPLOYED_COMMIT_DIRTY,
    })


# ── API: Leitura stubs ───────────────────────────────────────────────────────

@app.route("/api/pt/leitura-category")
def api_pt_leitura_category():
    category = request.args.get("category", "").strip()
    try:
        conn = _db_conn()
        with conn, conn.cursor() as cur:
            cur.execute(
                "SELECT id, title, source, url, full_text, excerpt, date_fetched"
                " FROM portuguese.articles"
                " WHERE category = %s AND is_active = TRUE"
                " ORDER BY date_fetched DESC, id DESC LIMIT 50",
                (category,),
            )
            rows = cur.fetchall()
        candidates = [
            {
                "id": r[0], "title": r[1], "source": r[2] or "",
                "url": r[3] or "#",
                "summary": r[4] or r[5] or "",
                "date_fetched": str(r[6]) if r[6] else "",
            }
            for r in rows
        ]
        articles = _apply_source_cap(candidates, _load_leitura_selection_config())
    except Exception as e:
        print(f"[portuguese] leitura-category error: {e}", flush=True)
        articles = []
    return jsonify({"articles": articles, "category": category})


@app.route("/api/pt/article/<int:article_id>")
def api_pt_article(article_id):
    _UA = "Mozilla/5.0 (compatible; RSS Reader Bot)"
    try:
        conn = _db_conn()
        with conn, conn.cursor() as cur:
            cur.execute(
                "SELECT url, full_text, excerpt FROM portuguese.articles WHERE id = %s",
                (article_id,),
            )
            row = cur.fetchone()
        if not row:
            return jsonify({"ok": False, "error": "not found"}), 404
        url, full_text, excerpt = row
        if full_text:
            return jsonify({"ok": True, "text": full_text})
        if excerpt:
            return jsonify({"ok": True, "text": excerpt})
        # Scrape on demand
        try:
            from bs4 import BeautifulSoup
            resp = requests.get(url, timeout=8, headers={"User-Agent": _UA})
            resp.raise_for_status()
            soup = BeautifulSoup(resp.content, "html.parser")
            for tag in soup(["nav", "header", "footer", "script", "style", "aside", "iframe", "figure"]):
                tag.decompose()
            # Try specific article containers first, fall back to all <p>
            article_body = (
                soup.find("article")
                or soup.find(class_=lambda c: c and any(x in c for x in
                    ("article-body", "article-content", "content-text", "materia-content",
                     "news-content", "post-content", "entry-content")))
            )
            target = article_body or soup
            paras = [
                p.get_text(separator=" ", strip=True)
                for p in target.find_all("p")
                if len(p.get_text(strip=True)) > 40
            ]
            text = " ".join(paras)[:3000].strip()
            # Fallback: og:description / meta description (works even on JS-rendered sites)
            if not text:
                for sel in ({"property": "og:description"}, {"name": "description"}):
                    tag = soup.find("meta", attrs=sel)
                    if tag and tag.get("content", "").strip():
                        text = tag["content"].strip()
                        break
        except Exception as scrape_err:
            print(f"[article/{article_id}] scrape failed: {scrape_err}", flush=True)
            text = ""
        if text:
            conn2 = _db_conn()
            with conn2, conn2.cursor() as cur2:
                cur2.execute(
                    "UPDATE portuguese.articles SET full_text = %s WHERE id = %s",
                    (text, article_id),
                )
        return jsonify({"ok": True, "text": text})
    except Exception as e:
        print(f"[article/{article_id}] error: {e}", flush=True)
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/pt/leitura-action", methods=["POST"])
def api_pt_leitura_action():
    return jsonify({"ok": True})


@app.route("/api/pt/leitura-refresh", methods=["POST"])
def api_pt_leitura_refresh():
    try:
        import leitura_rss
        total_new = leitura_rss.run_pipeline()
        return jsonify({"ok": True, "new": total_new})
    except Exception as e:
        print(f"[leitura-refresh] pipeline error: {e}", flush=True)
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/pt/translate", methods=["POST"])
def api_pt_translate():
    import time as _t
    body = request.get_json(force=True)
    phrase = (body.get("phrase") or body.get("text") or "").strip()
    if not phrase:
        return jsonify({"translation": "", "timing": {}})
    t0 = _t.time()
    translation, source = _translate_phrase(phrase)
    ms = int((_t.time() - t0) * 1000)
    print(f"[TIMING] pt_translate_ms={ms} source={source}", flush=True)
    return jsonify({"translation": translation, "timing": {"total_ms": ms, "source": source}})


@app.route("/api/pt/save-phrase", methods=["POST"])
def api_pt_save_phrase():
    """Save for a numeric owner only. Refuse anonymous writes before translation or SQL."""
    body = request.get_json(force=True)
    pt   = (body.get("portuguese") or "").strip()
    en   = (body.get("english") or body.get("translation") or "").strip()
    ctx  = (body.get("context_sentence") or "").strip()
    src  = (body.get("source") or "leitura").strip()
    user_id = _request_user_id()
    if type(user_id) is not int or user_id <= 0:
        return jsonify({"ok": False, "error": "identity required"}), 401
    if not pt:
        return jsonify({"ok": False, "error": "portuguese required"}), 400
    if not en:
        en, _ = _translate_phrase(pt)
    try:
        conn = _db_conn()
        with conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO portuguese.vocabulary"
                " (user_id, portuguese, english, source, source_sentence)"
                " VALUES (%s, %s, %s, %s, %s)"
                " ON CONFLICT (user_id, portuguese) DO UPDATE SET english = EXCLUDED.english",
                (user_id, pt, en or None, src, ctx or None),
            )
        return jsonify({"ok": True})
    except Exception as e:
        # Log only the exception type to stdout, never str(e) -- a
        # psycopg2 connection error can otherwise leak a DSN or partial
        # credential, and returning it to the client is worse still.
        print(f"[portuguese] save-phrase error: {type(e).__name__}", flush=True)
        return jsonify({"ok": False, "error": "save failed"}), 500


@app.route("/api/pt/note-save", methods=["POST"])
def api_pt_note_save():
    body = request.get_json(force=True)
    user_id       = _request_user_id()
    article_id    = body.get("article_id") or None
    article_title = (body.get("article_title") or "").strip()
    original      = (body.get("original") or body.get("rewritten") or "").strip()
    corrected     = (body.get("corrected") or "").strip()
    if not original:
        return jsonify({"ok": False, "error": "original required"}), 400
    try:
        conn = _db_conn()
        with conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO portuguese.leitura_notes"
                " (user_id, article_id, article_title, original, corrected)"
                " VALUES (%s, %s, %s, %s, %s)",
                (user_id, article_id or None, article_title or None, original, corrected or None),
            )
        return jsonify({"ok": True})
    except Exception as e:
        print(f"[portuguese] note-save error: {e}", flush=True)
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/pt/leitura/correct", methods=["POST"])
def api_pt_leitura_correct():
    body = request.get_json(force=True)
    text = (body.get("text") or "").strip()
    if not text:
        return jsonify({"corrected": "", "translation": "", "notes": []})
    result = _run_correction(text)
    return jsonify(result)


@app.route("/api/pt/escrita/correct", methods=["POST"])
def api_pt_escrita_correct():
    body = request.get_json(force=True)
    text = (body.get("text") or "").strip()
    if not text:
        return jsonify({"corrected": "", "notes": []})
    result = _run_correction(text)
    return jsonify({"corrected": result["corrected"], "notes": result["notes"]})


@app.route("/api/pt/escrita/save", methods=["POST"])
def api_pt_escrita_save():
    body  = request.get_json(force=True)
    text  = (body.get("text") or "").strip()
    mode  = (body.get("mode") or "diario").strip()
    if not text:
        return jsonify({"ok": False, "error": "text required"}), 400
    try:
        entry = _pt_save_writing_entry(
            user_id=_request_user_id(),
            mode=mode,
            text_original=text,
            text_corrected=(body.get("corrected_text") or ""),
            notes=body.get("notes") or [],
        )
        return jsonify({"ok": True, "id": entry["id"]})
    except Exception as e:
        print(f"[portuguese] escrita save error: {e}", flush=True)
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/pt/palavras-status", methods=["POST"])
def api_pt_palavras_status():
    body    = request.get_json(force=True)
    word_id = body.get("id")
    status  = (body.get("status") or "").strip()
    user_id = _request_user_id()
    if not word_id or not status:
        return jsonify({"ok": False, "error": "id and status required"}), 400
    valid = {"biblioteca", "praticando", "pronto_para_testar", "aprendido"}
    if status not in valid:
        return jsonify({"ok": False, "error": "invalid status"}), 400
    # Fail closed: no resolved user_id means no proven identity, so no
    # update is allowed — never fall back to an unscoped write.
    if user_id is None:
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    try:
        conn = _db_conn()
        with conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE portuguese.vocabulary SET status = %s WHERE id = %s AND user_id = %s",
                (status, word_id, user_id),
            )
        return jsonify({"ok": True})
    except Exception as e:
        print(f"[portuguese] palavras-status error: {e}", flush=True)
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/pt/phrase-update-translation", methods=["POST"])
def api_pt_phrase_update_translation():
    body = request.get_json(force=True)
    word_id = body.get("id")
    english = (body.get("english") or "").strip()
    user_id = _request_user_id()
    if not word_id or not english:
        return jsonify({"ok": False, "error": "id and english required"}), 400
    if len(english) > 500:
        return jsonify({"ok": False, "error": "english is too long"}), 400
    if user_id is None:
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    try:
        conn = _db_conn()
        with conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE portuguese.vocabulary SET english = %s"
                " WHERE id = %s AND user_id = %s"
                " AND (status IS NULL OR status <> 'oculto')",
                (english, word_id, user_id),
            )
            updated = cur.rowcount
        if not updated:
            return jsonify({"ok": False, "error": "not found"}), 404
        return jsonify({"ok": True, "english": english})
    except Exception as e:
        print(f"[portuguese] phrase-update-translation error: {type(e).__name__}", flush=True)
        return jsonify({"ok": False, "error": "save failed"}), 500


@app.route("/api/pt/phrase-hide", methods=["POST"])
def api_pt_phrase_hide():
    """Soft-hide. The row stays, with status oculto. Migration 010 widens the check."""
    body = request.get_json(force=True)
    word_id = body.get("id")
    user_id = _request_user_id()
    if not word_id:
        return jsonify({"ok": False, "error": "id required"}), 400
    if user_id is None:
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    try:
        conn = _db_conn()
        with conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE portuguese.vocabulary SET status = 'oculto'"
                " WHERE id = %s AND user_id = %s"
                " AND (status IS NULL OR status <> 'oculto')",
                (word_id, user_id),
            )
            updated = cur.rowcount
        if not updated:
            return jsonify({"ok": False, "error": "not found"}), 404
        return jsonify({"ok": True})
    except Exception as e:
        print(f"[portuguese] phrase-hide error: {type(e).__name__}", flush=True)
        return jsonify({"ok": False, "error": "save failed"}), 500


# ── API: Transcribe ───────────────────────────────────────────────────────────

@app.route("/api/pt/transcribe", methods=["POST"])
def api_pt_transcribe():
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
        fname = audio_file.filename or "sessao.webm"
        content_type = audio_file.content_type or "audio/webm"
        response = client.audio.transcriptions.create(
            model="whisper-1",
            file=(fname, audio_file.stream, content_type),
            language="pt",
            response_format="text",
        )
        print(f"[TIMING] pt_transcribe_ms={int((_t.time()-_t0)*1000)}", flush=True)
        return jsonify({"transcript": response})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ── API: Review (transcript analysis) ────────────────────────────────────────

@app.route("/api/pt/review", methods=["POST"])
def api_pt_review():
    body = _json_object_body()
    if body is None:
        return jsonify({"ok": False, "error": "the request body must be a JSON object"}), 400
    transcript   = str(body.get("transcript") or "").strip()
    model        = str(body.get("model") or ("grok" if _grok_text_on() else "claude")).strip()
    persona_name = str(body.get("persona_name") or "").strip()
    scene        = str(body.get("scene") or "").strip()
    source       = str(body.get("source") or "ki_sessao").strip()
    problem = _transcript_problem(transcript)
    if problem:
        return problem
    try:
        from core.language_review import not_reviewed, status, transcript_issue
        from review_router import _parse_transcript_turns, run_review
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
    reviewed = status(result.get("feedback")) == "reviewed"
    result = dict(result, reviewed=reviewed)

    # 29 Dec (issue 1034): a guest's review is shown and not kept, as Mein Deutsch does. It was saved here.
    if _request_user_tier_exact() == "guest":
        return jsonify({"ok": True, "guest": True, "saved": False, **result})

    # The review succeeded. A failure to keep history must not turn it into a
    # provider error the page would retry (and pay for) again (#474); say
    # plainly that history was not saved, as Mein Deutsch does.
    try:
        date_str = _dt.datetime.now().strftime("%Y-%m-%d")
        duration_min = max(1, len(transcript) // 300)
        uid = _request_user_id()
        # The calls the lesson was made of. ``model`` stays the review model.
        segments = clean_segments(body.get("realtime_segments"))

        # JSON-first: save to per-user file (always)
        _pt_save_conversas_session(uid, {
            "id": f"pt_cs_{_dt.datetime.now().strftime('%Y%m%d_%H%M%S')}",
            "user_id": uid,
            "created_at": _dt.datetime.now().isoformat(),
            "date": date_str,
            "persona": persona_name,
            "scenario": scene,
            "source": source,
            "raw_transcript": transcript,
            "reviewer_output": result.get("feedback", {}),
            "review_status": "reviewed" if reviewed else "not_reviewed",
            "model": model,
            "duration_min": duration_min,
            **({"realtime_segments": segments} if segments else {}),
        })

        # Postgres projection: best-effort, non-blocking
        try:
            _save_session(
                user_id=uid,
                date_str=date_str,
                persona=persona_name,
                scenario=scene,
                source=source,
                raw_transcript=transcript,
                reviewer_output=result.get("feedback", {}),
                model=model,
                duration_min=duration_min,
            )
        except Exception as _pg_err:
            print(f"[portuguese] Postgres session projection failed (non-fatal): {_pg_err}", flush=True)

        if uid and persona_name and reviewed:                   # an unreviewed session is not progress with a persona
            _update_persona_progress(uid, _name_to_slug(persona_name))
    except Exception:
        # The log intentionally excludes transcript and feedback text.
        app.logger.exception("Portuguese review history persistence failed")
        return jsonify({
            "ok": True,
            "saved": False,
            "save_error": "history persistence failed",
            **result,
        })

    return jsonify({"ok": True, "saved": True, **result})


# ── API: KI-Sessão chat turn ──────────────────────────────────────────────────

@app.route("/api/pt/chat", methods=["POST"])
def api_pt_chat():
    data      = request.get_json(force=True)
    history   = data.get("history", [])
    persona   = data.get("persona", "").strip()
    scene     = data.get("scene", "").strip()
    model     = data.get("model", "grok" if _grok_text_on() else "claude").strip()
    user_turn = data.get("user_turn", "")
    if not persona:
        return jsonify({"ok": False, "error": "persona required"}), 400
    try:
        import time as _t
        from review_router import run_chat_turn, ProviderError
        personas = _load_personas()
        for p in personas:
            p["slug"] = _name_to_slug(p["name"])
        _t0 = _t.time()
        response = run_chat_turn(
            history,
            persona,
            scene,
            user_turn,
            model,
            personas,
            learner_name=resolve_user_display_name(request),
        )
        print(f"[TIMING] pt_ai_turn_ms={int((_t.time()-_t0)*1000)} model={model}", flush=True)
        return jsonify({"ok": True, "response": response, "model": model})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e), "model": model}), 502


# ── API: TTS speak ────────────────────────────────────────────────────────────

@app.route("/api/pt/speak", methods=["POST"])
def api_pt_speak():
    data  = request.get_json(force=True)
    text  = data.get("text", "").strip()
    voice = data.get("voice", "nova")
    if not text:
        return jsonify({"error": "text required"}), 400
    if voice not in ("alloy", "echo", "fable", "nova", "onyx", "shimmer"):
        voice = "nova"
    try:
        from openai import OpenAI as _OAI
        api_key = get_secret("OPENAI_API_KEY", "openai", "api_key")
        if not api_key:
            return jsonify({"error": "OpenAI API key not configured"}), 500
        client = _OAI(api_key=api_key, timeout=12.0)
        import time as _t
        _t0 = _t.time()
        _first = [True]

        def _stream():
            with client.audio.speech.with_streaming_response.create(
                model="tts-1",
                voice=voice,
                input=text,
            ) as r:
                for chunk in r.iter_bytes(chunk_size=4096):
                    if _first[0]:
                        print(f"[TIMING] pt_tts_ttfb_ms={int((_t.time()-_t0)*1000)}", flush=True)
                        _first[0] = False
                    yield chunk

        return FlaskResponse(_stream(), mimetype="audio/mpeg", direct_passthrough=True)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ── API: Persona prompt ───────────────────────────────────────────────────────

@app.route("/api/pt/persona-prompt")
def api_pt_persona_prompt():
    persona_slug = request.args.get("persona", "")
    scene        = request.args.get("scene", "")

    personas = _load_personas()
    persona = next((p for p in personas if _name_to_slug(p["name"]) == persona_slug), None)
    if not persona:
        return jsonify({"error": "persona not found"}), 404

    persona_name = persona.get("name", "")
    personas_dir = BASE_DIR / "personas"
    matches = list(personas_dir.glob(f"{persona_slug}*.txt"))
    if matches:
        persona_txt = matches[0].read_text(encoding="utf-8").strip()
    else:
        persona_txt = persona.get("description", f"Você é {persona_name}.")

    scene_text = persona.get("speaking_prompts", {}).get(scene, "")

    role_anchor = (
        f"ROLES: You are {persona_name}. "
        f"The learner you are speaking with is {resolve_user_display_name(request)}. "
        f"Stay in character as {persona_name} for the entire session."
    )

    parts = [_PT_UNIVERSAL_HEADER, role_anchor, persona_txt]
    if scene_text:
        parts.append(f"=== SCENARIO FOR THIS SESSION ===\n\n{scene_text}")
    parts.append(_PT_UNIVERSAL_FOOTER)
    full_prompt = "\n\n".join(parts)

    return jsonify({"prompt": full_prompt, "session_brief": scene_text})


# ── API: Admin — article management ──────────────────────────────────────────

@app.route("/api/pt/admin/article", methods=["POST"])
def api_pt_admin_article():
    body      = request.get_json(force=True)
    url       = (body.get("url") or "").strip()
    title     = (body.get("title") or "").strip()
    full_text = (body.get("full_text") or body.get("text") or "").strip()
    excerpt   = (body.get("excerpt") or full_text[:300] if full_text else "").strip()
    source    = (body.get("source") or "").strip()
    category  = (body.get("category") or "").strip()
    user_id   = _request_user_id()
    if not url or not title or not category:
        return jsonify({"ok": False, "error": "url, title, category required"}), 400
    valid_cats = {"cotidiano", "cultura", "noticias", "rio"}
    if category not in valid_cats:
        return jsonify({"ok": False, "error": f"category must be one of {valid_cats}"}), 400
    try:
        conn = _db_conn()
        with conn, conn.cursor() as cur:
            # Match date_fetched to the most recent article in this category so
            # manually added articles group with the existing feed in HOJE filter.
            cur.execute(
                "SELECT date_fetched FROM portuguese.articles"
                " WHERE category = %s AND is_active = TRUE AND date_fetched IS NOT NULL"
                " ORDER BY date_fetched DESC LIMIT 1",
                (category,),
            )
            row = cur.fetchone()
            date_fetched = row[0] if row else None
            cur.execute(
                "INSERT INTO portuguese.articles"
                " (url, title, excerpt, full_text, source, category, added_by, date_fetched)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"
                " ON CONFLICT (url) DO UPDATE SET"
                "   title = EXCLUDED.title,"
                "   full_text = EXCLUDED.full_text,"
                "   excerpt = EXCLUDED.excerpt,"
                "   is_active = TRUE"
                " RETURNING id",
                (url, title, excerpt or None, full_text or None, source or None, category, user_id, date_fetched),
            )
            article_id = cur.fetchone()[0]
        return jsonify({"ok": True, "id": article_id})
    except Exception as e:
        print(f"[portuguese] admin/article error: {e}", flush=True)
        return jsonify({"ok": False, "error": str(e)}), 500


# ── API: Sessions list ────────────────────────────────────────────────────────

@app.route("/api/pt/sessions")
def api_pt_sessions():
    limit = min(request.args.get("limit", 5, type=int), 20)
    sessions = _pt_get_conversas_sessions(_request_user_id(), limit=limit)
    return jsonify(sessions)


# ── API: Send session feedback to Telegram ────────────────────────────────────

_ROBERT_CHAT_ID = 8379221702

@app.route("/api/pt/send-telegram", methods=["POST"])
def api_pt_send_telegram():
    import requests as _req
    refused = _owner_required_response()
    if refused:
        return refused
    data = request.get_json(force=True)
    feedback = data.get("feedback", {})
    persona  = data.get("persona", "")
    scene    = data.get("scene", "")

    summary   = feedback.get("overall_summary", "")
    errors    = feedback.get("errors", [])
    strengths = feedback.get("strengths", [])
    next_focus = feedback.get("next_focus", "")

    lines = [f"🇧🇷 Português — {persona}", f"_{scene}_", ""]
    lines.append(f"*Resumo:* {summary}")
    if errors:
        lines.append("\n*Erros:*")
        for e in errors[:4]:
            lines.append(f"• {e.get('original','')} → {e.get('correction','')} ({e.get('explanation','')})")
    if strengths:
        lines.append("\n*Pontos fortes:*")
        for s in strengths[:3]:
            lines.append(f"✓ {s}")
    if next_focus:
        lines.append(f"\n*Próxima sessão:* {next_focus}")

    message = "\n".join(lines)
    if len(message) > 4096:
        message = message[:4090] + "\n…"

    try:
        bot_token = get_secret("TELEGRAM_BOT_TOKEN", "telegram", "bot_token")
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500

    resp = _req.post(
        f"https://api.telegram.org/bot{bot_token}/sendMessage",
        json={"chat_id": _ROBERT_CHAT_ID, "text": message, "parse_mode": "Markdown"},
        timeout=10,
    )
    if resp.ok:
        return jsonify({"ok": True})
    return jsonify({"ok": False, "error": resp.text}), 502


# ── API: Anki export ─────────────────────────────────────────────────────────

@app.route("/api/pt/anki-export")
def api_pt_anki_export():
    user_id = _request_user_id()
    status = request.args.get("status") or None
    entries = _get_vocabulary(user_id, status=status, limit=10000)
    lines = ["Português\tInglês\tContexto"]
    for e in entries:
        pt  = e.get("portuguese", "").replace("\t", " ")
        en  = e.get("english", "").replace("\t", " ")
        ctx = (e.get("source_sentence") or "").replace("\t", " ")[:200]
        lines.append(f"{pt}\t{en}\t{ctx}")
    from flask import Response as _Resp
    return _Resp(
        "\n".join(lines),
        mimetype="text/tab-separated-values",
        headers={"Content-Disposition": "attachment; filename=meu-portugues-anki.tsv"},
    )


# ── API: Drill result ─────────────────────────────────────────────────────────

@app.route("/api/pt/drill-result", methods=["POST"])
def api_pt_drill_result():
    body = request.get_json(force=True)
    phrase_id = body.get("phrase_id", "")
    result = body.get("result", "")
    if not phrase_id or result not in ("correct", "wrong", "skip"):
        return jsonify({"ok": False, "error": "invalid params"}), 400
    return jsonify({"ok": True})


# ── API: Send persona prompt to Telegram ──────────────────────────────────────

@app.route("/api/pt/send-prompt-telegram", methods=["POST"])
def api_pt_send_prompt_telegram():
    import requests as _req
    refused = _owner_required_response()
    if refused:
        return refused
    body = request.get_json(force=True)
    prompt = (body.get("prompt") or "").strip()
    if not prompt:
        return jsonify({"ok": False, "error": "prompt required"}), 400
    try:
        bot_token = get_secret("TELEGRAM_BOT_TOKEN", "telegram", "bot_token")
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500
    msg = f"📝 *Prompt PT*\n\n{prompt[:3500]}"
    resp = _req.post(
        f"https://api.telegram.org/bot{bot_token}/sendMessage",
        json={"chat_id": _ROBERT_CHAT_ID, "text": msg, "parse_mode": "Markdown"},
        timeout=10,
    )
    return jsonify({"ok": resp.ok})


def _admin_writer():
    """A guest changes nothing. A request with no identity is refused."""
    if _request_user_tier() == "guest":
        return None, jsonify({"ok": True, "guest": True})
    user_id = _request_user_id()
    if user_id is None:
        return None, (jsonify({"ok": False, "error": "unauthorized"}), 401)
    return user_id, None


@app.route("/api/pt/admin/round", methods=["POST"])
def api_pt_admin_round():
    body = request.get_json(force=True)
    persona_slug = (body.get("persona_slug") or "").strip()
    action = (body.get("action") or "").strip()
    if not persona_slug or action not in ("close", "extend"):
        return jsonify({"ok": False, "error": "invalid params"}), 400
    user_id, refusal = _admin_writer()
    if refusal:
        return refusal
    known = {_name_to_slug(p["name"]) for p in _load_personas()}
    if persona_slug not in known:
        return jsonify({"ok": False, "error": "not found"}), 404
    try:
        conn = _db_conn()
        with conn, conn.cursor() as cur:
            if action == "close":
                cur.execute(
                    """UPDATE portuguese.persona_progress
                       SET current_round = current_round + 1,
                           sessions_in_round = 0,
                           round_limit = %s
                       WHERE user_id = %s AND persona_slug = %s
                         AND sessions_in_round >= COALESCE(round_limit, %s)""",
                    (SESSIONS_PER_ROUND, user_id, persona_slug, SESSIONS_PER_ROUND),
                )
            else:
                cur.execute(
                    """UPDATE portuguese.persona_progress
                       SET round_limit = COALESCE(round_limit, %s) + 3
                       WHERE user_id = %s AND persona_slug = %s
                         AND sessions_in_round >= COALESCE(round_limit, %s)""",
                    (SESSIONS_PER_ROUND, user_id, persona_slug, SESSIONS_PER_ROUND),
                )
            updated = cur.rowcount
        if not updated:
            return jsonify({"ok": False, "error": "not ready"}), 409
        return jsonify({"ok": True})
    except Exception as e:
        print(f"[portuguese] admin round error: {type(e).__name__}", flush=True)
        return jsonify({"ok": False, "error": "save failed"}), 500


@app.route("/api/pt/admin/source", methods=["POST"])
def api_pt_admin_source():
    body = request.get_json(force=True)
    action = (body.get("action") or "").strip()
    name = (body.get("name") or "").strip()
    if action not in ("add", "pause", "resume", "remove") or not name:
        return jsonify({"ok": False, "error": "invalid params"}), 400
    _user_id, refusal = _admin_writer()
    if refusal:
        return refusal
    try:
        import leitura_rss
        if action == "add":
            leitura_rss.add_source(
                name,
                body.get("url") or "",
                body.get("category") or "",
                body.get("level") or "iniciante",
            )
        elif action == "pause":
            if not leitura_rss.set_source_active(name, False):
                return jsonify({"ok": False, "error": "not found"}), 404
        elif action == "resume":
            if not leitura_rss.set_source_active(name, True):
                return jsonify({"ok": False, "error": "not found"}), 404
        else:
            if not leitura_rss.remove_source(name):
                return jsonify({"ok": False, "error": "not found"}), 404
        return jsonify({"ok": True})
    except ValueError as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    except Exception as e:
        print(f"[portuguese] admin source error: {type(e).__name__}", flush=True)
        return jsonify({"ok": False, "error": "save failed"}), 500


# ── API: Persona round management ────────────────────────────────────────────

@app.route("/api/pt/persona-progress")
def api_pt_persona_progress():
    user_id = _request_user_id()
    progress = _get_persona_progress(user_id)
    return jsonify(progress)


@app.route("/api/pt/persona-advance", methods=["POST"])
def api_pt_persona_advance():
    data = request.get_json(force=True)
    user_id = _request_user_id()
    persona_slug = (data.get("persona_slug") or "").strip()
    if not persona_slug:
        return jsonify({"ok": False, "error": "persona_slug required"}), 400
    try:
        conn = _db_conn()
        with conn, conn.cursor() as cur:
            cur.execute(
                """UPDATE portuguese.persona_progress
                   SET current_round = current_round + 1,
                       sessions_in_round = 0,
                       round_limit = %s
                   WHERE user_id = %s AND persona_slug = %s""",
                (SESSIONS_PER_ROUND, user_id, persona_slug),
            )
        return jsonify({"ok": True})
    except Exception as e:
        print(f"[portuguese] persona-advance error: {e}", flush=True)
        return jsonify({"ok": False, "error": str(e)}), 500


# ── Main ──────────────────────────────────────────────────────────────────────

def install_partner_tutor(settings=None):
    """INIT-2026-0036. Use injected or private trial settings. A missing or invalid setup leaves pages alone."""
    try:
        if settings is None:
            folder = os.environ.get("MINIMOI_TUTOR_DIR")
            if not folder:
                return False
            from core.domain_operations.tutor_settings import load_trial
            settings = load_trial("portuguese", folder)
        from core.domain_operations.tutor_startup import install_tutor
        from core.domain_operations.tutor_words import portuguese_rows, portuguese_word_list
        installed = install_tutor(app, language="portuguese", root=_PT_DATA_DIR,
                                  vocabulary_rows=lambda owner: portuguese_rows(_db_conn, owner),
                                  word_list=portuguese_word_list(_db_conn),
                                  read_word=visible_word, settings=settings)
        if installed:
            app.config["PARTNER_TUTOR"] = settings
        return installed
    except Exception:
        app.logger.warning("Partner tutor unavailable. Specialist pages remain available.")
        return False


def main():
    install_partner_tutor(app.config.get("PARTNER_TUTOR"))
    port = int(os.environ.get("PORT", 8770))
    app.run(host="0.0.0.0", port=port, debug=False)


if __name__ == "__main__":
    main()
