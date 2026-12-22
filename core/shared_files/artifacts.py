"""Generate and reopen only self-produced synthetic Office documents."""
from io import BytesIO
from zipfile import ZipFile, ZIP_DEFLATED
from xml.etree import ElementTree as ET
from docx import Document
from pypdf import PdfReader


NS = {
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "pr": "http://schemas.openxmlformats.org/package/2006/relationships",
    "ct": "http://schemas.openxmlformats.org/package/2006/content-types",
}


def _zip(parts):
    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        for name, body in parts.items():
            archive.writestr(name, body)
    return buffer.getvalue()


def _pptx(text):
    titles = (text, text + " · scope", text + " · close")
    slides = []
    rels = []
    sld_ids = []
    for index, title in enumerate(titles, 1):
        slides.append((
            f"ppt/slides/slide{index}.xml",
            """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
       xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
       xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">
  <p:cSld><p:spTree>
    <p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>
    <p:grpSpPr/>
    <p:sp>
      <p:nvSpPr><p:cNvPr id="2" name="Title"/><p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr>
        <p:nvPr><p:ph type="ctrTitle"/></p:nvPr></p:nvSpPr>
      <p:spPr/>
      <p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:t>%s</a:t></a:r></a:p></p:txBody>
    </p:sp>
  </p:spTree></p:cSld>
  <p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>
</p:sld>""" % _xml(title)))
        rels.append((
            f"ppt/slides/_rels/slide{index}.xml.rels",
            """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout"
                Target="../slideLayouts/slideLayout1.xml"/>
</Relationships>"""))
        sld_ids.append(f'<p:sldId id="{255+index}" r:id="rId{index}"/>')
    presentation = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<p:presentation xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
                xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
                xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">
  <p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId4"/></p:sldMasterIdLst>
  <p:sldIdLst>%s</p:sldIdLst>
  <p:sldSz cx="9144000" cy="5143500"/>
</p:presentation>""" % "".join(sld_ids)
    pres_rels = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide1.xml"/>
  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide2.xml"/>
  <Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide3.xml"/>
  <Relationship Id="rId4" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" Target="slideMasters/slideMaster1.xml"/>
</Relationships>"""
    layout = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<p:sldLayout xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
             xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
             xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" type="title">
  <p:cSld><p:spTree>
    <p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>
    <p:grpSpPr/>
  </p:spTree></p:cSld>
  <p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>
</p:sldLayout>"""
    master = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<p:sldMaster xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
             xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
             xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">
  <p:cSld><p:spTree>
    <p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>
    <p:grpSpPr/>
  </p:spTree></p:cSld>
  <p:clrMap><a:bg1 srgbClr="FFFFFF"/><a:tx1 srgbClr="000000"/><a:bg2 srgbClr="FFFFFF"/>
    <a:tx2 srgbClr="000000"/><a:accent1 srgbClr="000000"/><a:accent2 srgbClr="000000"/>
    <a:accent3 srgbClr="000000"/><a:accent4 srgbClr="000000"/><a:accent5 srgbClr="000000"/>
    <a:accent6 srgbClr="000000"/><a:hlink srgbClr="000000"/><a:folHlink srgbClr="000000"/></p:clrMap>
  <p:sldLayoutIdLst><p:sldLayoutId id="2147483649" r:id="rId1"/></p:sldLayoutIdLst>
</p:sldMaster>"""
    parts = {
        "[Content_Types].xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>
  <Override PartName="/ppt/slideMasters/slideMaster1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideMaster+xml"/>
  <Override PartName="/ppt/slideLayouts/slideLayout1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"/>
  <Override PartName="/ppt/slides/slide1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>
  <Override PartName="/ppt/slides/slide2.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>
  <Override PartName="/ppt/slides/slide3.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>
</Types>""",
        "_rels/.rels": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="ppt/presentation.xml"/>
</Relationships>""",
        "ppt/presentation.xml": presentation,
        "ppt/_rels/presentation.xml.rels": pres_rels,
        "ppt/slideLayouts/slideLayout1.xml": layout,
        "ppt/slideLayouts/_rels/slideLayout1.xml.rels": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" Target="../slideMasters/slideMaster1.xml"/>
</Relationships>""",
        "ppt/slideMasters/slideMaster1.xml": master,
        "ppt/slideMasters/_rels/slideMaster1.xml.rels": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout1.xml"/>
</Relationships>""",
    }
    parts.update(dict(slides + rels))
    return _zip(parts)


def _xlsx(text):
    shared = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="2" uniqueCount="2">
  <si><t>%s</t></si>
  <si><t>=B1+C1</t></si>
</sst>""" % _xml(text)
    sheet = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <sheetData>
    <row r="1">
      <c r="A1" t="s"><v>0</v></c>
      <c r="B1" t="n"><v>42</v></c>
      <c r="C1" t="n"><v>3.5</v></c>
      <c r="D1" t="s"><v>1</v></c>
    </row>
  </sheetData>
</worksheet>"""
    return _zip({
        "[Content_Types].xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
  <Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
  <Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>
</Types>""",
        "_rels/.rels": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
</Relationships>""",
        "xl/workbook.xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets>
</workbook>""",
        "xl/_rels/workbook.xml.rels": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>
</Relationships>""",
        "xl/worksheets/sheet1.xml": sheet,
        "xl/sharedStrings.xml": shared,
    })


def _xml(value):
    return (value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def _pdf_action_name(action):
    if action is None:
        return ""
    if hasattr(action, "get_object"):
        action = action.get_object()
    if not isinstance(action, dict):
        return ""
    return str(action.get("/S") or "")


def _reject_pdf_action(action):
    if action is None:
        return
    pending = [action]
    seen = set()
    while pending:
        item = pending.pop()
        if hasattr(item, "get_object"):
            try:
                item = item.get_object()
            except Exception as error:
                raise ValueError("Malformed document") from error
        marker = id(item)
        if marker in seen:
            continue
        seen.add(marker)
        if isinstance(item, list):
            pending.extend(item)
            continue
        if not isinstance(item, dict):
            continue
        kind = str(item.get("/S") or "")
        if kind in ("/JavaScript", "/Launch", "/SubmitForm", "/ImportData",
                    "/RichMedia", "/Movie", "/Sound", "/GoToE"):
            raise ValueError("Active content rejected")
        if kind in ("/URI", "/GoToR"):
            raise ValueError("External reference rejected")
        nxt = item.get("/Next")
        if nxt is not None:
            pending.append(nxt)


def _scan_pdf(data):
    """Structural PDF gates. Namespace URLs in XMP are not external references."""
    if not data.startswith(b"%PDF"):
        raise ValueError("Malformed document")
    upper = data.upper()
    if b"/JAVASCRIPT" in upper or b"/EMBEDDEDFILE" in upper or b"/LAUNCH" in upper:
        raise ValueError("Active content rejected")
    if b"/JS" in data and b"/JavaScript" in data:
        raise ValueError("Active content rejected")
    try:
        reader = PdfReader(BytesIO(data), strict=False)
    except Exception as error:
        raise ValueError("Malformed document") from error
    if getattr(reader, "is_encrypted", False):
        raise ValueError("Active content rejected")
    try:
        root = reader.root_object
        _reject_pdf_action(root.get("/OpenAction"))
        if "/AA" in root:
            raise ValueError("Active content rejected")
        names = root.get("/Names")
        if names is not None:
            names = names.get_object() if hasattr(names, "get_object") else names
            if isinstance(names, dict) and ("/JavaScript" in names or "/EmbeddedFiles" in names):
                raise ValueError("Active content rejected")
        for page in reader.pages:
            if "/AA" in page:
                raise ValueError("Active content rejected")
            annots = page.get("/Annots")
            if not annots:
                continue
            annots = annots.get_object() if hasattr(annots, "get_object") else annots
            for annot in annots:
                annot = annot.get_object() if hasattr(annot, "get_object") else annot
                if not isinstance(annot, dict):
                    continue
                if "/AA" in annot:
                    raise ValueError("Active content rejected")
                _reject_pdf_action(annot.get("/A"))
                if str(annot.get("/Subtype") or "") == "/Link" and "/URI" in annot:
                    raise ValueError("External reference rejected")
    except ValueError:
        raise
    except Exception as error:
        raise ValueError("Malformed document") from error


def scan(data, extension):
    """Refuse macros, embeddings and external targets. Never execute them."""
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise ValueError("Malformed document")
    if extension == "pdf":
        _scan_pdf(data)
        return
    if extension not in ("pptx", "docx", "xlsx"):
        raise ValueError("Unsupported format")
    try:
        archive = ZipFile(BytesIO(data))
    except Exception as error:
        raise ValueError("Malformed document") from error
    names = [item.replace("\\", "/") for item in archive.namelist()]
    lowered = [name.lower() for name in names]
    if any("vbaproject" in name or "/embeddings/" in name or name.endswith(".bin")
           for name in lowered):
        raise ValueError("Active content rejected")
    types = archive.read("[Content_Types].xml").decode("utf-8", "replace").lower()
    if "macroenabled" in types or "vbaproject" in types:
        raise ValueError("Active content rejected")
    for name in names:
        if name.endswith(".rels"):
            body = archive.read(name).decode("utf-8", "replace")
            if 'TargetMode="External"' in body or "javascript:" in body.lower():
                raise ValueError("External reference rejected")
            if "http://" in body.lower() or "https://" in body.lower():
                if "schemas.openxmlformats.org" not in body.lower():
                    raise ValueError("External reference rejected")


def generate(extension, text):
    if not isinstance(text, str) or not text or "\x00" in text:
        raise ValueError("Incomplete extraction")
    if extension == "pptx":
        data = _pptx(text)
    elif extension == "docx":
        file = Document()
        file.add_heading(text, 0)
        file.add_heading("Background", 1)
        file.add_paragraph("Planning source joined with a private professional source.")
        file.add_heading("Decision", 1)
        file.add_paragraph(text)
        buffer = BytesIO()
        file.save(buffer)
        data = buffer.getvalue()
    elif extension == "xlsx":
        data = _xlsx(text)
    elif extension == "pdf":
        from reportlab.pdfgen.canvas import Canvas

        buffer = BytesIO()
        document = Canvas(buffer)
        document.drawString(36, 740, text)
        document.drawString(36, 720, "Independent readable page. No remote fonts.")
        document.save()
        data = buffer.getvalue()
    else:
        raise ValueError("Unsupported format")
    scan(data, extension)
    return data


def _slide_titles(data):
    archive = ZipFile(BytesIO(data))
    names = sorted(name for name in archive.namelist() if name.startswith("ppt/slides/slide")
                   and name.endswith(".xml") and "/_rels/" not in name)
    titles = []
    for name in names:
        root = ET.fromstring(archive.read(name))
        node = root.find(".//{http://schemas.openxmlformats.org/drawingml/2006/main}t")
        titles.append("" if node is None or node.text is None else node.text)
    return titles


def _sheet(data):
    archive = ZipFile(BytesIO(data))
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    strings = []
    for item in ET.fromstring(archive.read("xl/sharedStrings.xml")):
        node = item.find(f"{ns}t")
        strings.append("" if node is None or node.text is None else node.text)
    root = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
    cells = {}
    for cell in root.findall(".//{http://schemas.openxmlformats.org/spreadsheetml/2006/main}c"):
        ref = cell.get("r")
        kind = cell.get("t")
        formula = cell.find("{http://schemas.openxmlformats.org/spreadsheetml/2006/main}f")
        value = cell.find("{http://schemas.openxmlformats.org/spreadsheetml/2006/main}v")
        if formula is not None:
            raise ValueError("Active content rejected")
        raw = "" if value is None or value.text is None else value.text
        if kind == "s":
            cells[ref] = ("s", strings[int(raw)])
        else:
            cells[ref] = ("n", float(raw) if "." in raw else int(raw))
    return cells


def inspect(extension, data):
    scan(data, extension)
    if extension == "pptx":
        titles = _slide_titles(data)
        return {"reader": "zip-xml", "slides": len(titles), "titles": titles}
    if extension == "docx":
        paragraphs = [p.text for p in Document(BytesIO(data)).paragraphs]
        headings = [p.text for p in Document(BytesIO(data)).paragraphs if p.style.name.startswith("Heading")]
        return {"reader": "python-docx", "paragraphs": paragraphs, "headings": headings}
    if extension == "xlsx":
        cells = _sheet(data)
        return {"reader": "zip-xml", "cells": cells}
    if extension == "pdf":
        pages = [page.extract_text().strip() for page in PdfReader(BytesIO(data)).pages]
        return {"reader": "pypdf", "pages": pages}
    raise ValueError("Unsupported format")


def reopen(extension, data):
    scan(data, extension)
    if extension == "pptx":
        return _slide_titles(data)[0]
    if extension == "docx":
        return Document(BytesIO(data)).paragraphs[0].text
    if extension == "xlsx":
        return _sheet(data)["A1"][1]
    if extension == "pdf":
        return PdfReader(BytesIO(data)).pages[0].extract_text().strip().splitlines()[0]
    raise ValueError("Unsupported format")
