#!/usr/bin/env python3
"""Render the baseline's rules and routing for Grafana Cloud (WS3 Wave 2). Standard library only; never prints a value.

    render.py rules   SRC DST   the Prometheus-format rule file with the Mimir namespace line the hosted ruler needs
    render.py routing SRC DST   alertmanager.yml with its @@NAME@@ placeholders filled from the environment

Each secret must match its fixed shape (a Telegram bot token; a healthchecks.io ping URL) before it is written, so a
wrong or hostile value can never change the YAML around it. DST is written 0600. Errors name the field, not the value.
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

NAMESPACE = "minimoi-baseline"
SHAPES = {
    "OPS_TELEGRAM_BOT_TOKEN": re.compile(r"^[0-9]{5,15}:[A-Za-z0-9_-]{30,64}$"),
    "GRAFANA_DEADMAN_URL": re.compile(r"^https://hc-ping\.com/[A-Za-z0-9_-]{1,64}(/[A-Za-z0-9_-]{1,64})?$"),
}
_PLACEHOLDER = re.compile(r"@@([A-Z_]+)@@")


class RenderError(ValueError):
    pass


def rules(text: str) -> str:
    if not text.lstrip("\n").split("\n", 1)[0].strip().startswith(("#", "groups:")) or "\ngroups:" not in "\n" + text:
        raise RenderError("rules: not a Prometheus rule file")
    return f"namespace: {NAMESPACE}\n{text}"


def routing(text: str, env) -> str:
    def fill(match):
        name = match.group(1)
        if name not in SHAPES:
            raise RenderError(f"routing: unknown placeholder {name}")
        value = (env.get(name) or "").strip()
        if not SHAPES[name].match(value):
            raise RenderError(f"routing: {name} is missing or not the expected shape")
        return value

    return _PLACEHOLDER.sub(fill, text)


def write_private(path: str | Path, text: str) -> None:
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)


def main(argv=None, env=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    env = os.environ if env is None else env
    if len(argv) != 3 or argv[0] not in ("rules", "routing"):
        print("usage: render.py rules|routing SRC DST", file=sys.stderr)
        return 2
    kind, src, dst = argv
    try:
        text = Path(src).read_text("utf-8")
        write_private(dst, rules(text) if kind == "rules" else routing(text, env))
    except (OSError, RenderError) as exc:
        print(f"render: {exc if isinstance(exc, RenderError) else type(exc).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
