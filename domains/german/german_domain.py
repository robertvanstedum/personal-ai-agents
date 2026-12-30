"""
German language domain. Session writes share the INIT-2026-0036 Language lock.

Both telegram_bot.py and html_server.py import from here.
Both @minimoi_cmd_bot and @minimoi_agent_bot route to the same Python entrypoint.

Group A: constants, data structures, pure functions (no I/O, no async, no Telegram).
Group B: file I/O, subprocess, LLM callers (no async, no Telegram).
Group C: resolver functions — sync, with optional progress_cb for mid-execution messages.
Keep-all writing files: specs/keep-all-tutor-sessions.md (INIT-2026-0037).
"""

import fcntl
import html
import os
import re
import tempfile
import random
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from zoneinfo import ZoneInfo


# ─── Paths ────────────────────────────────────────────────────────────────────

_BASE_DIR   = Path(__file__).parent          # domains/german/
_REPO_ROOT  = _BASE_DIR.parent.parent        # repo root

import sys as _sys
_sys.path.insert(0, str(_REPO_ROOT))
from core.durable_files import write_bytes
from core.get_secret import get_secret as _get_secret
from domains.german.transcript_text import parse_review_turns as _parse_transcript_turns
from domains.german.session_files import append_session, next_session_id as _next_session_id, session_sort_key
from domains.german.reading_rules import (
    normalize_url as _normalize_lesen_url,
    article_id as _lesen_article_id,
    apply_source_cap as _apply_source_cap,
)
GERMAN_BASE = _BASE_DIR                      # domains/german/ (scripts run here)
GERMAN_DIR  = _BASE_DIR / "data"             # domains/german/data/ (bundled app config: prompts, personas, source lists -- ships with the reviewed code)

# GERMAN_STATE_DIR — personal/runtime state: sessions, vocabulary
# (phrasebook), persona memory, progress, Lesen articles/archive/feedback,
# writing sessions, Lesen notes, and drills. Unset (the default, matching
# every environment before this variable existed, including production)
# falls back to GERMAN_DIR so nothing changes unless explicitly opted in.
# The point of separating this from GERMAN_DIR: a dev checkout can move to
# a fresh worktree, or track a different commit, without ever splitting or
# losing history — state lives outside the code entirely, referenced by
# one path, not scattered across whatever `data/` happens to exist wherever
# the code was checked out.
GERMAN_STATE_DIR = Path(os.environ.get("GERMAN_STATE_DIR", str(GERMAN_DIR)))
# Subprocess interpreter. On the Mac the repo ships a venv/; in the AWS
# containers there is no venv/, so fall back to the running interpreter
# (the fat system-bot image installs every dependency the scripts need).
_VENV_PYTHON = _REPO_ROOT / "venv" / "bin" / "python3"
VENV_PYTHON = _VENV_PYTHON if _VENV_PYTHON.exists() else Path(_sys.executable)
ROBERT_CHAT_ID = 8379221702
DEFAULT_USER = os.environ.get("GERMAN_USER", "robert")

# ─── Session / intent patterns ────────────────────────────────────────────────

_WRITING_RE = re.compile(
    r"(writing session|written session|"
    r"session.{0,20}writing|writing.{0,20}session|"
    r"next.{0,20}german.{0,20}writing|german.{0,20}writing)",
    re.I,
)
_SESSION_RE = re.compile(
    r"(pull today.?s german session|what.?s my german session|"
    r"give me today.?s german prompt|german session please|"
    r"german session today|today.?s german session|"
    r"german session|session german|next session|next lesson|"
    r"start.{0,30}german|start.{0,30}session.{0,30}german|"
    r"let.{0,10}s.{0,10}german|"
    r"let.?s\s+practice|\bready\b|\bbereit\b)",
    re.I,
)
_CONJUGATE_RE = re.compile(r'\bconjugate\s+(\w+)\b', re.I)
_DRILL_RE = re.compile(
    r'(german\s+drill|drill\s+german|drill\s+mode|start\s+drill|drill\s+(?:level\s*2|l2|translate|verb|noun|word|vocab|my\s+mistakes|errors?|\d+\s+[a-zäöüß]{3,}|[a-zäöüß]{3,}))',
    re.I,
)
_DRILL_L2_RE = re.compile(r'\b(?:level\s*2|l2|translate|phrases?|2)\b', re.I)
_DRILL_CTL_RE = re.compile(r'\b(?:end(?:\s+drill)?|done|stop|quit|enough)\b', re.I)
_DRILL_AGAIN_RE = re.compile(r'\b(?:again|repeat|once more|one more)\b', re.I)
_DRILL_LIST_RE = re.compile(r'\b(?:drill\s+(?:\w+\s+)?list|list\s+(?:drills?|verbs?)|verbs?\s+list|show\s+verbs?|what\s+verbs?)\b', re.I)
_DRILL_MORE_RE = re.compile(r'\b(?:more|next)\b', re.I)
_SKIP_LESSON_RE = re.compile(
    r'\b(?:skip\s+(?:lesson|session|this\s+one)|next\s+one|different\s+scene)\b',
    re.I,
)
_AGAIN_RE = re.compile(
    r"\b(again|one more|once more|repeat|same (session|persona|scenario|one)|do it again)\b",
    re.I,
)

# ─── Phrase patterns ──────────────────────────────────────────────────────────

_PHRASE_CAPTURE_RE = re.compile(
    r'\b(?:save\s+(?:a\s+)?phrase|capture\s+(?:this|a\s+phrase|phrase)|'
    r'add?\s+(?:a\s+)?phrase|phrase\s+(?:add|capture|merken|speichern)|'
    r'new\s+phrase|start\s+phrase\s+capture|neue\s+phrase|das\s+merken)\b',
    re.I
)
_PHRASE_PRACTICE_VOICE_RE = re.compile(
    r'\b(?:phra?se\s+practice|phase\s+practice|practice\s+(?:a\s+)?phra?se|practice\s+phase|phrase\s+üben)\b', re.I
)
_PHRASE_LIST_VOICE_RE = re.compile(
    r'\b(?:phrase\s+list|list\s+(?:my\s+)?phrases?|show\s+(?:my\s+)?phrases?|my\s+phrases?)\b', re.I
)
_PHRASE_LIST_MORE_VOICE_RE = re.compile(
    r'\b(?:phrase\s+more|more\s+phrases?|next\s+phrases?)\b', re.I
)

_SPOKEN_NUMBERS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}

# ─── LLM provider list ────────────────────────────────────────────────────────

_LLM_PROVIDERS = [
    # Translation, writing correction and phrase handling (#466): Grok 4.3 goes first
    # unless GERMAN_GROK_TEXT=off (_llm_providers); then this list runs from Claude Haiku.
    {"name": "claude-haiku", "type": "anthropic",  "model": "claude-haiku-4-5-20251001"},
    {"name": "ollama-gemma", "type": "ollama",     "model": "gemma3:1b"},
]

# Answer text and drill rules have independent, import-safe module homes.
from domains.german.answer_text import (
    DE_CONTRACTIONS as _DE_CONTRACTIONS,
    DE_CONTRACTION_RE as _DE_CONTRACTION_RE,
    expand_contractions as _expand_contractions,
    normalize_answer as _normalize_answer,
    spell_feedback as _spell_feedback,
)

# ─── Drill constants ──────────────────────────────────────────────────────────

from domains.german.drills import (
    DRILL_PERSONS as _DRILL_PERSONS,
    PERSONS_DISPLAY as _PERSONS_DISPLAY,
    PERSONS_POOL as _PERSONS_POOL,
    item_tag as _item_tag,
    drill_prompt as _drill_prompt,
    l2_prompt as _l2_prompt,
    start_drill_state as _start_drill_state,
    record_l2_item as _record_l2_item,
    record_l1_person as _record_l1_person,
    finalize_l1_items as _finalize_l1_items,
)

# ─── Pure functions ───────────────────────────────────────────────────────────

def _resolve_keyword_intent(text: str, keyword_map: dict) -> tuple[str, str] | None:
    """
    Match trigger words from keyword_map against text.
    Returns (persona_name, scenario) or None.

    Safety rule: a lone trigger word with no surrounding context does not fire.
    The message must have >=2 words OR contain 'german'/'session' alongside the keyword.
    """
    if not keyword_map:
        return None
    words = text.lower().split()
    if len(words) < 2:
        return None
    for persona_name, data in keyword_map.items():
        for trigger in data.get("trigger_words", []):
            if trigger.lower() in text.lower():
                return (persona_name, data.get("default_scenario", ""))
    return None


def _parse_spoken_id(text: str) -> str:
    """Convert spoken phrase id to zero-padded string: 'one' → '001', '3' → '003'."""
    t = re.sub(r'^number\s+', '', text.strip().strip(".,!? "), flags=re.I).strip()
    m = re.search(r'\d+', t)
    if m:
        return f"{int(m.group()):03d}"
    word = t.lower().strip(".,")
    return f"{_SPOKEN_NUMBERS[word]:03d}" if word in _SPOKEN_NUMBERS else t


def _all_verb_entries(pool: dict) -> list:
    """Return all verb entries from core + on_demand, core takes precedence."""
    core = [v for v in pool.get("core", {}).get("verbs", []) if isinstance(v, dict) and "verb" in v]
    on_demand = [v for v in pool.get("on_demand", {}).get("verbs", []) if isinstance(v, dict) and "verb" in v]
    core_names = {v["verb"].lower() for v in core}
    return core + [v for v in on_demand if v["verb"].lower() not in core_names]


def _lookup_verb(pool: dict, verb_lower: str) -> dict | None:
    return next((v for v in _all_verb_entries(pool) if v["verb"].lower() == verb_lower), None)






# ─── Domain I/O — file loaders and savers ────────────────────────────────────

import json
import subprocess


def safe_read_json(path: Path) -> dict:
    """Read JSON with shared lock. Returns {} if file absent, corrupt, or unreadable."""
    if not path.exists():
        return {}
    try:
        with open(path, 'r', encoding='utf-8') as f:
            fcntl.flock(f, fcntl.LOCK_SH)
            try:
                return json.load(f)
            except json.JSONDecodeError:
                return {}
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)
    except (OSError, PermissionError) as e:
        print(f"⚠️  safe_read_json failed for {path}: {e}")
        return {}


def safe_write_json(path: Path, data) -> None:
    """Write JSON atomically via temp file + rename. Exclusive lock. Creates parent dirs."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        tmp_fd, tmp_path = tempfile.mkstemp(
            dir=path.parent, prefix='.tmp_', suffix='.json'
        )
        try:
            with os.fdopen(tmp_fd, 'w', encoding='utf-8') as f:
                fcntl.flock(f, fcntl.LOCK_EX)
                try:
                    json.dump(data, f, indent=2, ensure_ascii=False)
                finally:
                    fcntl.flock(f, fcntl.LOCK_UN)
            os.replace(tmp_path, path)
        except Exception:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise
    except (OSError, PermissionError) as e:
        print(f"⚠️  safe_write_json failed for {path}: {e}")
        raise


_PHRASEBOOK_FILE       = GERMAN_STATE_DIR / "config" / "phrasebook.json"
# _DRILL_STATE_FILE / _DRILL_LIST_STATE_FILE deliberately stay on _BASE_DIR,
# not GERMAN_STATE_DIR: ephemeral in-progress-drill UI scratch state, not
# the durable personal history (sessions/vocabulary/persona
# memory/progress/articles/writing/drills) this variable exists to
# protect. Redirecting them would also silently relocate their default
# (unset GERMAN_STATE_DIR) path, a behavior change production never asked
# for.
_DRILL_STATE_FILE      = _BASE_DIR / "_active_drill_state.json"
_DRILL_LIST_STATE_FILE = _BASE_DIR / "_drill_list_state.json"
_PERSONA_MEMORY_FILE   = GERMAN_STATE_DIR / "config" / "persona_memory.json"
_PROGRESS_FILE         = GERMAN_STATE_DIR / "progress.json"
_KEYWORD_MAP_FILE      = GERMAN_DIR / "config" / "keyword_map.json"
_PROMPTS_DIR           = GERMAN_DIR / "config" / "prompts"


def _require_numeric_user_id(user_id) -> int:
    """Return a positive numeric auth ID or refuse personal persistence."""
    if not isinstance(user_id, int) or isinstance(user_id, bool) or user_id <= 0:
        raise ValueError("numeric user identity required")
    return user_id


def _load_keyword_map_bot() -> dict:
    """Load keyword_map.json for bot routing — returns {} if missing."""
    path = GERMAN_DIR / "config" / "keyword_map.json"
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except Exception:
        return {}


def _last_session_persona() -> str | None:
    """Return persona name from the most recent session JSON, or None."""
    sessions_dir = GERMAN_STATE_DIR / "sessions"
    if not sessions_dir.exists():
        return None
    sessions = sorted(sessions_dir.glob("*.json"), key=session_sort_key)
    if not sessions:
        return None
    try:
        data = json.loads(sessions[-1].read_text(encoding="utf-8"))
        return data.get("persona")
    except Exception:
        return None


def _run(cmd, timeout=120, **kwargs):
    """Run a subprocess, return (stdout, stderr, returncode)."""
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, **kwargs)
        return result.stdout, result.stderr, result.returncode
    except subprocess.TimeoutExpired:
        return "", f"⏱ Timed out after {timeout}s", 1


def _german_agent_mode() -> str:
    cfg_path = GERMAN_DIR / "config" / "sync_config.json"
    if cfg_path.exists():
        try:
            return json.loads(cfg_path.read_text()).get("agent_mode", "direct")
        except Exception:
            pass
    return "direct"


def _phrase_next_id(phrases: list, today: str) -> str:
    """Global sequence — never resets per day, so short IDs (#001, #002...) stay unique."""
    prefix = f"ph_{today.replace('-', '')}_"
    all_ids = [p["id"] for p in phrases if isinstance(p, dict) and p.get("id")]
    if not all_ids:
        return f"{prefix}001"
    maxn = max(int(pid.rsplit("_", 1)[-1]) for pid in all_ids)
    return f"{prefix}{maxn + 1:03d}"


def _load_drill_pool() -> dict:
    pool_path = GERMAN_STATE_DIR / "config" / "drill_pool.json"
    if pool_path.exists():
        try:
            return json.loads(pool_path.read_text())
        except Exception:
            pass
    return {}


def _save_drill_pool(pool: dict) -> None:
    pool_path = GERMAN_STATE_DIR / "config" / "drill_pool.json"
    pool_path.write_text(json.dumps(pool, indent=2, ensure_ascii=False))


def _publish_activity() -> None:
    """German's activity record for CoS (CoS 1.2 spec section 4.3), after each save. Off unless configured; never
    fails the save it follows (domains/german/activity.py)."""
    from domains.german import activity
    activity.after_save()


def _load_phrasebook() -> dict:
    data = safe_read_json(_PHRASEBOOK_FILE)
    return data if data else {"phrases": []}


def _save_phrasebook(data: dict) -> None:
    safe_write_json(_PHRASEBOOK_FILE, data)


@contextmanager
def _phrasebook_change():
    """One read, change and write at a time, across threads and processes. Never nest it."""
    path = _PHRASEBOOK_FILE.with_name(".phrasebook.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        yield


def add_partner_word(owner, word, meaning, example, partner, operation) -> str:
    """A word the owner asked a partner to keep (INIT-2026-0036). An entry that is already there is left as it is.

    The operation marks the entry, so a repeated request finds its own and an undo removes no other.
    """
    from core.domain_operations.tutor_words import PARTNERS, WordListUnavailable
    owner = str(_require_numeric_user_id(owner))
    try:
        with _phrasebook_change():
            # Read strictly. The page's forgiving loader turns a damaged list into an empty one.
            try:
                data = json.loads(_PHRASEBOOK_FILE.read_text(encoding="utf-8"))
            except FileNotFoundError:
                data = {"phrases": []}
            rows = data["phrases"]
            if not all(isinstance(row, dict) for row in rows):
                raise ValueError("invalid phrasebook")
            for row in rows:
                if (row.get("user") == owner and not row.get("hidden")
                        and str(row.get("german", "")).strip().casefold() == word.casefold()):
                    return "added" if row.get("partner_operation") == operation else "already_there"
            today = datetime.date.today().isoformat()
            rows.append({
                "id": _phrase_next_id(rows, today), "user": owner, "german": word, "english": meaning,
                "scene": PARTNERS[partner], "added": today, "status": "library", "verb_hint": "",
                "practice_count": 0, "last_practiced": None, "source_sentence": example or "",
                "source_article": "", "partner_operation": operation,
            })
            _save_phrasebook(data)          # one atomic replace: an error here changed nothing
            return "added"
    except (OSError, ValueError, KeyError, TypeError):
        raise WordListUnavailable() from None


def remove_partner_word(owner, operation) -> None:
    """Hide the entry this operation added, as the page's own remove does. Safe to repeat."""
    owner = str(_require_numeric_user_id(owner))
    with _phrasebook_change():
        data = json.loads(_PHRASEBOOK_FILE.read_text(encoding="utf-8"))
        found = [row for row in data["phrases"] if row.get("user") == owner
                 and row.get("partner_operation") == operation and not row.get("hidden")]
        if found:
            for row in found:
                row["hidden"] = True
            _save_phrasebook(data)


def _write_drill_anki(state: dict) -> int:
    """Append friction items from completed drill to vienna_deck.csv. Returns card count written."""
    import csv as _csv
    vienna_csv = GERMAN_STATE_DIR / "anki" / "vienna_deck.csv"
    items = state.get("items", [])
    friction = [it for it in items if it["result"] != "drill-clean"]
    if not friction:
        return 0

    existing_fronts: set[str] = set()
    if vienna_csv.exists():
        try:
            with open(vienna_csv, newline="", encoding="utf-8") as f:
                for row in _csv.DictReader(f):
                    existing_fronts.add(row.get("Front", "").strip())
        except Exception:
            pass

    write_header = not vienna_csv.exists()
    written = 0
    try:
        with open(vienna_csv, "a", newline="", encoding="utf-8") as f:
            writer = _csv.writer(f, quoting=_csv.QUOTE_ALL)
            if write_header:
                writer.writerow(["Front", "Back", "Tags"])
            for it in friction:
                if it["front"].strip() in existing_fronts:
                    continue
                writer.writerow([it["front"], it["back"], it["tags"]])
                existing_fronts.add(it["front"].strip())
                written += 1
    except Exception as e:
        print(f"⚠️  Could not write drill Anki cards: {e}")
    return written


def _drill_completion_message(state: dict, reveal_line: str) -> str:
    """Build completion message with Anki summary. Writes cards as side effect."""
    score, total = state["score"], state["total"]
    written = _write_drill_anki(state)
    counts = {"drill-clean": 0, "drill-reinforced": 0, "needs-practice": 0}
    for it in state.get("items", []):
        counts[it["result"]] = counts.get(it["result"], 0) + 1
    lines = [f"{reveal_line}\n\nDrill complete! {score}/{total} correct."]
    if counts["drill-clean"] or counts["drill-reinforced"] or counts["needs-practice"]:
        lines.append(
            f"  ✅ Clean: {counts['drill-clean']}  "
            f"📝 Reinforced: {counts['drill-reinforced']}  "
            f"⚠️ Needs practice: {counts['needs-practice']}"
        )
    if written:
        lines.append(f"  {written} card(s) added to vienna_deck.csv — reimport Anki to sync to phone.")
    lines.append("(say 'again' to repeat)")
    return "\n".join(lines)


# ─── LLM switch ───────────────────────────────────────────────────────────────

def grok_text_on() -> bool:
    """Grok for German text, on unless the host sets GERMAN_GROK_TEXT=off (#466). Voice has its own choice."""
    return os.environ.get("GERMAN_GROK_TEXT", "").strip().lower() != "off"


def _llm_providers() -> list:
    if grok_text_on():
        return [{"name": "grok-fast", "type": "xai", "model": "grok-4.3"}, *_LLM_PROVIDERS]
    return _LLM_PROVIDERS


# ─── LLM calls ────────────────────────────────────────────────────────────────

def _call_llm(prompt: str, max_tokens: int = 300) -> str | None:
    """Call LLM providers in order, return text response or None if all fail."""
    for provider in _llm_providers():
        try:
            if provider["type"] == "xai":
                api_key = _get_secret("XAI_API_KEY", "xai", "api_key")
                if not api_key:
                    continue
                from openai import OpenAI as _OpenAI
                client = _OpenAI(api_key=api_key, base_url="https://api.x.ai/v1")
                resp = client.chat.completions.create(
                    model=provider["model"],
                    max_tokens=max_tokens,
                    messages=[{"role": "user", "content": prompt}],
                )
                return resp.choices[0].message.content.strip()
            elif provider["type"] == "anthropic":
                api_key = _get_secret("ANTHROPIC_API_KEY", "anthropic", "api_key")
                if not api_key:
                    continue
                import anthropic as _anthropic
                client = _anthropic.Anthropic(api_key=api_key)
                msg = client.messages.create(
                    model=provider["model"],
                    max_tokens=max_tokens,
                    messages=[{"role": "user", "content": prompt}],
                )
                return msg.content[0].text.strip()
            elif provider["type"] == "ollama":
                from openai import OpenAI as _OpenAI
                client = _OpenAI(api_key="ollama", base_url="http://localhost:11434/v1")
                resp = client.chat.completions.create(
                    model=provider["model"],
                    max_tokens=max_tokens,
                    messages=[{"role": "user", "content": prompt}],
                )
                return resp.choices[0].message.content.strip()
        except Exception as e:
            print(f"⚠️  LLM provider '{provider['name']}' failed: {e}")
            continue
    return None


def _fetch_conjugations(verb: str) -> dict | None:
    """Fetch present-tense conjugations for any German verb via LLM, with fallback."""
    prompt = (
        f'Give me the present-tense conjugations of the German verb "{verb}" '
        f'for these persons: ich, du, er, wir, ihr, sie. '
        f'Also give a short English translation (infinitive). '
        f'Reply ONLY with a JSON object in this exact format, no extra text:\n'
        f'{{"verb":"{verb}","english":"...","conjugations":{{"ich":"...","du":"...","er":"...","wir":"...","ihr":"...","sie":"..."}}}}'
    )
    raw = _call_llm(prompt, max_tokens=200)
    if not raw:
        return None
    try:
        if raw.startswith("```"):
            raw = raw.split("```")[1]
            if raw.startswith("json"):
                raw = raw[4:]
        return json.loads(raw.strip())
    except Exception as e:
        print(f"⚠️  Failed to parse conjugation JSON for '{verb}': {e}\nRaw: {raw[:100]}")
        return None


def _german_contains_verb(german: str, verb: str, conjugations: dict) -> bool:
    """Return True if german sentence contains any conjugated form of the verb."""
    german_lower = german.lower()
    # Check all conjugation forms if available
    all_forms: set[str] = set()
    for person_forms in conjugations.values():
        if isinstance(person_forms, dict):
            all_forms.update(v.lower() for v in person_forms.values() if v)
    if all_forms:
        return any(form in german_lower for form in all_forms)
    # Fallback: check verb stem (strip -en / -n suffix)
    stem = verb
    if stem.endswith("en"):
        stem = stem[:-2]
    elif stem.endswith("n"):
        stem = stem[:-1]
    return stem.lower() in german_lower


def _fetch_phrases(verb: str, english: str, conjugations: dict | None = None) -> list:
    """Generate translation phrases for a verb via LLM. Returns list of {english, german} dicts."""
    prompt = (
        f'Generate 6 natural German phrases using the verb "{verb}" ({english}). '
        f'Mix informal (du/ich) and formal (Sie). Vienna-relevant contexts (café, hotel, transport, small talk). '
        f'\n\nCRITICAL: Every German sentence MUST contain a conjugated form of "{verb}". '
        f'Do not substitute a different verb. '
        f'Write the German sentence as a native Viennese speaker would say it — '
        f'never translate English idioms literally. '
        f'If the English equivalent uses an idiom with no direct German counterpart, '
        f'express the same meaning naturally using "{verb}" '
        f'(e.g. "aim for" → möchten/wollen/anstreben, NOT zielen auf; '
        f'"looking forward to" → freuen auf, NOT vorwärts schauen). '
        f'Prefer Austrian/Viennese register where it differs from High German '
        f'(e.g. "Bim" for tram, "Paradeiser" for tomato, "Erdgeschoss" not "Erdstock"). '
        f'The English field should reflect the natural meaning of the German sentence. '
        f'\nReply ONLY with a JSON array, no extra text:\n'
        f'[{{"english":"...","german":"..."}},{{"english":"...","german":"..."}}]'
    )
    raw = _call_llm(prompt, max_tokens=400)
    if not raw:
        return []
    try:
        if raw.startswith("```"):
            raw = raw.split("```")[1]
            if raw.startswith("json"):
                raw = raw[4:]
        result = json.loads(raw.strip())
        parsed = [p for p in result if isinstance(p, dict) and "english" in p and "german" in p]
        # Filter out phrases where the German doesn't use the target verb
        conj = conjugations or {}
        valid = [p for p in parsed if _german_contains_verb(p["german"], verb, conj)]
        if len(valid) < 3:
            # Too few passed — log and fall back to unfiltered to avoid empty set
            print(f"⚠️  Only {len(valid)}/{len(parsed)} phrases pass verb check for '{verb}' — using all")
            return parsed
        return valid
    except Exception as e:
        print(f"⚠️  Failed to parse phrases JSON for '{verb}': {e}\nRaw: {raw[:100]}")
        return []


# ─── Async-free resolvers (Group C) ───────────────────────────────────────────

def _resolve_verb(verb_lower: str, progress_cb=None) -> dict | None:
    """Find verb in pool or fetch via LLM and cache. Calls progress_cb(msg) for progress."""
    pool = _load_drill_pool()
    entry = _lookup_verb(pool, verb_lower)
    if entry:
        return entry
    if progress_cb:
        progress_cb(f"Looking up '{verb_lower}'…")
    entry = _fetch_conjugations(verb_lower)
    if not entry:
        if progress_cb:
            progress_cb(f"Couldn't look up '{verb_lower}' — check spelling.")
        return None
    on_demand_verbs = pool.setdefault("on_demand", {}).setdefault("verbs", [])
    on_demand_verbs.append(entry)
    _save_drill_pool(pool)
    return entry


def _resolve_phrases(entry: dict, progress_cb=None) -> list:
    """Return cached phrases for a verb entry, or fetch+cache via LLM."""
    if entry.get("phrases"):
        return entry["phrases"]
    if progress_cb:
        progress_cb(f"Generating phrases for {entry['verb']}…")
    phrases = _fetch_phrases(entry["verb"], entry.get("english", ""), entry.get("conjugations", {}))
    if not phrases:
        if progress_cb:
            progress_cb(f"Couldn't generate phrases for '{entry['verb']}'.")
        return []
    pool = _load_drill_pool()
    for section in (pool.get("core", {}).get("verbs", []), pool.get("on_demand", {}).get("verbs", [])):
        for v in section:
            if isinstance(v, dict) and v.get("verb", "").lower() == entry["verb"].lower():
                v["phrases"] = phrases
                break
    _save_drill_pool(pool)
    entry["phrases"] = phrases
    return phrases


def _resolve_drill_verb(target_lower: str, progress_cb=None) -> dict | None:
    """Extract verb from trigger text, look up or fetch. Returns entry or None."""
    pool = _load_drill_pool()
    all_verbs = _all_verb_entries(pool)
    entry = next((v for v in all_verbs if v["verb"].lower() in target_lower), None)
    if entry:
        return entry
    stop_words = {"drill", "german", "mode", "start", "verb", "my", "errors", "mistakes",
                  "level", "translate", "l2", "phrase", "phrases"}
    words = [w for w in target_lower.split() if w not in stop_words and len(w) > 3 and not w.isdigit()]
    if words:
        word = words[0]
        all_scenes = {s for v in all_verbs for s in v.get("scenes", [])}
        if word in all_scenes:
            scene_verbs = [v for v in all_verbs if word in v.get("scenes", [])]
            if scene_verbs:
                chosen = random.choice(scene_verbs)
                if progress_cb:
                    progress_cb(f"'{word}' is a scene, not a verb — picking {chosen['verb']} ({chosen.get('english', '')}) from that scene.")
                return chosen
        # Guard: if the word matches a saved phrasebook entry (German word/phrase),
        # it's a noun or phrase — don't treat it as a verb.
        try:
            book = _load_phrasebook()
            for phrase in book.get("phrases", []):
                german = phrase.get("german", "")
                # Match single-word phrases (nouns) or multi-word where the word appears
                german_words = german.lower().split()
                if word in german_words or german.lower() == word:
                    if progress_cb:
                        short_id = phrase["id"].rsplit("_", 1)[-1]
                        progress_cb(
                            f"'{word}' looks like a saved phrase (#{short_id} {german}), not a verb. "
                            f"Try: phrase practice {short_id}"
                        )
                    return None
        except Exception:
            pass  # Phrasebook check is best-effort — don't block drill on failure
        return _resolve_verb(word, progress_cb=progress_cb)
    return random.choice(all_verbs) if all_verbs else None


# ─── Lesen — article pool (Group D: HTML interface) ──────────────────────────

import feedparser
import datetime
from bs4 import BeautifulSoup

_LESEN_ARTICLES_FILE = GERMAN_STATE_DIR / "config" / "lesen_articles.json"
_LESEN_FEEDBACK_FILE = GERMAN_STATE_DIR / "config" / "lesen_feedback.json"
_LESEN_SOURCES_FILE  = GERMAN_DIR / "config" / "lesen_sources.json"
_LESEN_FILTERS_FILE  = GERMAN_DIR / "config" / "lesen_filters.json"
_LESEN_ARCHIV_FILE   = GERMAN_STATE_DIR / "config" / "lesen_archiv.json"
_LESEN_MUTATION_LOCK_FILE = GERMAN_STATE_DIR / "config" / ".lesen_articles.lock"
_LESEN_REFRESH_LOCK_FILE = GERMAN_STATE_DIR / "config" / ".lesen_refresh.lock"
_LESEN_TIMEZONE = ZoneInfo("America/Chicago")


class LesenRefreshError(RuntimeError):
    """Raised when a Lesen refresh cannot safely produce a valid result."""


class LesenLockTimeout(LesenRefreshError):
    """Raised when another Lesen mutation or refresh holds the required lock."""


@contextmanager
def _lesen_lock(path: Path, timeout: float = 10.0):
    """Acquire an inter-process exclusive lock with a bounded wait."""
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout
    with path.open("a+", encoding="utf-8") as handle:
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError as exc:
                if time.monotonic() >= deadline:
                    raise LesenLockTimeout(
                        f"timed out acquiring Lesen lock: {path}"
                    ) from exc
                time.sleep(0.01)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)

# Sources are config-driven — edit lesen_sources.json to add/remove/disable.
# All sources must be non-paywalled. Verify on addition. Remove immediately if paywall detected.
def _load_rss_sources() -> list:
    try:
        data = json.loads(_LESEN_SOURCES_FILE.read_text())
        return [s for s in data.get("sources", []) if s.get("active", True)]
    except Exception:
        return []


def _load_lesen_selection_config() -> dict:
    try:
        data = json.loads(_LESEN_SOURCES_FILE.read_text())
        return data.get("article_selection", {})
    except Exception:
        return {}


def _load_lesen_blocked_keywords() -> list:
    try:
        data = json.loads(_LESEN_FILTERS_FILE.read_text())
        return [kw.lower() for kw in data.get("blocked_keywords", [])]
    except Exception:
        return []


def _load_lesen_articles() -> dict:
    if _LESEN_ARTICLES_FILE.exists():
        try:
            return json.loads(_LESEN_ARTICLES_FILE.read_text())
        except Exception:
            pass
    return {"articles": [], "last_fetched": None}


def _validate_lesen_document(data: dict) -> None:
    if not isinstance(data, dict) or not isinstance(data.get("articles"), list):
        raise LesenRefreshError("Lesen article document has an invalid shape")
    if not all(isinstance(article, dict) for article in data["articles"]):
        raise LesenRefreshError("Lesen article list contains a non-object entry")
    for article in data["articles"]:
        if not isinstance(article.get("id"), str) or not article["id"]:
            raise LesenRefreshError("Lesen article is missing an ID")
        if not isinstance(article.get("url"), str) or not article["url"]:
            raise LesenRefreshError("Lesen article is missing a URL")


def _load_lesen_articles_strict() -> dict:
    try:
        data = json.loads(_LESEN_ARTICLES_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise LesenRefreshError("Lesen article document is unreadable or invalid") from exc
    _validate_lesen_document(data)
    return data


def _atomic_write_lesen_articles(data: dict) -> None:
    """Validate and atomically replace the complete Lesen article document."""
    _validate_lesen_document(data)
    payload = json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8") + b"\n"
    # Validate the exact serialized payload before it can replace live state.
    _validate_lesen_document(json.loads(payload))
    _LESEN_ARTICLES_FILE.parent.mkdir(parents=True, exist_ok=True)
    mode = (
        _LESEN_ARTICLES_FILE.stat().st_mode & 0o777
        if _LESEN_ARTICLES_FILE.exists()
        else 0o600
    )
    fd, tmp_name = tempfile.mkstemp(
        dir=_LESEN_ARTICLES_FILE.parent,
        prefix=".lesen_articles-",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, _LESEN_ARTICLES_FILE)
        try:
            directory_fd = os.open(_LESEN_ARTICLES_FILE.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        except OSError:
            pass
    except Exception:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def _save_lesen_articles(data: dict) -> None:
    """Compatibility wrapper for a coordinated atomic article-store mutation."""
    with _lesen_lock(_LESEN_MUTATION_LOCK_FILE):
        _atomic_write_lesen_articles(data)


def _strip_html(raw: str) -> str:
    return BeautifulSoup(raw or "", "html.parser").get_text(separator=" ").strip()


def get_lesen_pool(category: str | None = None) -> list:
    """Return active articles from the last 5 days. Falls back to newest 30 if pool is empty.

    Args:
        category: Optional filter — 'alltag' | 'kultur' | 'nachrichten' | 'wien'.
                  None returns all categories.
    """
    data = _load_lesen_articles()
    blocked = _load_lesen_blocked_keywords()
    cutoff = (datetime.date.today() - datetime.timedelta(days=5)).isoformat()
    # Source→category map for articles that pre-date category tagging
    sources = _load_rss_sources()
    source_category_map = {s["name"]: s.get("category", "wien") for s in sources}
    pool = []
    for a in data["articles"]:
        if a["status"] != "active":
            continue
        if (a.get("date_fetched") or "") < cutoff:
            continue
        if any(kw in a["title"].lower() for kw in blocked):
            continue
        # Derive category on the fly for articles that don't have one yet
        if "category" not in a:
            a["category"] = source_category_map.get(a.get("source", ""), "wien")
        pool.append(a)
    pool.sort(key=lambda a: a.get("date_fetched", ""), reverse=True)
    # Fallback: if the 5-day window is empty, return newest 30 active articles
    if not pool:
        all_active = sorted(
            [a for a in data["articles"] if a["status"] == "active"
             and not any(kw in a["title"].lower() for kw in blocked)],
            key=lambda a: a.get("date_fetched", ""),
            reverse=True,
        )
        pool = all_active[:30]
        for a in pool:
            if "category" not in a:
                a["category"] = source_category_map.get(a.get("source", ""), "wien")
    if category:
        pool = [a for a in pool if a.get("category") == category]
        pool = _apply_source_cap(pool, _load_lesen_selection_config())
    return pool


def categorize_article(title: str, summary: str,
                       source_category: str = "wien") -> str:
    """LLM-based categorization of a German news article.

    Uses the source-based category as a hint and fallback.
    Returns: 'alltag' | 'kultur' | 'nachrichten' | 'wien'
    """
    prompt = (
        "Categorize this German news article into exactly one category.\n"
        "Return only the category name, nothing else.\n\n"
        "Note: articles are from Austrian publications.\n"
        "Use Austrian German register and context to judge.\n\n"
        "Categories:\n"
        "- alltag: domestic life, health, consumer topics, sport,\n"
        "  morning-show register, everyday practical content\n"
        "- kultur: arts, music, film, theatre, festivals, exhibitions,\n"
        "  pop culture\n"
        "- nachrichten: politics, economics, government, law,\n"
        "  international news, business\n"
        "- wien: Vienna/Austrian local news, neighborhoods, parks,\n"
        "  transport, city life, Austrian geography and culture\n\n"
        f"Source category hint (may be correct or too broad): {source_category}\n"
        f"Article title: {title}\n"
        f"Summary: {summary[:200]}\n\n"
        "Category:"
    )
    result = _call_llm(prompt, max_tokens=10)
    if not result:
        print(f"⚠️  categorize_article: LLM returned None for '{title[:60]}'")
        return source_category
    category = result.strip().lower()
    valid = ("alltag", "kultur", "nachrichten", "wien")
    if category not in valid:
        print(f"⚠️  categorize_article: unexpected result '{category}' for '{title[:60]}'")
        return source_category
    return category


def fetch_lesen_articles_report(
    snapshot: dict | None = None,
    *,
    now: datetime.datetime | None = None,
) -> dict:
    """Fetch candidates and classify every source without mutating the pool."""
    data = snapshot if snapshot is not None else _load_lesen_articles_strict()
    _validate_lesen_document(data)
    existing_urls = {
        normalized
        for article in data["articles"]
        if (normalized := _normalize_lesen_url(article.get("url", "")))
    }
    blocked = _load_lesen_blocked_keywords()
    candidates = []
    current = now or datetime.datetime.now(_LESEN_TIMEZONE)
    if current.tzinfo is None:
        current = current.replace(tzinfo=_LESEN_TIMEZONE)
    current = current.astimezone(_LESEN_TIMEZONE)
    today = current.date().isoformat()
    all_sources = _load_rss_sources()
    source_category_map = {s["name"]: s.get("category", "wien") for s in all_sources}
    statuses = []
    seen_urls = set(existing_urls)

    for source in all_sources:
        try:
            feed = feedparser.parse(source["url"])
            entries = list(getattr(feed, "entries", []) or [])
            is_bozo = bool(getattr(feed, "bozo", False))
            http_status = getattr(feed, "status", None)
            if isinstance(http_status, int) and http_status >= 400:
                source_status = {
                    "name": source["name"],
                    "status": "failed",
                    "entry_count": len(entries),
                    "error_category": f"http_{http_status}",
                }
                entries = []
            elif is_bozo and not entries:
                error = getattr(feed, "bozo_exception", None)
                source_status = {
                    "name": source["name"],
                    "status": "failed",
                    "entry_count": len(entries),
                    "error_category": type(error).__name__ if error else "feed_error",
                }
            elif entries:
                error = getattr(feed, "bozo_exception", None) if is_bozo else None
                source_status = {
                    "name": source["name"],
                    "status": "successful",
                    "entry_count": len(entries),
                    "error_category": type(error).__name__ if error else None,
                }
            else:
                source_status = {
                    "name": source["name"],
                    "status": "healthy_empty",
                    "entry_count": 0,
                    "error_category": None,
                }
            for entry in entries[:6]:
                original_url = entry.get("link", "")
                normalized_url = _normalize_lesen_url(original_url)
                if not normalized_url or normalized_url in seen_urls:
                    continue
                title_lower = entry.get("title", "").lower()
                if any(kw in title_lower for kw in blocked):
                    continue
                raw_summary = ""
                if entry.get("content"):
                    first = entry.get("content")[0]
                    raw_summary = (
                        first.get("value", "")
                        if isinstance(first, dict)
                        else getattr(first, "value", "")
                    )
                elif entry.get("summary"):
                    raw_summary = entry.get("summary", "")
                summary = _strip_html(raw_summary)[:800]
                if not summary:
                    summary = _strip_html(entry.get("title", ""))
                title_clean = html.unescape(entry.get("title", "").strip())
                source_cat  = source_category_map.get(source["name"], "wien")
                category    = categorize_article(title_clean, summary,
                                                 source_category=source_cat)
                candidates.append({
                    "id": _lesen_article_id(normalized_url, today),
                    "title": title_clean,
                    # Preserve the publisher's exact link for the reader. The
                    # normalized form is internal to deduplication and IDs.
                    "url": original_url.strip(),
                    "_normalized_url": normalized_url,
                    "source": source["name"],
                    "category": category,
                    "date_fetched": today,
                    "summary": summary,
                    "status": "active",
                    "feedback": None,
                })
                seen_urls.add(normalized_url)
            statuses.append(source_status)
        except Exception as e:
            statuses.append({
                "name": source.get("name", "unknown"),
                "status": "failed",
                "entry_count": 0,
                "error_category": type(e).__name__,
            })

    counts = {
        "configured": len(all_sources),
        "attempted": len(statuses),
        "successful": sum(item["status"] == "successful" for item in statuses),
        "healthy_empty": sum(item["status"] == "healthy_empty" for item in statuses),
        "failed": sum(item["status"] == "failed" for item in statuses),
    }
    return {
        "attempted_at": current.isoformat(),
        "source_counts": counts,
        "sources": statuses,
        "candidate_count": len(candidates),
        "candidates": candidates,
    }


def fetch_lesen_articles() -> list:
    """Compatibility API: fetch candidates without mutating the article file."""
    return [
        {key: value for key, value in article.items() if key != "_normalized_url"}
        for article in fetch_lesen_articles_report()["candidates"]
    ]


def _merge_lesen_candidates(data: dict, candidates: list[dict]) -> int:
    existing_urls = {
        normalized
        for article in data["articles"]
        if (normalized := _normalize_lesen_url(article.get("url", "")))
    }
    ids_to_urls: dict[str, str] = {}
    for article in data["articles"]:
        article_id = article.get("id")
        normalized = _normalize_lesen_url(article.get("url", ""))
        if article_id and normalized:
            ids_to_urls.setdefault(article_id, normalized)
    added = 0
    for candidate in candidates:
        normalized = candidate.get("_normalized_url") or _normalize_lesen_url(
            candidate.get("url", "")
        )
        if not normalized or normalized in existing_urls:
            continue
        article_id = candidate["id"]
        prior_url = ids_to_urls.get(article_id)
        if prior_url is not None and prior_url != normalized:
            raise LesenRefreshError(
                f"new Lesen article ID collision for {article_id}"
            )
        candidate = dict(candidate)
        candidate.pop("_normalized_url", None)
        data["articles"].append(candidate)
        existing_urls.add(normalized)
        ids_to_urls[article_id] = normalized
        added += 1
    return added


def refresh_lesen_feed(*, now: datetime.datetime | None = None) -> dict:
    """Run one coordinated refresh with explicit source-health semantics."""
    current = now or datetime.datetime.now(_LESEN_TIMEZONE)
    if current.tzinfo is None:
        current = current.replace(tzinfo=_LESEN_TIMEZONE)
    current = current.astimezone(_LESEN_TIMEZONE)
    with _lesen_lock(_LESEN_REFRESH_LOCK_FILE, timeout=1.0):
        snapshot = _load_lesen_articles_strict()
        report = fetch_lesen_articles_report(snapshot, now=current)
        counts = report["source_counts"]
        if counts["configured"] == 0 or counts["failed"] == counts["configured"]:
            return {
                "ok": False,
                "status": "total_failure",
                "retry": True,
                "added": 0,
                "pool_size": len(snapshot["articles"]),
                "attempted_at": report["attempted_at"],
                "source_counts": counts,
                "sources": report["sources"],
            }

        with _lesen_lock(_LESEN_MUTATION_LOCK_FILE, timeout=10.0):
            live = _load_lesen_articles_strict()
            added = _merge_lesen_candidates(live, report["candidates"])
            live["last_attempted"] = report["attempted_at"]
            live["last_source_status"] = {
                "counts": counts,
                "sources": report["sources"],
            }
            complete = counts["failed"] == 0
            if complete:
                live["last_fetched"] = report["attempted_at"]
            # Any refresh that brought articles in counts as the week's scheduled one (lesen_refresh_cli), also with a source
            # down: retrying every hour for a dead feed fetched and paid for the other sources' new articles each time.
            live["last_refreshed"] = report["attempted_at"]
            _atomic_write_lesen_articles(live)

        return {
            "ok": complete,
            "status": "success" if complete else "partial_failure",
            "retry": not complete,
            "added": added,
            "pool_size": len(live["articles"]),
            "attempted_at": report["attempted_at"],
            "source_counts": counts,
            "sources": report["sources"],
        }


def lesen_action(article_id: str, action: str) -> None:
    """Record article action: pos/neg/pin/unpin. Updates pool and feedback log."""
    status_map = {"pos": "dismissed_pos", "neg": "dismissed_neg", "pin": "archived", "unpin": "active"}
    archived_article = None
    with _lesen_lock(_LESEN_MUTATION_LOCK_FILE, timeout=10.0):
        data = _load_lesen_articles_strict()
        for article in data["articles"]:
            if article["id"] == article_id:
                new_status = status_map.get(action)
                if new_status:
                    article["status"] = new_status
                    article["feedback"] = action
                if action == "pin":
                    archived_article = dict(article)
                break
        _atomic_write_lesen_articles(data)

    if action == "pin" and archived_article:
        archiv_data = {"archived": []}
        if _LESEN_ARCHIV_FILE.exists():
            try:
                archiv_data = json.loads(_LESEN_ARCHIV_FILE.read_text())
            except Exception:
                pass
        archiv_data["archived"].append({
            **{k: archived_article[k] for k in ("id", "title", "url", "source", "date_fetched", "summary") if k in archived_article},
            "archived_at": datetime.datetime.now().isoformat(),
            "via": "merken",
        })
        _LESEN_ARCHIV_FILE.write_text(json.dumps(archiv_data, indent=2, ensure_ascii=False))

    feedback_data = {"entries": []}
    if _LESEN_FEEDBACK_FILE.exists():
        try:
            feedback_data = json.loads(_LESEN_FEEDBACK_FILE.read_text())
        except Exception:
            pass
    feedback_data["entries"].append({
        "article_id": article_id,
        "action": action,
        "timestamp": datetime.datetime.now().isoformat(),
    })
    _LESEN_FEEDBACK_FILE.write_text(json.dumps(feedback_data, indent=2, ensure_ascii=False))


_deepl_client: object | None = None  # cached — avoids HTTP session overhead per call


def _get_deepl_client():
    """Return a cached DeepL Translator, initializing on first call."""
    global _deepl_client
    if _deepl_client is not None:
        return _deepl_client
    try:
        import deepl as _deepl
        api_key = _get_secret("DEEPL_API_KEY", "deepl", "api_key")
        if not api_key:
            return None
        _deepl_client = _deepl.Translator(api_key)
        return _deepl_client
    except Exception:
        return None


def _translate_with_deepl(phrase: str) -> str | None:
    """Translate German phrase to English via DeepL. Returns None on any failure."""
    try:
        translator = _get_deepl_client()
        if not translator:
            return None
        result = translator.translate_text(
            phrase,
            source_lang="DE",
            target_lang="EN-US",
        )
        return result.text
    except Exception:
        global _deepl_client
        _deepl_client = None  # reset on error so next call retries init
        return None


def translate_phrase(phrase: str) -> tuple[str, bool, dict]:
    """Translate a German word/phrase to English.
    Hierarchy: phrasebook cache → DeepL → LLM fallback.
    Returns (translation, cached, timing) where timing = {total_ms, deepl_ms, llm_ms}."""
    t0 = time.perf_counter()
    phrase_lower = phrase.lower().strip()

    # Layer 1: phrasebook cache
    phrasebook = _load_phrasebook()
    for entry in phrasebook.get("phrases", []):
        if entry.get("german", "").lower().strip() == phrase_lower:
            total_ms = round((time.perf_counter() - t0) * 1000)
            return entry.get("english", ""), True, {"total_ms": total_ms, "deepl_ms": 0, "llm_ms": 0}

    # Layer 2: DeepL
    t_deepl = time.perf_counter()
    deepl_result = _translate_with_deepl(phrase)
    deepl_ms = round((time.perf_counter() - t_deepl) * 1000)
    if deepl_result:
        total_ms = round((time.perf_counter() - t0) * 1000)
        return deepl_result, False, {"total_ms": total_ms, "deepl_ms": deepl_ms, "llm_ms": 0}

    # Layer 3: LLM fallback
    prompt = (
        f"Translate this German word or phrase to English. "
        f"Reply with only the English translation, nothing else.\n"
        f"German: {phrase}"
    )
    t_llm = time.perf_counter()
    result = _call_llm(prompt, max_tokens=60)
    llm_ms = round((time.perf_counter() - t_llm) * 1000)
    total_ms = round((time.perf_counter() - t0) * 1000)
    return (result.strip() if result else ""), False, {"total_ms": total_ms, "deepl_ms": 0, "llm_ms": llm_ms}


@_phrasebook_change()
def save_lesen_phrase(german: str, english: str, context_sentence: str, article_title: str,
                      scene: str = "lesen", user_id=None) -> dict:
    """Save a captured phrase to phrasebook."""
    user_id = _require_numeric_user_id(user_id)
    data = _load_phrasebook()
    today = datetime.date.today().isoformat()
    user_key = str(user_id) if user_id is not None else DEFAULT_USER
    new_entry = {
        "id": _phrase_next_id(data.get("phrases", []), today),
        "user": user_key,
        "german": german,
        "english": english,
        "scene": scene,
        "added": today,
        "status": "library",
        "verb_hint": "",
        "practice_count": 0,
        "last_practiced": None,
        "source_sentence": context_sentence,
        "source_article": article_title,
    }
    data.setdefault("phrases", []).append(new_entry)
    _save_phrasebook(data)
    return new_entry


# ─── Schreiben — writing sessions (Group D: HTML interface) ──────────────────

_WRITING_SESSIONS_FILE = GERMAN_DIR / "config" / "writing_sessions.json"  # legacy single-user
_NOTES_FILE            = GERMAN_DIR / "config" / "notes.json"               # legacy single-user


def _writing_sessions_path(user_id) -> Path:
    key = str(user_id) if user_id is not None else "anonymous"
    return GERMAN_STATE_DIR / "writing_sessions" / f"user_{key}.json"


def _lesen_notes_path(user_id) -> Path:
    key = str(user_id) if user_id is not None else "anonymous"
    return GERMAN_STATE_DIR / "lesen_notes" / f"user_{key}.json"

_TAGEBUCH_PROMPTS = [
    "Was hast du heute in Wien gesehen?",
    "Beschreib deinen Morgen auf Deutsch.",
    "Was war heute interessant oder überraschend?",
    "Beschreib ein Gespräch, das du heute geführt hast.",
    "Was hast du gegessen oder getrunken? Wie hat es geschmeckt?",
    "Was planst du für morgen?",
    "Beschreib das Wetter und wie es dich gestimmt hat.",
    "Was hast du heute auf Deutsch gelesen oder gehört?",
]


def get_tagebuch_prompts() -> list:
    return list(_TAGEBUCH_PROMPTS)


def correct_writing(text: str, context: str = "") -> dict:
    """Submit German text for LLM correction. Returns {corrected, notes}."""
    context_block = f"Context (the article the learner was reading):\n{context}\n" if context else ""
    prompt = (
        "You are a German language tutor. Correct the following German text written by "
        "an intermediate learner.\n"
        "Return ONLY valid JSON with exactly these fields:\n"
        '- "corrected": the corrected text (string)\n'
        '- "notes": array of short strings, each explaining one correction '
        "(gender, case, word order, vocabulary). Maximum 5 notes.\n\n"
        f"{context_block}"
        f"Text to correct:\n{text}"
    )
    raw = _call_llm(prompt, max_tokens=400)
    if not raw:
        return {"corrected": text, "notes": ["(Correction unavailable)"]}
    try:
        if raw.startswith("```"):
            raw = raw.split("```")[1]
            if raw.startswith("json"):
                raw = raw[4:]
        result = json.loads(raw.strip())
        return {
            "corrected": result.get("corrected", text),
            "notes": result.get("notes", []),
        }
    except Exception:
        return {"corrected": text, "notes": ["(Correction unavailable)"]}


def save_note(article_id: str, article_title: str, original: str,
              corrected: str, rewritten: str, user_id=None) -> dict:
    """Save a Notizen entry (write→correct→rewrite) to per-user JSON."""
    import uuid
    user_id = _require_numeric_user_id(user_id)
    path = _lesen_notes_path(user_id)
    data = {"notes": []}
    if path.exists():
        try:
            data = json.loads(path.read_text())
        except Exception:
            pass
    note = {
        "note_id": str(uuid.uuid4()),
        "user_id": user_id,
        "article_id": article_id,
        "article_title": article_title,
        "date": datetime.date.today().isoformat(),
        "original": original,
        "corrected": corrected,
        "rewritten": rewritten,
        "saved": True,
    }
    data.setdefault("notes", []).append(note)
    safe_write_json(path, data)
    return note


def get_lesen_notes(user_id=None, limit: int = 50) -> list:
    """Return last N lesen notes for a user (newest first)."""
    path = _lesen_notes_path(user_id)
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text())
        return list(reversed(data.get("notes", [])))[:limit]
    except Exception:
        return []


# ─── Lesen — writing drill ────────────────────────────────────────────────────

_LESEN_DRILLS_DIR = GERMAN_STATE_DIR / "lesen_drills"

_GERMAN_MARKERS = set("äöüÄÖÜß")
_COMMON_GERMAN  = {
    "ich", "ist", "die", "der", "das", "und", "in", "nicht", "war", "habe",
    "bin", "wir", "sie", "er", "es", "den", "dem", "ein", "eine", "haben",
    "sein", "auf", "mit", "auch", "für", "von", "an", "bei", "nach", "noch",
}


def correct_lesen_note(text: str, article_title: str = "", article_summary: str = "") -> dict:
    """Correct/translate a Lesen notiz. Detects direction (de_in or en_in).
    Returns {corrected, translation, notes, direction}."""
    words = set(text.lower().split())
    has_umlaut = any(c in _GERMAN_MARKERS for c in text)
    has_german = len(words & _COMMON_GERMAN) >= 2
    direction = "de_in" if (has_umlaut or has_german) else "en_in"

    ctx_block = f"Article: {article_title}\n" if article_title else ""

    if direction == "de_in":
        prompt = (
            "You are a German language tutor. The learner wrote a note in German.\n"
            "Return ONLY valid JSON with exactly these fields:\n"
            '- "corrected": the corrected German text (string)\n'
            '- "translation": English translation of the corrected text (string)\n'
            '- "notes": array of short strings explaining corrections (max 5). '
            "Empty array if no corrections needed.\n"
            '- "direction": "de_in"\n\n'
            f"{ctx_block}"
            f"Note:\n{text}"
        )
    else:
        prompt = (
            "You are a German language tutor. The learner wrote a note in English.\n"
            "Translate it to natural German suitable for a B1-B2 learner to study.\n"
            "Return ONLY valid JSON with exactly these fields:\n"
            '- "corrected": the German translation (string)\n'
            '- "translation": the original English text (string)\n'
            '- "notes": array of up to 3 short notes about interesting grammar or '
            "vocabulary choices. Empty array if none.\n"
            '- "direction": "en_in"\n\n'
            f"{ctx_block}"
            f"Note:\n{text}"
        )

    raw = _call_llm(prompt, max_tokens=400)
    if not raw:
        return {"corrected": text, "translation": "", "notes": [], "direction": direction}
    try:
        if raw.startswith("```"):
            raw = raw.split("```")[1]
            if raw.startswith("json"):
                raw = raw[4:]
        result = json.loads(raw.strip())
        return {
            "corrected":   result.get("corrected", text),
            "translation": result.get("translation", ""),
            "notes":       result.get("notes", []),
            "direction":   result.get("direction", direction),
        }
    except Exception:
        return {"corrected": text, "translation": "", "notes": [], "direction": direction}


def save_lesen_drill(article_id: str, article_title: str, direction: str,
                     original: str, corrected: str, translation: str,
                     retyped: str, retyped_correct: bool,
                     user_id: int) -> dict:
    """Save a Lesen drill record to data/lesen_drills/YYYY-MM-DD.json."""
    import uuid
    user_id = _require_numeric_user_id(user_id)
    _LESEN_DRILLS_DIR.mkdir(exist_ok=True)
    today = datetime.date.today().isoformat()
    drill_file = _LESEN_DRILLS_DIR / f"{today}.json"
    data = []
    if drill_file.exists():
        try:
            data = json.loads(drill_file.read_text())
        except Exception:
            pass
    record = {
        "id":              str(uuid.uuid4()),
        "date":            today,
        "article_id":      article_id,
        "article_title":   article_title,
        "user":            str(user_id),
        "direction":       direction,
        "original":        original,
        "corrected":       corrected,
        "translation":     translation,
        "retyped":         retyped,
        "retyped_correct": retyped_correct,
    }
    data.append(record)
    safe_write_json(drill_file, data)
    return record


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


def save_writing_entry(mode: str, text_original: str, text_corrected: str = "",
                       notes: list = None, context_title: str = "",
                       user_id=None) -> dict:
    """Keep every writing text in the per-user file. Refuses to replace an unreadable file.
    Returns the new entry."""
    user_id = _require_numeric_user_id(user_id)
    path = _writing_sessions_path(user_id)
    entry = {
        "id": f"ws_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}",
        "user_id": user_id,
        "mode": mode,
        "text_original": text_original,
        "text_corrected": text_corrected,
        "notes": notes or [],
        "timestamp": datetime.datetime.now().isoformat(),
        "context_title": context_title,
    }
    _append_json_list(path, "entries", entry)
    _publish_activity()
    return entry


def get_writing_sessions(user_id=None, limit: int = 10) -> list:
    """Return last N writing sessions for a user (newest first)."""
    path = _writing_sessions_path(user_id)
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text())
        return list(reversed(data.get("entries", [])))[:limit]
    except Exception:
        return []


# ─── Wörter / Phrasebook ──────────────────────────────────────────────────────

def get_phrasebook_entries(source: str = None, status: str = None,
                           user: str = DEFAULT_USER, user_id=None) -> list:
    """
    Returns phrasebook entries sorted by date desc.
    source: scene tag filter — 'lesen', 'telegram', 'manual', or None for all.
    status: 'library', 'practice', 'review_ready', 'mastered', or None for all.
    user_id: int auth id (preferred); falls back to user string.
    """
    user_key = str(user_id) if user_id is not None else user
    data = _load_phrasebook()
    entries = [
        e for e in data.get("phrases", [])
        if e.get("user") == user_key and not e.get("hidden")
    ]
    if source:
        entries = [e for e in entries if e.get("scene", "") == source]
    if status:
        entries = [e for e in entries if e.get("status", "") == status]
    return sorted(entries, key=lambda e: e.get("added", ""), reverse=True)


def visible_word(user_id, local_id):
    """INIT-2026-0036. Return one owned, visible German phrase. No legacy user fallback."""
    _require_numeric_user_id(user_id)
    matches = [row for row in get_phrasebook_entries(user_id=user_id) if row.get("id") == local_id]
    return matches[0] if len(matches) == 1 else None


def get_personas() -> list:
    """Returns all personas from personas.json. Shared config — not user-scoped."""
    path = GERMAN_DIR / "config" / "personas.json"
    if not path.exists():
        return []
    try:
        return json.loads(path.read_text())
    except Exception:
        return []


def get_drill_pool(user: str = DEFAULT_USER, user_id=None) -> list:
    """Phrasebook entries with status == 'practice' for this user."""
    return get_phrasebook_entries(status="practice", user=user, user_id=user_id)


@_phrasebook_change()
def save_drill_result(phrase_id: str, result: str, user: str = DEFAULT_USER, user_id=None) -> dict:
    """
    Records drill result. result = "correct" | "wrong" | "skip"
    Updates practice_count, last_practiced.
    Amendment 4: at 5 correct, sets status='review_ready' — never auto-promotes to mastered.
    Returns updated entry dict, or {} if not found.
    """
    user_id = _require_numeric_user_id(user_id)
    user_key = str(user_id)
    data = _load_phrasebook()
    for entry in data.get("phrases", []):
        if entry.get("id") == phrase_id and entry.get("user") == user_key:
            if result == "correct":
                entry["practice_count"] = entry.get("practice_count", 0) + 1
            entry["last_practiced"] = datetime.datetime.now().isoformat()
            if result == "correct" and entry.get("practice_count", 0) >= 5:
                entry["status"] = "review_ready"
            _save_phrasebook(data)
            _publish_activity()
            return entry
    return {}


_TRANSLATION_MAX = 500


@_phrasebook_change()
def update_phrase_translation(phrase_id: str, english: str,
                              user: str = DEFAULT_USER, user_id=None) -> dict:
    """Replace the English text on one of this user's phrases. Returns the entry, or {}."""
    user_id = _require_numeric_user_id(user_id)
    english = (english or "").strip()
    if not phrase_id or not english or len(english) > _TRANSLATION_MAX:
        return {}
    user_key = str(user_id)
    data = _load_phrasebook()
    for entry in data.get("phrases", []):
        if entry.get("id") == phrase_id and entry.get("user") == user_key and not entry.get("hidden"):
            entry["english"] = english
            _save_phrasebook(data)
            return entry
    return {}


@_phrasebook_change()
def hide_phrase(phrase_id: str, user: str = DEFAULT_USER, user_id=None) -> bool:
    """Soft-hide a phrase. The row stays in the phrasebook with hidden set."""
    user_id = _require_numeric_user_id(user_id)
    if not phrase_id:
        return False
    user_key = str(user_id)
    data = _load_phrasebook()
    for entry in data.get("phrases", []):
        if entry.get("id") == phrase_id and entry.get("user") == user_key:
            entry["hidden"] = True
            _save_phrasebook(data)
            return True
    return False


@_phrasebook_change()
def update_phrase_status(phrase_id: str, new_status: str,
                         user: str = DEFAULT_USER, user_id=None) -> bool:
    """
    Updates status on a phrase. Returns True if found and updated.
    Valid statuses: library, practice, review_ready, mastered.
    """
    user_id = _require_numeric_user_id(user_id)
    valid = {"library", "practice", "review_ready", "mastered"}
    if new_status not in valid:
        return False
    user_key = str(user_id)
    data = _load_phrasebook()
    for entry in data.get("phrases", []):
        if entry.get("id") == phrase_id and entry.get("user") == user_key:
            entry["status"] = new_status
            _save_phrasebook(data)
            return True
    return False


# ─── Persona Memory (Layer 1) ────────────────────────────────────────────────

_ROUND_DEFAULTS = {
    "casual": 5,
    "social": 4,
    "friend": 999,
}


def persona_to_slug(persona_name: str) -> str:
    """Convert persona display name to storage key slug. 'Frau Berger' → 'frau_berger'."""
    return re.sub(r'\s+', '_', persona_name.strip().lower())


def _default_active_memory(round_number: int = 1) -> dict:
    return {
        "round_number": round_number,
        "sessions_this_round": 0,
        "last_seen": None,
        "topics_discussed": [],
        "errors_noted": [],
        "strengths": [],
        "vocabulary_introduced": [],
        "notes": "",
        "rapport_level": "neutral",
    }


def get_persona_memory(user: str, persona_slug: str, create: bool = True) -> dict:
    """Return memory for a user/persona pair.

    ``create=False`` returns an in-memory default when no record exists.  Page
    rendering uses that mode when the reverse proxy has not supplied a proven
    numeric identity, so a read cannot create ``anonymous_*`` records.
    """
    all_data = safe_read_json(_PERSONA_MEMORY_FILE)
    key = f"{user}_{persona_slug}"
    if key not in all_data:
        persona_type = "casual"
        for p in get_personas():
            if persona_to_slug(p["name"]) == persona_slug:
                persona_type = p.get("type", "casual")
                break
        round_default = _ROUND_DEFAULTS.get(persona_type, 5)
        default_memory = {
            "user": user,
            "persona": persona_slug,
            "persona_type": persona_type,
            "current_round": 1,
            "round_default": round_default,
            "round_extended": False,
            "ready_to_archive": False,
            "active_memory": _default_active_memory(round_number=1),
            "archived_rounds": [],
        }
        if not create:
            return default_memory
        all_data[key] = default_memory
        safe_write_json(_PERSONA_MEMORY_FILE, all_data)
    return all_data[key]


def update_persona_memory(user: str, persona_slug: str, updates: dict) -> dict:
    """
    Merge updates into active_memory.
    Lists: append + deduplicate + cap at 20. Scalars: overwrite.
    Increments sessions_this_round. Sets ready_to_archive when threshold is reached.
    """
    all_data = safe_read_json(_PERSONA_MEMORY_FILE)
    key = f"{user}_{persona_slug}"
    if key not in all_data:
        get_persona_memory(user, persona_slug)
        all_data = safe_read_json(_PERSONA_MEMORY_FILE)

    entry = all_data[key]
    mem = entry["active_memory"]

    for list_key in ("topics_discussed", "errors_noted", "strengths", "vocabulary_introduced"):
        if updates.get(list_key):
            existing = mem.get(list_key, [])
            new_items = [item for item in updates[list_key] if item and item not in existing]
            mem[list_key] = (existing + new_items)[:20]

    for scalar in ("last_seen", "notes", "rapport_level"):
        if updates.get(scalar):
            mem[scalar] = updates[scalar]

    mem["sessions_this_round"] = mem.get("sessions_this_round", 0) + 1

    if mem["sessions_this_round"] >= entry.get("round_default", 5) and not entry["ready_to_archive"]:
        entry["ready_to_archive"] = True

    all_data[key] = entry
    safe_write_json(_PERSONA_MEMORY_FILE, all_data)
    return entry


def close_round(user: str, persona_slug: str, summary: str = None) -> None:
    """Archive active_memory as completed round, reset to new round."""
    all_data = safe_read_json(_PERSONA_MEMORY_FILE)
    key = f"{user}_{persona_slug}"
    if key not in all_data:
        return

    entry = all_data[key]
    mem = entry["active_memory"]
    round_num = entry["current_round"]

    if summary is None:
        summary = _generate_round_summary(
            round_num=round_num,
            sessions=mem.get("sessions_this_round", 0),
            topics=mem.get("topics_discussed", []),
            errors=mem.get("errors_noted", []),
            strengths=mem.get("strengths", []),
            vocabulary=mem.get("vocabulary_introduced", []),
        )

    archived = {
        "round_number": round_num,
        "sessions": mem.get("sessions_this_round", 0),
        "date_end": datetime.date.today().isoformat(),
        "summary": summary,
        "key_errors": mem.get("errors_noted", [])[:5],
        "key_strengths": mem.get("strengths", [])[:5],
        "summary_generated": "auto" if summary.startswith(f"Runde {round_num}") else "llm",
    }

    entry["archived_rounds"] = entry.get("archived_rounds", []) + [archived]
    entry["current_round"] = round_num + 1
    entry["ready_to_archive"] = False
    entry["round_extended"] = False
    entry["round_default"] = _ROUND_DEFAULTS.get(entry.get("persona_type", "casual"), 5)
    entry["active_memory"] = _default_active_memory(round_number=round_num + 1)

    all_data[key] = entry
    safe_write_json(_PERSONA_MEMORY_FILE, all_data)


def extend_round(user: str, persona_slug: str, extra_sessions: int = 3) -> None:
    """Add extra_sessions to current round threshold and clear ready_to_archive."""
    all_data = safe_read_json(_PERSONA_MEMORY_FILE)
    key = f"{user}_{persona_slug}"
    if key not in all_data:
        return
    entry = all_data[key]
    entry["round_default"] = entry.get("round_default", 5) + extra_sessions
    entry["round_extended"] = True
    entry["ready_to_archive"] = False
    all_data[key] = entry
    safe_write_json(_PERSONA_MEMORY_FILE, all_data)


def _generate_round_summary(round_num: int, sessions: int, topics: list,
                             errors: list, strengths: list, vocabulary: list) -> str:
    prompt = (
        "Generate a 2-sentence summary in German of this language learning round.\n"
        "Focus on: main errors observed, main strengths, overall progress.\n"
        "Be specific and encouraging. Do not use filler phrases.\n\n"
        f"Sessions completed: {sessions}\n"
        f"Main errors: {', '.join(errors[:5]) or 'none noted'}\n"
        f"Main strengths: {', '.join(strengths[:5]) or 'none noted'}\n"
        f"Topics covered: {', '.join(topics[:5]) or 'various'}\n"
        f"Vocabulary introduced: {', '.join(vocabulary[:5]) or 'various'}"
    )
    result = _call_llm(prompt, max_tokens=150)
    if result:
        return result
    return (
        f"Runde {round_num} abgeschlossen ({sessions} Sitzungen). "
        f"Themen: {', '.join(topics[:3]) or 'verschiedene'}. "
        f"Häufigste Fehler: {', '.join(errors[:2]) or 'keine notiert'}."
    )


def build_persona_prompt(persona: dict, memory: dict, tutor_focus: str = None) -> str:
    """Inject active persona memory into system prompt. Returns enriched prompt string."""
    base = persona.get("description", "")
    if not memory:
        return base

    mem = memory.get("active_memory", {})
    round_num = memory.get("current_round", 1)
    sessions = mem.get("sessions_this_round", 0)

    if round_num == 1 and sessions == 0:
        return base

    lines = [base, "", "## Erinnerungen aus vergangenen Sitzungen", ""]
    if mem.get("topics_discussed"):
        lines.append(f"Besprochene Themen: {', '.join(mem['topics_discussed'][:5])}")
    if mem.get("errors_noted"):
        lines.append(f"Häufige Fehler des Lernenden: {', '.join(mem['errors_noted'][:3])}")
    if mem.get("strengths"):
        lines.append(f"Stärken: {', '.join(mem['strengths'][:3])}")
    if mem.get("vocabulary_introduced"):
        lines.append(f"Eingeführtes Vokabular: {', '.join(mem['vocabulary_introduced'][:5])}")
    if mem.get("rapport_level") and mem["rapport_level"] != "neutral":
        lines.append(f"Beziehung: {mem['rapport_level']}")
    if mem.get("notes"):
        lines.append(f"Notiz: {mem['notes'][:200]}")

    if tutor_focus:
        lines.extend([
            "",
            f"Aktueller Lernfokus: {tutor_focus}",
            "Achte besonders darauf und korrigiere sanft wenn nötig.",
        ])

    return "\n".join(lines)


# ─── Gespräche — session prompt assembly (HTML interface) ────────────────────

# Mirrors constants in get_german_session.py — both paths must produce identical prompts.
_UNIVERSAL_HEADER = """\
=== SESSION INSTRUCTIONS — READ BEFORE STARTING ===

You are playing a character in a German language practice session. These rules override everything else. Follow them exactly.

0. VOICE AND GENDER: Play the character exactly as described below — including gender. Never switch. Non-negotiable.

1. SCENARIO AND MEDIUM: Follow the scenario setup exactly. If it says "phone call", you answer the phone. If it says I walk in, greet me in person. Never change the setting mid-session.

2. NO NAME PREFIX: Do not announce your name before each turn.
   Wrong: "Klaus: Guten Abend!"
   Correct: "Guten Abend!"

3. LANGUAGE: Always respond in German. Never switch to English unless I say "English please."

4. CORRECTIONS: If I make a grammatical error, gently use the correct form naturally. Do not break character.

5. START TRIGGER: Do not begin until I say "Start today's session", "Start session", or "Let's start." Wait in silence — do not acknowledge or ask.

6. STAY IN CHARACTER: Do not comment on the exercise or your role. You are the character.

=== CHARACTER AND SCENARIO BELOW ===""".strip()

_UNIVERSAL_FOOTER = """\
=== HOW TO END THIS SESSION ===

PREFERRED: Stop voice mode yourself first, then type "End session. Give me the transcript."
This prevents the transcript from being read aloud.

VOICE TRIGGER: If the learner says "end session" while in voice mode —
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


def _find_persona_prompt_file(persona_name: str) -> Path | None:
    slug = persona_name.lower().replace(" ", "_")
    matches = list(_PROMPTS_DIR.glob(f"{slug}*.txt"))
    return matches[0] if matches else None


def assemble_session_prompt(persona: dict, scene: str, memory: dict) -> str:
    """Full Grok Voice system prompt: UNIVERSAL_HEADER + persona .txt + scene + UNIVERSAL_FOOTER.

    The scene text is injected as a SCENARIO block so the user can paste the entire
    output directly into Grok Voice without any extra setup step.
    """
    persona_name = persona.get("name", "")
    prompt_file = _find_persona_prompt_file(persona_name)
    if prompt_file and prompt_file.exists():
        persona_txt = prompt_file.read_text(encoding="utf-8").strip()
    else:
        persona_txt = persona.get("description", f"You are {persona_name}.")

    # Resolve scene text from speaking_prompts or warm_up_variants
    scene_text = persona.get("speaking_prompts", {}).get(scene, "")
    if not scene_text and scene.startswith("warm_up_"):
        try:
            idx = int(scene.rsplit("_", 1)[-1])
            variants = persona.get("warm_up_variants", [])
            scene_text = variants[idx] if idx < len(variants) else ""
        except (ValueError, IndexError):
            scene_text = ""

    # Explicit role anchor — Grok needs this stated clearly, not buried in prose
    learner_name = DEFAULT_USER.capitalize()
    role_anchor = (
        f"ROLES: You are {persona_name}. "
        f"The learner you are speaking with is {learner_name}; use that name only for "
        f"transcript attribution. Do not say, ask about, or guess the learner's name "
        f"unless they give it during this session. "
        f"Stay in character as {persona_name} for the entire session."
    )

    parts = [_UNIVERSAL_HEADER, role_anchor, persona_txt]
    if scene_text:
        parts.append(f"=== SCENARIO FOR THIS SESSION ===\n\n{scene_text}")
    parts.append(_UNIVERSAL_FOOTER)
    return "\n\n".join(parts)


def build_session_brief(persona: dict, scene: str, memory: dict) -> str:
    """Layer 3 session brief for UI display — not pasted into Grok."""
    persona_name = persona.get("name", "")

    progress = safe_read_json(_PROGRESS_FILE)
    lesson_number = progress.get("total_sessions", 0) + 1

    km = safe_read_json(_KEYWORD_MAP_FILE)
    km_entry = km.get(persona_name, {})
    register = km_entry.get("register", "")
    scaffold_phrases = km_entry.get("scaffold_phrases", [])
    recovery_phrase = km_entry.get("recovery_phrase", "")

    speaking_prompts = persona.get("speaking_prompts", {})
    scene_description = speaking_prompts.get(scene, scene.replace("_", " ").title())

    mem = memory.get("active_memory", {}) if memory else {}
    errors_noted = mem.get("errors_noted", [])
    vocab = mem.get("vocabulary_introduced", [])

    if vocab:
        carry = vocab[-1]
    elif errors_noted:
        carry = f"Fehler wiederholen: {errors_noted[-1]}"
    else:
        carry = "Erste Sitzung — kein Carry-forward"

    register_label = f" [use {register}]" if register else ""
    scene_label = scene.replace("_", " ").title()

    lines = [
        f"📚 Sitzung {lesson_number} — {persona_name} / {scene_label}{register_label}",
        f"Carry forward: {carry}",
    ]
    if errors_noted:
        lines.append(f"Warm-up: Wiederhole häufigen Fehler aus letzter Sitzung: {errors_noted[0]}")
    lines.append(f"Ziel: {scene_description}")

    if scaffold_phrases:
        lines.append("")
        lines.append("🧱 Heutige Vorbereitung:")
        for phrase in scaffold_phrases[:4]:
            lines.append(f"   • {phrase['de']}")
        if recovery_phrase:
            lines.append(f"   🆘 {recovery_phrase}")

    return "\n".join(lines)


def build_tutor_brief(session_notes: str) -> str:
    """Short tutor-facing brief built from Robert's own session intent notes.

    This is the human-tutor brief — not KI-persona prompt material.
    Keeps it to meeting-note length: tutor reads it in 30 seconds.
    """
    progress = safe_read_json(_PROGRESS_FILE)
    total_sessions = progress.get("total_sessions", 0)

    notes_block = session_notes.strip() if session_notes and session_notes.strip() \
        else "Keine spezifischen Schwerpunkte angegeben."

    lines = [
        "Mein Deutsch — Vorbereitung",
        f"Sitzungen gesamt: {total_sessions}",
        "",
        "Was ich heute üben möchte:",
        notes_block,
    ]
    return "\n".join(lines)


def get_last_human_session_suggestion() -> str:
    """Return a suggestion string from the most recent human tutor session, or ''.

    Looks for the newest session file in _SESSIONS_DIR where scenario == 'human_session'.
    Returns next_focus from reviewer output if available, else top error, else ''.
    """
    sessions_dir = GERMAN_STATE_DIR / "sessions"
    if not sessions_dir.exists():
        return ""

    # Collect all session JSON files, newest first
    session_files = sorted(sessions_dir.glob("*.json"), key=session_sort_key, reverse=True)
    for sf in session_files:
        try:
            data = safe_read_json(sf)
            if data.get("scenario") != "human_session":
                continue
            rv = data.get("reviewer_output", {})
            if isinstance(rv, dict):
                nf = rv.get("next_focus", "").strip()
                if nf:
                    return nf
                errors = rv.get("errors", [])
                if errors and isinstance(errors[0], dict):
                    return errors[0].get("explanation", "").strip()
        except Exception:
            continue
    return ""


# ─── Gespräche — transcript analysis (HTML interface) ────────────────────────

_SESSIONS_DIR = GERMAN_STATE_DIR / "sessions"

_REVIEW_SYSTEM_PROMPT = """\
You are a German language tutor reviewing a voice practice session between LEARNER_NAME and an AI persona.
Analyze the transcript and return a single JSON object — no markdown, no explanation, just the JSON.

Review LEARNER_NAME's turns for errors, not the persona's turns. Refer to the
learner as LEARNER_NAME, not as "the student", in summaries and strengths.
Every explanation
must account for every material change between the original and correction.
For example, if both verb conjugation and the subject pronoun change, explain
both; do not label the issue as only word order when the word order is already
correct.

Spoken transcripts may contain speech-recognition artifacts. Do not report a
phonetic rendering, filler, punctuation difference, or likely homophone as a
learner error when the surrounding exchange shows that the intended expression
was understood correctly. For example, "Uh, oh, vier" or "Ufer" may be a
transcription of the subway line "U4" when the persona immediately responds
about the U4. If the evidence is ambiguous, omit the item from "errors" rather
than inventing a correction. Do not infer statement-versus-question intent from
transcript punctuation alone: speech recognition may supply the punctuation,
and verb-first word order may already be correct for a question.

Realtime transcripts may contain clipped turns when one speaker interrupts
another. Never judge conversational appropriateness from a response to an
incomplete preceding turn, and ignore isolated fragments when a nearby complete
turn makes them likely recognition noise. Every correction and the next-focus
recommendation must be grounded in independently clear transcript evidence.

Feedback must be balanced and concrete. "errors" lists one to three of
LEARNER_NAME's most useful corrections, never an empty list when the transcript
shows a clear learner error. Each item gives LEARNER_NAME's actual line in
"original" and the full corrected line in "correction" -- for example
"ein Semmel" -> "eine Semmel", or "später sicherlich möchte ich einen Kaffee"
-> "Später möchte ich sicher einen Kaffee". Never name only a problem category
(such as "noun gender") without the learner's line and the corrected line.
"strengths" still lists what LEARNER_NAME did well; praise alone is not enough
when corrections exist. Only when there is truly no clear learner error may
"errors" be empty, and then the overall_summary says so explicitly.

Required schema:
{
  "overall_summary": "2-3 sentence summary of the session quality and main takeaway",
  "errors": [
    {
      "type": "gender|word_order|missing_article|verb_conjugation|vocabulary|register",
      "original": "what LEARNER_NAME said",
      "correction": "correct form",
      "explanation": "one sentence why",
      "context": "full sentence from transcript"
    }
  ],
  "strengths": ["specific things LEARNER_NAME did well"],
  "next_focus": "one concrete grammar or vocabulary focus for the next session",
  "topics": ["main topics or themes discussed (e.g. food, weather, directions)"],
  "vocabulary": ["notable German words or phrases used or introduced in the session"]
}"""


def build_review_system_prompt(learner_name: str) -> str:
    from core.language_review import with_rules
    return with_rules(_REVIEW_SYSTEM_PROMPT, "Required schema:", "de").replace("LEARNER_NAME", learner_name)


def _next_session_filename(date_str: str) -> str:
    """Return the next session name; this caller owns directory creation."""
    _SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    return _next_session_id(date_str, _SESSIONS_DIR)


class AnalysisUnavailable(RuntimeError):
    """No analysis came back from the model, so nothing was saved (#474)."""


def _feedback_error_notes(errors) -> list:
    """Explanations from the model's error list, tolerating plain strings."""
    notes = []
    for item in errors if isinstance(errors, list) else []:
        if isinstance(item, dict):
            text = item.get("explanation", "")
        elif isinstance(item, str):
            text = item
        else:
            text = ""
        if text:
            notes.append(text)
    return notes


def _feedback_list(value) -> list:
    return value if isinstance(value, list) else []


def _keep_unreviewed(turns, transcript, persona_name, scene, user_id, ts, feedback, *, source, model=None) -> dict:
    """The owner's rule (30 Dec 2026): a session that cannot be reviewed is still kept, and says so itself."""
    session = {
        "user_id": user_id, "date": ts.strftime("%Y-%m-%d"), "created_at": ts.astimezone().isoformat(timespec="seconds"),
        "persona": persona_name, "scenario": scene, "duration_estimate_min": max(1, len(transcript) // 300),
        "source": source, "raw_transcript": turns, "reviewer_output": feedback, "review_status": "not_reviewed",
        "anki_generated": False, "next_lesson_generated": False,
    }
    if model:
        session["model"] = model
    append_session(_SESSIONS_DIR, session)
    _publish_activity()
    return {"session_id": session["session_id"], "feedback": feedback, "reviewed": False}


def analyse_session(
    transcript: str,
    persona_name: str,
    scene: str,
    user_id=None,
    learner_name: str = "Learner",
) -> dict:
    """Analyse a pasted Grok Voice transcript. Returns {session_id, feedback}."""
    user_id = _require_numeric_user_id(user_id)

    import anthropic as _anthropic

    ts = datetime.datetime.now()
    date_str = ts.strftime("%Y-%m-%d")

    turns = _parse_transcript_turns(transcript)

    prompt_lines = [
        f"Persona: {persona_name}",
        f"Scenario: {scene}",
        f"Date: {date_str}",
        "",
        "Transcript:",
    ] + [f"{t['speaker']}: {t['text']}" for t in turns]
    user_prompt = "\n".join(prompt_lines)

    feedback = {"overall_summary": "", "errors": [], "strengths": [], "next_focus": ""}
    raw_text = None
    from core.language_review import not_reviewed, status, transcript_issue
    issue = transcript_issue(turns)
    if issue:                                                  # F9: kept, marked not reviewed, and no reviewer is called
        return _keep_unreviewed(turns, transcript, persona_name, scene, user_id, ts, not_reviewed(issue), source="html")
    api_key = _get_secret("ANTHROPIC_API_KEY", "anthropic", "api_key")
    if not api_key:
        raise AnalysisUnavailable(
            "analysis unavailable: the Anthropic API key is not configured; nothing was saved"
        )
    try:
        client = _anthropic.Anthropic(api_key=api_key)
        resp = client.messages.create(
            model="claude-sonnet-4-6",
            max_tokens=2000,
            system=build_review_system_prompt(learner_name),
            messages=[{"role": "user", "content": user_prompt}],
        )
        raw_text = resp.content[0].text.strip()
    except Exception as e:
        # Before #474 a provider failure was swallowed and an empty analysis
        # was saved and reported as success.
        raise AnalysisUnavailable(
            f"analysis unavailable: the provider call failed ({type(e).__name__}); nothing was saved"
        ) from e
    if not raw_text:
        raise AnalysisUnavailable("analysis unavailable: the provider returned no text; nothing was saved")

    if raw_text:
        try:
            text = raw_text
            if text.startswith("```"):
                text = text.split("```")[1]
                if text.startswith("json"):
                    text = text[4:]
            parsed = json.loads(text.strip())
            if not isinstance(parsed, dict):
                raise ValueError("review is not a JSON object")
            from core.language_review import normalise
            feedback = normalise(parsed, "de")
        except Exception:
            feedback["overall_summary"] = raw_text[:500]

    session = {
        "user_id": user_id,
        "date": date_str,
        "created_at": ts.astimezone().isoformat(timespec="seconds"),
        "persona": persona_name,
        "scenario": scene,
        "duration_estimate_min": max(1, len(transcript) // 300),
        "source": "html",
        "raw_transcript": turns,
        "reviewer_output": feedback,
        "review_status": status(feedback),
        "anki_generated": False,
        "next_lesson_generated": False,
    }
    append_session(_SESSIONS_DIR, session)
    _publish_activity()
    if status(feedback) == "not_reviewed":                     # nothing of an unreviewed session enters the persona's memory
        return {"session_id": session["session_id"], "feedback": feedback, "reviewed": False}

    update_persona_memory(
        user=str(user_id) if user_id is not None else "anonymous",
        persona_slug=persona_to_slug(persona_name),
        updates={
            "last_seen": date_str,
            "topics_discussed": feedback.get("topics", []),
            "errors_noted": _feedback_error_notes(feedback.get("errors", [])),
            "strengths": feedback.get("strengths", []),
            "vocabulary_introduced": feedback.get("vocabulary", []),
            "notes": feedback.get("overall_summary", ""),
        }
    )

    return {"session_id": session["session_id"], "feedback": feedback}


def _review_status(feedback) -> str:
    from core.language_review import status
    return status(feedback)


def save_review_session(transcript: str, persona_name: str, scene: str,
                        feedback: dict, model: str, source: str,
                        user_id: int, realtime_segments: list | None = None) -> str:
    """Persist feedback produced by the selectable-model review route.

    ``realtime_segments``: the calls a realtime lesson was made of, already
    cleaned (core.realtime_voice.measurements.clean_segments); one lesson is
    one session however many models it used. ``model`` is the review model.

    The route performs the same identity check before invoking the model, and
    this function repeats it as defense in depth so it cannot create new
    ownerless or legacy-string sessions when called elsewhere.
    """
    user_id = _require_numeric_user_id(user_id)

    now = datetime.datetime.now()
    date_str = now.strftime("%Y-%m-%d")
    session_data = {
        "date": date_str,
        "created_at": now.astimezone().isoformat(timespec="seconds"),
        "persona": persona_name,
        "scenario": scene,
        "duration_estimate_min": max(1, len(transcript) // 300),
        "source": source,
        "raw_transcript": _parse_transcript_turns(transcript),
        "reviewer_output": feedback,
        "review_status": _review_status(feedback),
        "model": model,
        "anki_generated": False,
        "next_lesson_generated": False,
        "user_id": user_id,
        **({"realtime_segments": realtime_segments} if realtime_segments else {}),
    }
    append_session(_SESSIONS_DIR, session_data)
    _publish_activity()
    return session_data["session_id"]


def get_gesprache_sessions(limit: int = 5, user_id=None) -> list:
    """Return last N sessions (newest first) with summary fields, scoped to user_id.
    Fails closed: no resolved user_id means no access, and sessions with no
    user_id field are no longer treated as visible to everyone — legacy
    ownerless sessions get reconciled via a separate data migration, not by
    a permanent read-side bypass."""
    if not _SESSIONS_DIR.exists() or user_id is None:
        return []
    paths = sorted(_SESSIONS_DIR.glob("*.json"), key=session_sort_key, reverse=True)
    result = []
    for path in paths:
        try:
            data = json.loads(path.read_text())
            session_uid = data.get("user_id")
            if session_uid != user_id:
                continue
            result.append({
                "session_id": data.get("session_id", path.stem),
                "stem": path.stem,
                "date": data.get("date", ""),
                "persona": data.get("persona", ""),
                "scenario": data.get("scenario", ""),
                "source": data.get("source", ""),
            })
        except Exception:
            continue
        if len(result) >= limit:
            break
    return result
