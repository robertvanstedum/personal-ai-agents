#!/usr/bin/env python3
"""Move Master Craftsman's persona pin to another release, everywhere the pin is named (specs/mm13-path2.md, section 16).

    python3 scripts/mc_persona/pin_release.py             the pinned release, and whether every place agrees
    python3 scripts/mc_persona/pin_release.py 0.1.38      move the pin; the same command with the old release moves it back

One release is named in seven files. A release that adds a card also needs it in his runtime's card list and in the
card tool's list of names, or he sees a pointer to a card he cannot open. Moved by hand, one place is easily left behind.

It edits the checkout it stands in and nothing else: no commit, no host, no deploy. Whoever runs it on a branch for
staging pins only what is built from that branch; production follows only when the change is merged and tagged, on the
owner's word. It refuses, before writing anything, a release whose files differ from its manifest and a place that does
not name the release pin.json names. Standard library only."""
from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PERSONA = "services/mc_operations/personas/mc-chat"
HANDBOOK_CARD = "minimoi-engineering"                        # comes with the handbook, never with a persona release
DOCKERFILE, STAGING = "docker/mc-agent-container/Dockerfile", "scripts/staging/beta_dev_deploy.py"
RUNTIME = "docker/mc-agent-container/openclaw.json"
CATALOGUES = ("core/mc_tools/tools.json", "services/mc_operations/plugins/minimoi-tools/tools.json")
# (file, the text that names the release; {} is the version). Each must be there exactly once.
NAMED = (
    (f"{PERSONA}/pin.json", '{{"release": "{}"}}'),
    (DOCKERFILE, "personas/mc-chat/releases/{}/ /opt/minimoi/mc-agent/persona/"),
    (DOCKERFILE, "minimoi.persona={} "),
    (STAGING, 'personas/mc-chat/releases/{}/"'),
    (STAGING, "minimoi.persona={} "),
    ("minimoi_portal/guild_ui/mc/voice_walk.py", '"MINIMOI_MC_PERSONA_RELEASE", "{}"'),
)


class Refused(SystemExit):
    def __init__(self, why: str):
        super().__init__(f"refused, nothing was changed: {why}")


def cards(root: Path, release: str) -> list[str]:
    """The cards he has with this release. Refuses a release that start.sh would refuse for its hashes."""
    folder = root / PERSONA / "releases" / release
    try:
        manifest = json.loads((folder / "manifest.json").read_text())
        for name, digest in manifest["files"].items():
            if hashlib.sha256((folder / name).read_bytes()).hexdigest() != digest:
                raise Refused(f"{release}/{name} differs from its manifest")
    except (OSError, ValueError, KeyError) as error:
        raise Refused(f"release {release} cannot be read: {error}") from None
    if manifest.get("version") != release or (manifest.get("handbook") or {}).get("load") != "skill":
        raise Refused(f"release {release} is mislabelled, or from before he had cards")
    own = [m.group(1) for n in manifest["files"] if (m := re.fullmatch(r"skills/([a-z0-9-]+)/SKILL\.md", n))]
    return sorted([*own, HANDBOOK_CARD])


def _relist(text: str, where: str, key: str, times: int, old: list[str], new: list[str]) -> str:
    """Replace every list of his cards under ``key``, keeping the file's own order; a new card goes in before the
    handbook's, so moving the pin there and back gives the same bytes."""
    done = 0

    def swap(match):
        nonlocal done
        names = json.loads(match.group(2))
        if set(names) != set(old):   # an enum may hold null, which does not sort
            return match.group(0)                            # some other list under the same key
        done += 1
        kept = [n for n in names if n in new]
        at = kept.index(HANDBOOK_CARD)
        kept[at:at] = [n for n in new if n not in names]
        pad = match.group(1)
        return f'{pad}"{key}": [\n' + ",\n".join(f'{pad}  "{n}"' for n in kept) + f"\n{pad}]"

    out = re.sub(rf'(?m)^( *)"{key}": (\[[^\[\]{{}}]*\])', swap, text)
    if done != times:
        raise Refused(f"{where} lists the pinned release's cards {done} times, not {times}")
    return out


def plan(root: Path, new: str | None = None) -> tuple[str, dict[str, str]]:
    """(the pinned release, {file: new text}). With no ``new`` it only checks that every place agrees with the pin."""
    old = json.loads((root / PERSONA / "pin.json").read_text())["release"]
    new = new or old
    was, now = cards(root, old), cards(root, new)
    texts: dict[str, str] = {}
    for file, form in NAMED:
        text = texts.get(file) or (root / file).read_text()
        if text.count(form.format(old)) != 1:
            raise Refused(f"{file} does not name {old} once as {form.format(old)!r}")
        texts[file] = text.replace(form.format(old), form.format(new))
    texts[RUNTIME] = _relist((root / RUNTIME).read_text(), RUNTIME, "skills", 2, was, now)
    for file in CATALOGUES:
        texts[file] = _relist((root / file).read_text(), file, "enum", 1, was, now)
    return old, texts


def main(argv: list[str]) -> int:
    if len(argv) > 1 or (argv and not re.fullmatch(r"\d+\.\d+\.\d+", argv[0])):
        print(__doc__)
        return 2
    old, texts = plan(ROOT, argv[0] if argv else None)
    if not argv:
        print(f"pinned: {old}; every place agrees")
        return 0
    changed = [f for f, text in texts.items() if (ROOT / f).read_text() != text]
    for file in changed:
        (ROOT / file).write_text(texts[file])
    print(f"pin moved from {old} to {argv[0]} in {len(changed)} files:", *changed, sep="\n  ")
    print("Next: python3 scripts/registers/persona_voice_register.py (writes docs/registers), then tests/mc_persona.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
