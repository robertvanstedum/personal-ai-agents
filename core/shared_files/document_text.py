"""The plain text of a Word, PDF, slide or spreadsheet file the owner already keeps. Reading only.

Build spec: specs/working-files-read-977.md, section 22. Separate from artifacts.py on purpose: that module decides what may be
saved into the store, and refuses any file with a link, a macro or an embedded object. Here a link is ordinary (a resume has
an address in it), nothing is followed, opened or run, and only text leaves. Before this, 274 of 502 of the owner's own
documents could not be read, most because of one web link.

Guarantees: text only, in reading order, tables included; refuses (Unreadable) a file that is not what its name says, is
locked with a password, or unpacks to more than MAX_UNPACKED. Never returns a part of a document as if it were all of it.
"""
from __future__ import annotations

import posixpath
import re
from io import BytesIO
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

from .readable_text import Unreadable

MAX_UNPACKED = 200 * 1024 * 1024
FORMATS = frozenset({".docx", ".pdf", ".pptx", ".xlsx"})
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"     # the same text a second time


def document_text(suffix: str, data: bytes) -> str:
    try:
        if suffix == ".pdf":
            return _pdf(data)
        with ZipFile(BytesIO(data)) as archive:
            if sum(i.file_size for i in archive.infolist()) > MAX_UNPACKED:
                raise Unreadable("too large when unpacked")
            return {".docx": _docx, ".pptx": _pptx, ".xlsx": _xlsx}[suffix](archive)
    except Unreadable:
        raise
    except Exception as exc:            # a damaged file, whatever the library calls it
        raise Unreadable("document could not be read") from exc


def _pdf(data):
    from pypdf import PdfReader
    reader = PdfReader(BytesIO(data), strict=False)
    if reader.is_encrypted and not reader.decrypt(""):      # many PDFs are only locked against printing: no password to read
        raise Unreadable("locked with a password")
    return "\n".join(t for t in ((p.extract_text() or "").strip() for p in reader.pages) if t)


def _xml(archive, name):
    data = archive.read(name)
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:         # no Office file has one; it can unpack without end
        raise Unreadable("document could not be read")
    return ElementTree.fromstring(data)


def _paragraphs(root, ns):
    """Each paragraph's own text. One inside another (a text box) is its own line, once."""
    lines = []

    def own(node, out):
        for child in node:
            if child.tag == FALLBACK:
                continue
            if child.tag == ns + "p":
                line(child)
            elif child.tag == ns + "t":
                out.append(child.text or "")
            elif child.tag == ns + "tab":
                out.append("\t")
            elif child.tag in (ns + "br", ns + "cr"):
                out.append("\n")
            elif child.tag not in (ns + "pPr", ns + "rPr", W + "delText"):
                own(child, out)

    def line(node):
        at, out = len(lines), []
        own(node, out)
        text = "".join(out).strip()
        if text:
            lines.insert(at, text)
    own(root, [])
    return lines


def _docx(archive):
    names = archive.namelist()
    parts = ["word/document.xml", *(n for n in ("word/footnotes.xml", "word/endnotes.xml") if n in names)]
    headers = sorted(n for n in names if re.fullmatch(r"word/header\d*\.xml", n))      # a resume keeps its name there
    seen, out = set(), []
    for name in headers:
        for text in _paragraphs(_xml(archive, name), W):
            if text not in seen:
                seen.add(text)
                out.append(text)
    for name in parts:
        out += _paragraphs(_xml(archive, name), W)
    return "\n".join(out)


def _linked(archive, part):
    """{relationship id: part name} of the parts inside the file that ``part`` points to."""
    folder, name = posixpath.split(part)
    root = _xml(archive, f"{folder}/_rels/{name}.rels")
    return {r.get("Id"): posixpath.normpath(posixpath.join("/" + folder, r.get("Target") or "")).lstrip("/")
            for r in root if r.get("TargetMode") != "External"}


def _pptx(archive):
    links = _linked(archive, "ppt/presentation.xml")
    order = [links[e.get(R)] for e in _xml(archive, "ppt/presentation.xml").iter() if e.tag.endswith("}sldId") and e.get(R) in links]
    out = []
    for n, name in enumerate(order, 1):                       # as shown, not as the files are numbered
        out.append("Slide %d" % n)
        out += _paragraphs(_xml(archive, name), A)
        notes = [p for p in _linked(archive, name).values() if "/notesSlides/" in p] \
            if posixpath.join("ppt/slides/_rels", posixpath.basename(name) + ".rels") in archive.namelist() else []
        for part in notes:
            said = [t for t in _paragraphs(_xml(archive, part), A) if not t.isdigit()]
            if said:
                out += ["Notes:", *said]
    return "\n".join(out)


def _xlsx(archive):
    shared = []
    if "xl/sharedStrings.xml" in archive.namelist():
        shared = ["".join(t.text or "" for t in item.iter(S + "t")) for item in _xml(archive, "xl/sharedStrings.xml")]
    links, out = _linked(archive, "xl/workbook.xml"), []
    for sheet in _xml(archive, "xl/workbook.xml").iter(S + "sheet"):
        if sheet.get(R) not in links or "/worksheets/" not in links[sheet.get(R)]:
            continue
        out.append("Sheet: " + (sheet.get("name") or ""))
        for row in _xml(archive, links[sheet.get(R)]).iter(S + "row"):
            cells = []
            for cell in row.iter(S + "c"):
                value = cell.find(S + "v")
                text = "" if value is None else value.text or ""
                if cell.get("t") == "s" and text:
                    text = shared[int(text)]
                elif cell.get("t") == "inlineStr":
                    text = "".join(t.text or "" for t in cell.iter(S + "t"))
                if text:
                    cells.append("%s=%s" % (cell.get("r") or "", text.replace("\n", " ")))
            if cells:
                out.append("\t".join(cells))
    return "\n".join(out)
