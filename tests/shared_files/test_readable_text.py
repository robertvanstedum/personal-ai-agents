"""A page as text, and any text in parts (issue 1062). Synthetic pages only."""
import json

import pytest

from core.shared_files.readable_text import PART_BYTES, PART_CHARS, html_note, html_text, parts

PICTURE = "data:image/png;base64," + "iVBORw0KGgo" * 4000


def read(page):
    return html_text(page)[0]


def test_code_drawings_and_payloads_are_dropped_and_the_words_kept():
    text, omitted = html_text(f"""<!doctype html><html><head><title>Harbor plan</title><style>p{{color:red}}</style>
        <script>var hidden = "<p>no</p>";</script></head><body><h1>Harbor</h1><p>First   line
        goes on.<br>Second.</p><img src="{PICTURE}" alt="The pier"><svg aria-label="Tide flow"><text>node</text></svg>
        <template><p>never</p></template><!-- a comment --><p style="background:url({PICTURE})">Last &amp; done.</p>""")
    assert text == ("Title: Harbor plan\n\n# Harbor\n\nFirst line goes on.\nSecond.\n\n"
                    "[diagram omitted: The pier] [diagram omitted: Tide flow]\n\nLast & done.")
    assert omitted == 2


@pytest.mark.parametrize("page, name", [
    ('<figure><img src="a.png" alt="By alt"><figcaption>Caption</figcaption></figure>', "By alt"),
    ('<figure><img src="a.png"><figcaption>Figure 1. The <b>flow</b></figcaption>later words</figure>', "Figure 1. The flow"),
    ('<figure><figcaption>Named first</figcaption><svg><path/></svg></figure>', "Named first"),
    ('<svg><title>From the title</title><text>x</text></svg>', "From the title"),
    ('<svg><title/><g/></svg>', "no description given"),
    ('<img src="a.png">', "no description given"),
    (f'<img alt="{PICTURE}">', "no description given"),
    ('<canvas aria-label="Drawn chart"></canvas>', "Drawn chart"),
])
def test_an_omitted_diagram_is_named_by_its_description_or_caption(page, name):
    text, omitted = html_text(page)
    assert f"[diagram omitted: {name}]" in text and omitted == 1


def test_lists_tables_and_links_stay_readable():
    text = read("""<ul><li><p>One</p></li><li>Two<ol><li>Inner</li><li>Next</li></ol></li></ul>
        <table><caption>Costs</caption><tr><th>Item</th><th>Note</th></tr>
        <tr><td>Pier | dock</td><td><p>a</p><ul><li>b</li></ul></td></tr><tr><td>x<td>y</table>
        <p>See <a href="https://example.test/a">the page</a>, <a href="https://example.test">https://example.test</a>
        and <a href="data:text/plain;base64,AAAA">a file</a>.</p>""")
    assert "- One\n- Two\n  1. Inner\n  2. Next" in text
    assert "Costs\n\n| Item | Note |\n| --- | --- |\n| Pier \\| dock | a / - b |\n| x | y |" in text
    assert "See the page (https://example.test/a), https://example.test and a file." in text


def test_preformatted_text_keeps_its_lines():
    assert read("<p>a</p><pre>one\n  two</pre><p>b</p>") == "a\n\none\n  two\n\nb"


@pytest.mark.parametrize("page", [
    "<h1>Start<p>kept<svg><path><p>kept after an unclosed drawing",
    "<table><tr><td>kept<tr><td>also<p>kept after",
    "</div></table></svg></a>kept<b><i>kept after",
    "<a href='x'>kept<a href='y'>two</a><p>kept after",
    "<![strange[ kept ]><p>kept after",
    "<li>kept</ul></ol><p>kept after",
])
def test_broken_html_is_read_as_far_as_it_goes(page):
    text = read(page)
    assert "kept" in text and "kept after" in text


def test_a_payload_cut_off_in_the_middle_is_not_told():
    assert "iVBOR" not in read('<p>kept</p><img alt="x" src="' + PICTURE) and "kept" in read("<p>kept</p><img src='" + PICTURE)


def test_ordinary_words_that_look_like_a_payload_stay():
    assert read("<p>metadata:a,b and data:alpha,beta and data: 1, 2</p>") == "metadata:a,b and data:alpha,beta and data: 1, 2"


def test_the_note_says_it_is_an_extraction_and_how_many_diagrams_are_missing():
    assert "text extracted" in html_note("x", 5) and "5 diagrams or images were omitted" in html_note("x", 5)
    assert "1 diagram or image was omitted" in html_note("x", 1)
    assert "No readable text" in html_note(" ", 0)


@pytest.mark.parametrize("text", [
    "", "short", "word " * 30_000, "x" * 50_000, ("A paragraph of words. " * 20 + "\n\n") * 300,
    "\U0001f30a" * 30_000, "\u6f6e" * 40_000, "\x01" * 30_000, "line\r\n" * 9_000])
def test_parts_join_back_to_the_same_text_and_none_is_too_large(text):
    pieces = parts(text)
    assert "".join(pieces) == text and pieces
    assert all(len(p) <= PART_CHARS and len(json.dumps(p, ensure_ascii=False).encode()) <= PART_BYTES for p in pieces)


def test_a_part_ends_after_a_paragraph_where_it_can():
    pieces = parts(("A paragraph of words. " * 20 + "\n\n") * 300)
    assert len(pieces) > 5 and all(p.endswith("\n\n") for p in pieces)
