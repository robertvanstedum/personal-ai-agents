"""A document as text a partner can read: an HTML page without its code and pictures, and any text in bounded parts.

Issue 1062; build spec specs/planning-read-documents-2026-12-30.md. Standard library only. Used by the filed Planning
read (services/partnership_tasks/planning_studio.py) and by the working files (working_view.py), so a page reads the
same through either. Opens no file and no address: it is given text and returns text.
"""
from __future__ import annotations

import json
import re
from html.parser import HTMLParser

PART_CHARS = 12_000     # the same piece the working files give in one call (working_view.OPEN_CHARS)
PART_BYTES = 40_000     # as sent, so non-Latin text and escaped characters also stay well under the 64 KB reply cap
UNNAMED = "no description given"

_BLOCKS = frozenset("""address article aside blockquote body button dd details dialog div dl dt fieldset figcaption figure
    footer form header hgroup html legend main menu nav ol option p pre search section select summary ul""".split())
_HEADINGS = {f"h{n}": n for n in range(1, 7)}
_DROPPED = frozenset({"script", "style", "template"})
_EMBEDS = frozenset({"canvas", "object", "embed", "iframe", "video", "audio"})
# The tags that end an unclosed <svg> in a browser (HTML standard, "foreign content"), so a page is not lost after one.
_ENDS_SVG = frozenset("""b big blockquote body br center code dd div dl dt em embed h1 h2 h3 h4 h5 h6 head hr i img li
    listing menu meta nobr ol p pre ruby s small span strong strike sub sup table tt u ul var""".split())
_BREAK = "\x00"
_DATA = re.compile(r"(?<![\w-])data:(?:[\w.+-]+/[\w.+-]+(?:;[^,\s\"'<>]*)?|;base64),[^\s\"'<>)]*", re.I)


class Unreadable(ValueError):
    """The page could not be read as HTML."""


class _Omitted:
    """One picture left out. Its name can come later, from the caption of its figure."""

    def __init__(self, name):
        self.name = name

    def __str__(self):
        return f"[diagram omitted: {self.name or UNNAMED}]"


def _squash(text):
    return re.sub(r"[^\S\x00]+", " ", text).strip(" ")


class _Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out = []               # (kind, prefix, fragments): kind is "block", "item", "row" or "pre"
        self.now, self.prefix, self.kind = [], "", "block"
        self.omitted = []
        self.dropped = 0            # inside <script>, <style> or <template>
        self.svg = self.foreign = 0
        self.svg_title = None       # collects the <title> of the open <svg>
        self.lists, self.pre = [], 0
        self.tables, self.row, self.cell, self.header, self.rows = 0, None, None, False, 0
        self.links, self.figures = [], []

    # -- writing ------------------------------------------------------------------------------------------------
    def _write(self, piece):
        (self.now if self.cell is None else self.cell).append(piece)

    def _end_block(self, reset=False):
        """End the paragraph being written. An empty one keeps its mark for what follows (<li><p>), unless ``reset``."""
        if self.cell is not None:
            self.cell.append(_BREAK)
            return
        if any(str(piece).strip() for piece in self.now):
            self.out.append(("pre" if self.pre else self.kind, self.prefix, self.now))
            reset = True
        self.now = []
        if reset:
            self.prefix, self.kind = "", "block"

    def _end_cell(self):
        if self.cell is not None:
            self.row.append(self.cell)
            self.cell = None

    def _end_row(self):
        self._end_cell()
        if self.row:
            self.out.append(("row", self.header and self.rows == 0, self.row))
            self.rows += 1
        self.row, self.header = None, False

    def _omit(self, name):
        picture = _Omitted(_squash(_DATA.sub("", name or "").replace(_BREAK, " "))[:300])
        self.omitted.append(picture)
        if self.figures:
            self.figures[-1]["pictures"].append(picture)
        self._write(" ")
        self._write(picture)
        self._write(" ")

    # -- reading ------------------------------------------------------------------------------------------------
    def handle_starttag(self, tag, attrs):
        if self.svg:
            if tag == "svg":
                self.svg += 1
            elif tag == "foreignobject":
                self.foreign += 1
            elif tag == "title" and self.svg == 1 and not self.svg_title:
                self.svg_title = []
            if self.foreign or tag not in _ENDS_SVG:
                return
            self._end_svg()
        if tag in _DROPPED:
            self.dropped += 1
        if self.dropped:
            return
        a = {k: v or "" for k, v in reversed(attrs)}
        named = a.get("aria-label") or a.get("title") or ""
        if tag == "svg":
            self.svg, self.foreign, self.svg_title, self.svg_name = 1, 0, None, named
        elif tag == "img":
            self._omit(a.get("alt") or named)
        elif tag in _EMBEDS:
            self._omit(named)
        elif tag == "br":
            self._write("\n" if self.pre else _BREAK)
        elif tag == "hr":
            self._end_block()
            if self.cell is None:
                self.out.append(("block", "", ["---"]))
        elif tag in _HEADINGS:
            self._end_block()
            self.prefix = "#" * _HEADINGS[tag] + " "
        elif tag == "title":
            self._end_block()
            self.prefix = "Title: "
        elif tag == "li":
            self._end_block()
            if self.lists and self.lists[-1] is not None:
                self.lists[-1] += 1
                mark = f"{self.lists[-1]}. "
            else:
                mark = "- "
            if self.cell is None:
                self.prefix, self.kind = "  " * max(len(self.lists) - 1, 0) + mark, "item"
            else:
                self.cell.append(mark)
        elif tag == "table":
            self._end_block()
            self.tables += 1
            if self.tables == 1:
                self.row, self.rows, self.header = None, 0, False
        elif tag == "tr" and self.tables == 1:
            self._end_row()
            self._end_block()
            self.row = []
        elif tag in ("td", "th") and self.tables == 1:
            self._end_cell()
            if self.row is None:
                self._end_block()
                self.row = []
            self.header = tag == "th" and (self.header or not self.row)
            self.cell = []
        elif tag in ("tr", "td", "th", "caption"):
            self._end_block()               # a table inside a cell is told in that cell, and a caption is a paragraph
        elif tag == "a":
            if self.links:
                self.handle_endtag("a")     # a link cannot hold another: the first was never closed
            self.links.append((a.get("href", "").strip(), len(self.now if self.cell is None else self.cell)))
        elif tag in _BLOCKS:
            self._end_block()
            if tag in ("ul", "ol", "menu"):
                self.lists.append(0 if tag == "ol" else None)
            elif tag == "pre":
                self.pre += 1
            elif tag == "figure":
                self.figures.append({"pictures": [], "caption": [], "open": False, "label": named})
            elif tag == "figcaption" and self.figures:
                self.figures[-1]["open"] = True

    def _end_svg(self):
        name = self.svg_name or "".join(self.svg_title or ())
        self.svg = self.foreign = 0
        self._omit(name)

    def handle_endtag(self, tag):
        if self.svg:
            if tag == "svg":
                self.svg -= 1
                if not self.svg:
                    self._end_svg()
            elif tag == "foreignobject" and self.foreign:
                self.foreign -= 1
            elif tag == "title" and isinstance(self.svg_title, list):
                self.svg_title = "".join(self.svg_title)
            return
        if tag in _DROPPED:
            self.dropped = max(self.dropped - 1, 0)
            return
        if self.dropped:
            return
        if tag == "a" and self.links:
            href, start = self.links.pop()
            told = _squash("".join(map(str, (self.now if self.cell is None else self.cell)[start:])))
            if href and href != told and not re.match(r"(?:data|javascript|blob):", href, re.I):
                self._write(f" ({href[:500]})")
        elif tag == "table" and self.tables:
            self.tables -= 1
            if self.tables:
                self._end_block()
            else:
                self._end_row()
        elif tag == "tr" and self.tables == 1:
            self._end_row()
        elif tag in ("td", "th") and self.tables == 1:
            self._end_cell()
        elif tag == "figcaption" and self.figures:
            self.figures[-1]["open"] = False
            self._end_block(reset=True)
        elif tag == "figure" and self.figures:
            self._name_from_caption()
            self.figures.pop()
            self._end_block()
        elif tag in _BLOCKS or tag in _HEADINGS or tag in ("li", "title", "caption", "tr", "td", "th"):
            self._end_block(reset=tag != "p" and tag != "div")
            if tag in ("ul", "ol", "menu") and self.lists:
                self.lists.pop()
            elif tag == "pre":
                self.pre = max(self.pre - 1, 0)

    def _name_from_caption(self):
        figure = self.figures[-1]
        caption = (_squash("".join(figure["caption"])) or _squash(figure["label"]))[:300]
        for picture in figure["pictures"]:
            picture.name = picture.name or caption

    def handle_data(self, data):
        if self.svg:
            if isinstance(self.svg_title, list):
                self.svg_title.append(data)
            return
        if self.dropped:
            return
        data = data.replace(_BREAK, "")
        if self.figures and self.figures[-1]["open"]:
            self.figures[-1]["caption"].append(data)
        self._write(data)

    # -- the text -----------------------------------------------------------------------------------------------
    def finish(self):
        if self.svg:
            self._end_svg()
        if self.links:
            self.handle_endtag("a")
        for _ in range(len(self.figures)):
            self._name_from_caption()
            self.figures.pop()
        self._end_row()
        self._end_block()
        said, last = [], None
        for kind, prefix, held in self.out:
            if kind == "row":
                cells = [re.sub(r"(?: ?\x00 ?)+", " / ", _squash("".join(map(str, cell)).strip("\x00 \n\t\r")))
                         .replace("|", "\\|") for cell in held]
                if not any(cells):
                    continue
                text = "| " + " | ".join(cells) + " |"
                if prefix:                  # the first row holds the headings
                    text += "\n|" + " --- |" * len(cells)
            elif kind == "pre":
                text = "".join(map(str, held)).replace(_BREAK, "\n").strip("\n")
            else:
                text = re.sub(r" ?\x00 ?", "\n", _squash("".join(map(str, held)))).strip()
            if not text.strip():
                continue
            if kind != "row":
                text = prefix + text
            if said:
                said.append("\n" if kind == last and kind in ("item", "row") else "\n\n")
            said.append(text)
            last = kind
        return _DATA.sub("[embedded data omitted]", "".join(said))


def html_text(source: str) -> tuple[str, int]:
    """(the page's readable text, how many pictures and diagrams were left out).

    Keeps headings, paragraphs, lists, tables and links with their address. Drops scripts, styles, drawings and every
    ``data:`` payload; each picture or drawing leaves its name in the text, from its description or its caption.
    Broken HTML is read as far as it goes. Raises Unreadable if the parser cannot read it at all.
    """
    for attempt in (source, source.replace("<![", "&lt;![")):   # the parser stops at an unknown "<![" section
        page = _Page()
        try:
            page.feed(attempt)
            page.close()
            return page.finish(), len(page.omitted)
        except (AssertionError, ValueError):
            continue
    raise Unreadable("page could not be read")


def html_note(text: str, omitted: int) -> str:
    """What every reply must say about a page's text: that it is an extraction, and what is not in it."""
    note = ("This is text extracted from an HTML page, not the page itself: layout, styles and scripts are left out, and "
            + (f"{omitted} diagrams or images were omitted (each is named in the text where it stood); you have not seen them."
               if omitted != 1 else
               "1 diagram or image was omitted (it is named in the text where it stood); you have not seen it."))
    if not text.strip():
        note += " No readable text was found; the page may draw its content with a script."
    return note


def _sent_bytes(text):
    return len(json.dumps(text, ensure_ascii=False).encode("utf-8", "replace"))


def parts(text: str, chars: int = PART_CHARS, limit: int = PART_BYTES) -> list[str]:
    """The text in pieces that join back to exactly the same text. Each is at most ``chars`` characters and ``limit``
    bytes as sent, and ends after a paragraph where there is one in its second half, else after a line or a word."""
    pieces, at = [], 0
    while at < len(text):
        end = min(at + chars, len(text))
        while (size := _sent_bytes(text[at:end])) > limit and end - at > 1:
            end = at + max(1, min(end - at - 1, (end - at) * limit // size))
        if end < len(text):
            for mark in ("\n\n", "\n", " "):
                cut = text.rfind(mark, at + (end - at) // 2, end)
                if cut >= 0:
                    end = cut + len(mark)
                    break
        pieces.append(text[at:end])
        at = end
    return pieces or [""]
