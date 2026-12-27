"""Safe Markdown for the Shop floor thread (MC's replies and Robert's notes).

The stored text stays the original Markdown; this renders it at display time,
on the server, so the page needs no client-side Markdown library and its CSP
stays strict. Two layers:

1. markdown-it-py, CommonMark (linear on pathological input; the #261 review
   measured Python-Markdown at 17.5 s for 2,000 backticks), with raw HTML off
   (``<script>`` is text, not a tag), tables and strikethrough on, linkify
   off, and single newlines kept as line breaks.
2. nh3 (ammonia), an allow-list sanitiser: only the tags below survive; a link
   keeps its href only when it is an absolute http, https or mailto URL
   (plus the exact read-only pages the platform links to: a Board note, Master Craftsman's chat, Chief of Staff's page,
   or a conversation's read-only agent report;
   other relative, protocol-relative and backslash URLs are dropped), and gets
   rel="noopener noreferrer" and target="_blank"; no images, no style, no
   event handlers, no classes.

Rendering is cached per message text, so the floor's polling never re-renders
a note it has already rendered.
"""
from __future__ import annotations

import functools
import re

import nh3
from markdown_it import MarkdownIt
from markdown_it.token import Token

TAGS = {"p", "br", "strong", "em", "s", "del", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li",
        "code", "pre", "blockquote", "hr", "a", "table", "thead", "tbody", "tr", "th", "td"}
ATTRIBUTES = {"a": {"href", "title"}, "ol": {"start"}, "th": {"style"}, "td": {"style"}}
URL_SCHEMES = {"http", "https", "mailto"}
MAX_CHARS = 16_000          # rendered length; the stored text is never cut (#261 review, finding 1)
_SAFE_HREF = re.compile(r"^(https?://[^\s/\\]|mailto:[^\s])", re.IGNORECASE)
# Only a read-only UI destination emitted by Board receipts, never an API or redirect.
_BOARD_NOTE_HREF = re.compile(r"/guild-next/guild/board\?note=[1-9][0-9]{0,18}\Z")
# The other read-only pages the platform's own text links to (the owner's waiting view: "Master Craftsman's chat
# /guild-next/guild/build?c=…", "Chief of Staff's chat /app/cos"), so a [words](path) to them is a link here as in Chief
# of Staff's replies (core/founders_ui/static/message-text.js keeps the same list: the partners are twins). Exact pages
# and the exact read-only report endpoint only, never an action (#261 review, finding 2).
_SITE_PAGE_HREF = re.compile(r"(?:/guild-next/guild/build(?:\?c=[A-Za-z0-9._:-]{1,96})?|/app/cos"
                             r"|/guild-next/api/v1/conversations/(?:shop-floor-thread|c-[0-9a-f]{12})/agent-requests/r-[0-9a-f]{20,40}/report)\Z")
_SAFE_ALIGN = re.compile(r"^text-align:(left|right|center)$")

_ANY_LIST = re.compile(r"^\s*([-*+]|\d{1,3}[.)])\s")
_HEADING = re.compile(r"#{1,6}\s")


def _separate_blocks(text: str) -> str:
    """Models often start a heading, quote, table or code fence right under a
    line of text; give it the blank line CommonMark needs (outside code
    fences), and one after a table ends. Linear in the text."""
    out: list[str] = []
    in_fence = False
    prev = ""
    for line in text.split("\n"):
        stripped = line.lstrip()
        fence = stripped.startswith("```") or stripped.startswith("~~~")
        if not in_fence and prev.strip():
            p = prev.lstrip()
            if ((fence and not (p.startswith("```") or p.startswith("~~~")))
                    or (_ANY_LIST.match(line) and not _ANY_LIST.match(prev) and not prev.startswith(" "))
                    or _HEADING.match(stripped)
                    or (stripped.startswith(">") and not p.startswith(">"))
                    or (stripped.startswith("|") and not p.startswith("|"))
                    or (stripped and not stripped.startswith("|") and p.startswith("|"))):
                out.append("")
        if fence:
            in_fence = not in_fence
        out.append(line)
        prev = line
    return "\n".join(out)


_MD = (MarkdownIt("commonmark", {"html": False, "breaks": True, "linkify": False, "typographer": False})
       .enable("table").enable("strikethrough"))

# A bare http(s) address in a reply is a link (Robert, 11 Nov: he could not click the job links an agent sent). markdown-it's
# own linkify needs linkify-it-py, which the image lacks; this core rule only splits plain text tokens, so code spans,
# fenced code and existing Markdown links are never touched, and the href still passes the nh3 allow-list below.
_BARE_URL = re.compile(r"https?://[^\s<>\"'`]+", re.IGNORECASE)


def _trim_url(url: str) -> str:
    """Sentence punctuation after an address is not part of it; a closing bracket is, when the address opened one."""
    while url:
        last = url[-1]
        if last in ".,;:!?'\"*_" or (last == ")" and url.count("(") < url.count(")")) \
                or (last == "]" and url.count("[") < url.count("]")):
            url = url[:-1]
            continue
        break
    return url


def _bare_links(state) -> None:
    for block in state.tokens:
        if block.type != "inline" or not block.children:
            continue
        out = []
        depth = 0
        for tok in block.children:
            if tok.type == "link_open":
                depth += 1
            elif tok.type == "link_close":
                depth -= 1
            if tok.type != "text" or depth or "://" not in tok.content:
                out.append(tok)
                continue
            text, pos = tok.content, 0
            for match in _BARE_URL.finditer(text):
                url = _trim_url(match.group(0))
                if not _SAFE_HREF.match(url):
                    continue
                if match.start() > pos:
                    before = Token("text", "", 0)
                    before.content = text[pos:match.start()]
                    out.append(before)
                link_open = Token("link_open", "a", 1)
                link_open.attrs = {"href": url}
                label = Token("text", "", 0)
                label.content = url
                out.extend([link_open, label, Token("link_close", "a", -1)])
                pos = match.start() + len(url)
            if pos == 0:
                out.append(tok)
            elif pos < len(text):
                rest = Token("text", "", 0)
                rest.content = text[pos:]
                out.append(rest)
        block.children = out


_MD.core.ruler.push("bare_links", _bare_links)


def _attribute_filter(tag: str, attr: str, value: str):
    if tag == "a" and attr == "href":
        return (value if _SAFE_HREF.match(value.strip()) or _BOARD_NOTE_HREF.fullmatch(value)
                or _SITE_PAGE_HREF.fullmatch(value) else None)
    if tag in ("th", "td") and attr == "style":
        return value if _SAFE_ALIGN.match(value.replace(" ", "")) else None
    return value


# A short answer with its detail folded underneath (Robert, 26 Oct: "a short reply, but I like it has the detail …
# hidden and expandable … without interrupting the conversational flow"). A line that is exactly "Details" (optionally
# bold, optionally with a colon), outside code blocks, starts the fold. The <details> wrapper is written HERE, never by
# the model (raw HTML stays off), so the allow-list below admits details/summary only as this code produces them.
_FOLD = re.compile(r"^\s*(?:\*\*)?Details(?:\*\*)?:?\s*$", re.IGNORECASE)
_FENCE = re.compile(r"^\s*(```|~~~)")
# A model sometimes writes the tags itself. Raw HTML is off, so Robert saw "</details>" as text (7 Nov). Those lines become
# the same fold; nothing the model wrote reaches the page as a tag.
_MODEL_DETAILS_OPEN = re.compile(r"^\s*<details(?:\s[^>]*)?>\s*(?:<summary(?:\s[^>]*)?>.*?</summary>\s*)?$", re.IGNORECASE)
_MODEL_DETAILS_LINE = re.compile(r"^\s*(?:<summary(?:\s[^>]*)?>.*?</summary>|</details>)\s*$", re.IGNORECASE)
# MC's correction capture, folded as the Guildhall folds it. Only a complete fence; the stored text keeps it for the judgment store.
_LEARNING = re.compile(r"^```capture[^\S\r\n]*\r?\n[\s\S]*?^```[^\S\r\n]*$(?:\r?\n(?:\r?\n)?(?:Captured \d+ correction pairs?|\+1 defect noted)(?:[ .,;]*\+1 defect noted)?[.!]?[^\S\r\n]*$)?", re.MULTILINE)


def without_learning(source: str) -> str:
    """MC's text without his correction notes and their count lines, for a place that is not his own page."""
    return re.sub(r"\n{3,}", "\n\n", _LEARNING.sub("", source)).strip() if _LEARNING.search(source) else source


def _unwrap_model_details(source: str) -> str:
    """The model's own details tags as our fold line. Only with an opening and a closing tag on lines of their own, outside code."""
    fenced, opened, closed = False, False, False
    out = []
    for line in source.split("\n"):
        if _FENCE.match(line):
            fenced = not fenced
        elif not fenced and not opened and _MODEL_DETAILS_OPEN.match(line):
            opened = True
            out.append("Details")
            continue
        elif not fenced and opened and _MODEL_DETAILS_LINE.match(line):
            closed = closed or line.strip().lower() == "</details>"
            continue
        out.append(line)
    return "\n".join(out) if opened and closed else source


def _split_fold(source: str):
    """(answer, detail) at the first fold line outside a code block, or (source, None)."""
    fenced = False
    source = _unwrap_model_details(source)
    lines = source.split("\n")
    for i, line in enumerate(lines):
        if _FENCE.match(line):
            fenced = not fenced
        elif not fenced and _FOLD.match(line):
            head, tail = "\n".join(lines[:i]).strip(), "\n".join(lines[i + 1:]).strip()
            return (head, tail) if head and tail else (source, None)
    return source, None


@functools.lru_cache(maxsize=2048)
def render_markdown(text: str) -> str:
    """Sanitised HTML for one note's Markdown (never raises; escaped text on error)."""
    source = text or ""
    cut = max(0, len(source) - MAX_CHARS)
    source = source[:MAX_CHARS]
    try:
        notes = [m.group(0) for m in _LEARNING.finditer(source)]
        head, detail = _split_fold(_LEARNING.sub("", source).strip() if notes else source)
        html = _MD.render(_separate_blocks(head))
        if detail is not None:
            html += ('<details class="mc-detail"><summary>Details</summary>'
                     + _MD.render(_separate_blocks(detail)) + "</details>")
        for note in notes:
            html += ('<details class="mc-detail"><summary>Learning note</summary>'
                     + _MD.render(_separate_blocks(note)) + "</details>")
    except Exception:
        html = "<p>" + nh3.clean_text(source) + "</p>"
    if cut:
        html += f"<p><em>… ({cut:,} more characters not shown)</em></p>"
    return nh3.clean(html.strip(), tags=TAGS | {"details", "summary"}, attributes={**ATTRIBUTES, "details": {"class"}},
                     url_schemes=URL_SCHEMES,
                     link_rel="noopener noreferrer", set_tag_attribute_values={"a": {"target": "_blank"}},
                     attribute_filter=_attribute_filter, strip_comments=True)


def with_html(notes):
    """Add ``html`` (rendered, sanitised) to each note dict; the text is kept.
    An attachment-only note is shown with no words: the stored marker is not owner text (#335)."""
    from .stores import ATTACHMENT_ONLY
    for n in notes or ():
        if isinstance(n, dict) and isinstance(n.get("text"), str):
            if n["text"] == ATTACHMENT_ONLY:
                n["text"] = ""
                n["html"] = ""
                n["attachment_only"] = True
            else:
                n["html"] = render_markdown(n["text"])
    return notes


def _numbered(rule_name: str):
    default = _MD.renderer.rules[rule_name]

    def rule(tokens, idx, options, env):
        out = default(tokens, idx, options, env)
        blk = tokens[idx].attrGet("data-block")
        return out.replace("<pre", f'<pre data-block="{int(blk)}"', 1) if blk is not None else out
    _MD.renderer.rules[rule_name] = rule


for _name in ("fence", "code_block"):          # a code block keeps its number too (markdown-it drops token attrs on these)
    _numbered(_name)

_BLOCK_OPEN = {"paragraph_open", "heading_open", "bullet_list_open", "ordered_list_open", "blockquote_open", "table_open", "hr"}
_BLOCK_ATTRS = {t: {"data-block"} for t in ("p", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "blockquote", "table", "hr", "pre")}


def render_blocks(text: str) -> tuple[str, int]:
    """(sanitised HTML, number of top-level blocks) for a topic document: each top-level block carries ``data-block="<n>"`` so a
    comment can point at it ("paragraph 3"). The same sanitiser and allow-list as every note; the only attribute added is
    data-block, with a number the server wrote. Not cached (documents are edited as new revisions), not cut at MAX_CHARS."""
    source = text or ""
    try:
        tokens = _MD.parse(_separate_blocks(source), {})
    except Exception:
        return "<p data-block=\"0\">" + nh3.clean_text(source) + "</p>", 1
    n = 0
    for tok in tokens:
        if tok.level == 0 and (tok.type in _BLOCK_OPEN or tok.type in ("fence", "code_block")):
            tok.attrSet("data-block", str(n))
            n += 1
    html = _MD.renderer.render(tokens, _MD.options, {})
    attrs = {**ATTRIBUTES, **{k: ATTRIBUTES.get(k, set()) | v for k, v in _BLOCK_ATTRS.items()}}
    clean = nh3.clean(html.strip(), tags=TAGS, attributes=attrs, url_schemes=URL_SCHEMES, link_rel="noopener noreferrer",
                      set_tag_attribute_values={"a": {"target": "_blank"}}, attribute_filter=_attribute_filter, strip_comments=True)
    return clean, n


__all__ = ["render_markdown", "render_blocks", "with_html", "MAX_CHARS"]


def render_document(text: str, resolve_link=None) -> str:
    """Render a bounded repository document in full, using the note sanitizer."""
    source = text or ""
    def document_attribute(tag, attr, value):
        if tag == "a" and attr == "href" and not _SAFE_HREF.match(value):
            return resolve_link(value) if resolve_link else None
        return _attribute_filter(tag, attr, value)
    html = _MD.render(source)
    return nh3.clean(html, tags=TAGS, attributes=ATTRIBUTES, url_schemes=URL_SCHEMES,
                     link_rel="noopener noreferrer", set_tag_attribute_values={"a": {"target": "_blank"}},
                     attribute_filter=document_attribute, strip_comments=True)
