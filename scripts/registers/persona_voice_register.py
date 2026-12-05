"""Build the persona and voice register from the pinned files and the practice personas.

One layout for every domain page and for the overall view. Run from the repository root:

    python3 scripts/registers/persona_voice_register.py

A persona or voice change is still a new release folder plus a pin change. This script only reads.
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs" / "registers"

COLUMNS = ("Name", "Release", "Manner", "OpenAI voice", "Grok voice", "Change note")


def _read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _manner(text: str, limit: int = 320) -> str:
    words = " ".join((text or "").split())
    if len(words) <= limit:
        return words
    cut = words[:limit].rsplit(" ", 1)[0]
    return cut.rstrip(".,;:") + "…"


def _assigned(text: str, key: str, value: str) -> bool:
    """A compose assignment, not a comment. ${KEY:-value} counts as that default."""
    default = f"{key}=${{{key}:-{value}}}"
    for line in text.splitlines():
        body = line.split("#", 1)[0].replace(" ", "")
        if f"{key}={value}" in body or f'{key}:"{value}"' in body or default in body:
            return True
    return False


def _voice_path(compose: str, name: str) -> str:
    text = (ROOT / compose).read_text(encoding="utf-8")
    if name == "mc":
        if _assigned(text, "MINIMOI_MC_VOICE_PATH", "direct"):
            return "direct, the provider the owner chooses"
        if _assigned(text, "MINIMOI_MC_VOICE_PATH", "realtime"):
            return "walk, OpenAI only"
        return "not set in this file"
    if _assigned(text, "MINIMOI_COS_VOICE_DIRECT", "1") and _assigned(text, "MINIMOI_COS_DIRECT_VOICE_PRODUCTION", "1"):
        return "direct, the provider the owner chooses"
    return "not set in this file"


def _partner(domain: str, root: Path, release_name: str) -> dict:
    pin = _read(root / "pin.json")
    release = pin["release"]
    folder = root / "releases" / release
    card = _read(folder / "voice.json")
    note = folder / "CHANGES.md"
    return {
        "domain": domain,
        "rows": [{
            "Name": release_name,
            "Release": release,
            "Manner": _manner(card.get("card") or ""),
            "OpenAI voice": (card.get("voices") or {}).get("openai") or "",
            "Grok voice": (card.get("voices") or {}).get("xai") or "",
            "Change note": "yes" if note.is_file() and note.read_text(encoding="utf-8").strip() else "no",
        }],
        "production_path": _voice_path("docker-compose.prod.yml", "mc" if domain == "Guild" else "cos"),
        "dev_path": _voice_path("docker-compose.staging.yml", "mc" if domain == "Guild" else "cos"),
        "source": str(root.relative_to(ROOT)),
    }


def _practice(domain: str, path: Path, page: str) -> dict:
    people = _read(path)
    rows = []
    for person in people:
        rows.append({
            "Name": person.get("name") or "",
            "Release": "practice persona file",
            "Manner": _manner(person.get("description") or ""),
            "OpenAI voice": "the learner's choice on the practice page",
            "Grok voice": "the learner's choice on the practice page",
            "Change note": "the persona file is the note",
        })
    return {
        "domain": domain,
        "rows": rows,
        "production_path": f"practice page, the learner chooses OpenAI or Grok ({page})",
        "dev_path": "the same page on Dev",
        "source": str(path.relative_to(ROOT)),
    }


def domains() -> list[dict]:
    cos_prod = (ROOT / "docker-compose.minimoi-1-2-production.yml").read_text(encoding="utf-8")
    pages = [
        _partner("Guild", ROOT / "services/mc_operations/personas/mc-chat", "Master Craftsman"),
        _partner("Chief of Staff", ROOT / "domains/cos/voice", "Chief of Staff"),
        _practice("Mein Deutsch", ROOT / "domains/german/data/config/personas.json",
                  "domains/german templates, the practice provider menu"),
        _practice("Meu Português", ROOT / "domains/portuguese/data/personas.json",
                  "domains/portuguese/templates/portuguese_conversas.html"),
    ]
    # Chief of Staff's production path is the 1.2 layer, not docker-compose.prod.yml.
    if _assigned(cos_prod, "MINIMOI_COS_VOICE_DIRECT", "1") and _assigned(cos_prod, "MINIMOI_COS_DIRECT_VOICE_PRODUCTION", "1"):
        pages[1]["production_path"] = "direct, the provider the owner chooses"
    return pages


def _table(rows: list[dict]) -> str:
    head = "| " + " | ".join(COLUMNS) + " |"
    rule = "| " + " | ".join("---" for _ in COLUMNS) + " |"
    body = ["| " + " | ".join(row[name].replace("|", "/") for name in COLUMNS) + " |" for row in rows]
    return "\n".join([head, rule, *body])


def _page(item: dict) -> str:
    return "\n".join([
        f"# {item['domain']}",
        "",
        "Persona and voice register. Generated from the pinned files. Do not edit this page by hand.",
        "",
        f"Source: `{item['source']}`",
        "",
        f"Production voice path: {item['production_path']}",
        "",
        f"Dev voice path: {item['dev_path']}",
        "",
        _table(item["rows"]),
        "",
    ])


def render() -> dict[str, str]:
    pages = domains()
    files = {}
    slugs = {
        "Guild": "guild.md",
        "Chief of Staff": "chief-of-staff.md",
        "Mein Deutsch": "mein-deutsch.md",
        "Meu Português": "meu-portugues.md",
    }
    for item in pages:
        files[slugs[item["domain"]]] = _page(item)
    overall = ["# Persona and voice register", "",
               "The whole platform, gathered from the domain pages. The same columns. Do not edit this page by hand.",
               "",
               "Find it here: `docs/registers/`. Each domain page is the source. This page only gathers them.",
               ""]
    for item in pages:
        overall.extend([
            f"## {item['domain']}",
            "",
            f"Production voice path: {item['production_path']}",
            "",
            f"Dev voice path: {item['dev_path']}",
            "",
            _table(item["rows"]),
            "",
        ])
    files["README.md"] = "\n".join(overall)
    return files


def write() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for name, text in render().items():
        (OUT / name).write_text(text, encoding="utf-8")


if __name__ == "__main__":
    write()
