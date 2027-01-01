"""Scrub secret-shaped values and refuse forbidden payloads before persistence."""
from __future__ import annotations

import re

SECRET_PATTERNS = (
    re.compile(r"(?i)\b(api[_-]?key|secret|token|password|passwd|cookie)\b\s*[:=]\s*\S+"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-+/=]{8,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bsk-[A-Za-z0-9]{16,}\b"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)\bSECRET-[A-Z0-9._\-]{4,}\b"),
)

SHARE_URL = re.compile(
    r"https?://[^\s\"']+(?:share|transcript)[^\s\"']*",
    re.IGNORECASE,
)

FORBIDDEN_KEYS = frozenset({
    "tool_input", "tool_result", "tool_use", "reasoning", "thinking",
    "thinking_trace", "binary", "binary_payload", "share_link", "share_url",
})


def contains_secret(text: str) -> bool:
    return any(p.search(text) for p in SECRET_PATTERNS)


def scrub_text(text: str) -> tuple[str, int]:
    count = 0
    out = text
    for pattern in SECRET_PATTERNS:
        out, n = pattern.subn("[redacted]", out)
        count += n
    out, n = SHARE_URL.subn("[share-url-omitted]", out)
    count += n
    return out, count


def walk_forbidden(value, path: str = "") -> list[str]:
    hits = []
    if isinstance(value, dict):
        for key, child in value.items():
            here = f"{path}.{key}" if path else str(key)
            if str(key) in FORBIDDEN_KEYS and child not in (None, "", [], {}):
                hits.append(here)
            hits.extend(walk_forbidden(child, here))
    elif isinstance(value, list):
        for i, child in enumerate(value):
            hits.extend(walk_forbidden(child, f"{path}[{i}]"))
    elif isinstance(value, str):
        if contains_secret(value) or SHARE_URL.search(value):
            hits.append(path or "text")
        if "\x00" in value:
            hits.append(path or "text")
    elif isinstance(value, (bytes, bytearray)):
        hits.append(path or "binary")
    return hits


def scrub_tree(value):
    """Return a copy with secret-shaped strings replaced. Counts redactions."""
    count = 0
    if isinstance(value, dict):
        out = {}
        for key, child in value.items():
            if str(key) in FORBIDDEN_KEYS:
                count += 1
                continue
            scrubbed, n = scrub_tree(child)
            out[key] = scrubbed
            count += n
        return out, count
    if isinstance(value, list):
        out = []
        for child in value:
            scrubbed, n = scrub_tree(child)
            out.append(scrubbed)
            count += n
        return out, count
    if isinstance(value, str):
        text, n = scrub_text(value)
        return text, n
    if isinstance(value, (bytes, bytearray)):
        return None, 1
    return value, 0
