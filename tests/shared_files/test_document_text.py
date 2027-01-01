"""Reading the owner's own documents as text (specs/working-files-read-977.md, section 22). Every file is made up here."""
import io
import zipfile

import pytest

from core.shared_files.artifacts import scan
from core.shared_files.document_text import document_text
from core.shared_files.readable_text import Unreadable

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'
A = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:p="p" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
REL = '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">%s</Relationships>'


def packed(**parts):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, text in parts["parts"].items():
            z.writestr(name, text)
    return out.getvalue()


def word(body, **more):
    return packed(parts={"[Content_Types].xml": "<Types/>", "word/document.xml": f"<w:document {W}><w:body>{body}</w:body></w:document>", **more})


def p(text):
    return f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>"


def test_a_resume_with_a_link_opens_while_saving_one_is_still_refused():
    data = word(p("Made-up Person"), **{"word/_rels/document.xml.rels": REL % '<Relationship Id="r1" Type="hyperlink" Target="https://example.test/me" TargetMode="External"/>'})
    assert document_text(".docx", data) == "Made-up Person"
    with pytest.raises(ValueError):
        scan(data, "docx")


def test_tables_headers_and_text_boxes_are_read_once_and_in_order():
    box = f"<w:p><w:r><mc:AlternateContent><mc:Choice>{p('in a box')}</mc:Choice><mc:Fallback>{p('in a box')}</mc:Fallback></mc:AlternateContent></w:r><w:r><w:t>around</w:t></w:r></w:p>"
    body = p("first") + f"<w:tbl><w:tr><w:tc>{p('cell one')}</w:tc><w:tc>{p('cell two')}</w:tc></w:tr></w:tbl>" + box + "<w:p><w:r><w:t>a</w:t><w:tab/><w:t>b</w:t></w:r><w:del><w:r><w:delText>gone</w:delText></w:r></w:del></w:p>"
    header = f"<w:hdr {W}>{p('Name at the top')}</w:hdr>"
    text = document_text(".docx", word(body, **{"word/header1.xml": header, "word/header2.xml": header}))
    assert text == "Name at the top\nfirst\ncell one\ncell two\naround\nin a box\na\tb"


def test_slides_come_in_the_order_shown_with_their_notes():
    slide = lambda text: f"<p:sld {A}><a:p><a:r><a:t>{text}</a:t></a:r></a:p></p:sld>"
    data = packed(parts={
        "ppt/presentation.xml": f'<p:presentation {A}><p:sldIdLst><p:sldId r:id="r2"/><p:sldId r:id="r1"/></p:sldIdLst></p:presentation>',
        "ppt/_rels/presentation.xml.rels": REL % '<Relationship Id="r1" Target="slides/slide1.xml"/><Relationship Id="r2" Target="slides/slide2.xml"/>',
        "ppt/slides/slide1.xml": slide("shown second"), "ppt/slides/slide2.xml": slide("shown first"),
        "ppt/slides/_rels/slide1.xml.rels": REL % '<Relationship Id="n" Target="../notesSlides/notesSlide1.xml"/><Relationship Id="w" Target="https://example.test" TargetMode="External"/>',
        "ppt/notesSlides/notesSlide1.xml": slide("say this")})
    assert document_text(".pptx", data) == "Slide 1\nshown first\nSlide 2\nshown second\nNotes:\nsay this"


def test_every_sheet_is_read_with_its_cells_named():
    s = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
    data = packed(parts={
        "xl/workbook.xml": f'<workbook {s}><sheets><sheet name="Plan" r:id="r1"/><sheet name="Two" r:id="r2"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels": REL % '<Relationship Id="r1" Target="worksheets/sheet1.xml"/><Relationship Id="r2" Target="/xl/worksheets/sheet2.xml"/>',
        "xl/sharedStrings.xml": f"<sst {s}><si><t>Role</t></si></sst>",
        "xl/worksheets/sheet1.xml": f'<worksheet {s}><sheetData><row><c r="A1" t="s"><v>0</v></c><c r="C1"><v>42</v></c></row></sheetData></worksheet>',
        "xl/worksheets/sheet2.xml": f'<worksheet {s}><sheetData><row><c r="B2" t="inlineStr"><is><t>here</t></is></c></row></sheetData></worksheet>'})
    assert document_text(".xlsx", data) == "Sheet: Plan\nA1=Role\tC1=42\nSheet: Two\nB2=here"


def test_a_damaged_a_growing_and_an_endless_file_are_refused(monkeypatch):
    for suffix in (".docx", ".pdf", ".pptx", ".xlsx"):
        with pytest.raises(Unreadable):
            document_text(suffix, b"not that")
    with pytest.raises(Unreadable):
        document_text(".docx", packed(parts={"word/document.xml": '<!DOCTYPE x [<!ENTITY a "b">]><x>&a;</x>'}))
    monkeypatch.setattr("core.shared_files.document_text.MAX_UNPACKED", 10)
    with pytest.raises(Unreadable):
        document_text(".docx", word(p("made up")))
