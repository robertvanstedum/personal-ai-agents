"""PDF scan accepts ordinary metadata and refuses live actions."""
from io import BytesIO

import pytest
from pypdf import PdfWriter
from pypdf.generic import RectangleObject

from core.shared_files.artifacts import generate, scan


def test_reportlab_pdf_still_accepted():
    scan(generate("pdf", "Independent readable page."), "pdf")


def test_xmp_namespace_urls_are_metadata_not_references():
    payload = generate("pdf", "Hello") + b"\n% http://ns.adobe.com/xap/1.0/\n% https://purl.org/dc/elements/1.1/\n"
    scan(payload, "pdf")


def test_javascript_and_launch_still_rejected():
    with pytest.raises(ValueError, match="Active content"):
        scan(b"%PDF-1.4\n/JavaScript\n", "pdf")
    with pytest.raises(ValueError, match="Active content"):
        scan(b"%PDF-1.4\n/Launch\n", "pdf")


def test_uri_annotation_is_an_external_reference():
    writer = PdfWriter()
    writer.add_blank_page(width=72, height=72)
    writer.add_uri(0, "https://example.invalid/apply", RectangleObject((0, 0, 72, 72)))
    buf = BytesIO()
    writer.write(buf)
    with pytest.raises(ValueError, match="External reference"):
        scan(buf.getvalue(), "pdf")


def test_missing_header_is_malformed():
    with pytest.raises(ValueError, match="Malformed"):
        scan(b"not a pdf http://example.com", "pdf")
