"""CoS's model choice lives in the ••• options beside ＋, as MC's, never loose on the page (Robert, 7 Nov 2026)."""
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VOID = {"input", "br", "img", "link", "meta", "hr"}


class Finder(HTMLParser):
    def __init__(self):
        super().__init__()
        self.stack, self.found = [], None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get("id") == "cos-route-control":
            self.found = (tag, attrs, [a for a in self.stack if a is not None])
        if tag not in VOID:
            self.stack.append("data-cos-options" if "data-cos-options" in attrs else None)

    def handle_endtag(self, tag):
        if tag not in VOID and self.stack:
            self.stack.pop()


def test_the_model_line_is_the_shared_menus_inside_the_options():
    """#661: Voice and Model are the shared partner menu (founders_ui), placed inside CoS's ••• as in MC's."""
    template = (ROOT / "domains/cos/templates/cos_ui.html").read_text(encoding="utf-8")
    body = template[template.index("data-cos-options"):template.index("</details>", template.index("data-cos-options"))]
    assert 'partner_menu("cos", dictate=dictate_btn, private=private_btn)' in body
    assert 'id="cos-route-control"' not in template and "cos-route-picker.js" not in template
    partial = (ROOT / "core/founders_ui/templates/_partner_menu.html").read_text(encoding="utf-8")
    assert 'data-partner-model-row hidden' in partial                  # hidden until the server says what it is


def test_the_menu_row_stays_hidden_while_routes_are_off():
    # The row's display:flex would otherwise beat the hidden attribute, and show an empty Model on hosts without routes.
    css = (ROOT / "core/founders_ui/static/founders.css").read_text(encoding="utf-8")
    assert ".founders-cos .conv-menu-route[hidden]{display:none}" in css


def test_voice_starts_from_one_place_and_the_options_hold_dictate_and_voice():
    template = (ROOT / "domains/cos/templates/cos_ui.html").read_text(encoding="utf-8")
    assert "data-voice-start" not in template and "Talk with CoS" not in template
    body = template[template.index("data-cos-options"):template.index("</details>", template.index("data-cos-options"))]
    assert 'id="btn-dictate"' in body and "partner_menu(" in body
    assert 'id="btn-voice"' in template.split('class="input-row"')[1]


def test_send_now_sits_with_options_as_mc():
    """Send now is MC's btn-mini inside the tools cluster with ⋯, not a 34px circle beside Send."""
    template = (ROOT / "domains/cos/templates/cos_ui.html").read_text(encoding="utf-8")
    start = template.index('class="input-row"')
    row = template[start:template.index('id="voice-live"', start)]
    tools = row[row.index('class="cos-tools"'):row.index("</div>", row.index('class="cos-tools"'))]
    assert "btn-send-now" in tools and "data-cos-options" in tools
    assert tools.index("btn-send-now") < tools.index("data-cos-options")
    assert row.index("btn-send-now") < row.index('id="btn-voice"')
    css = (ROOT / "core/founders_ui/static/founders.css").read_text(encoding="utf-8")
    assert ".founders-cos .cos-tools{" in css
    rule = css.split(".founders-cos .input-row #btn-send-now")[1].split("}", 1)[0]
    assert "white-space:nowrap" in rule and "width:auto" in rule and "border-radius:8px" in rule


def test_cos_page_assets_change_address_whenever_their_bytes_change():
    """Robert, 7 Nov: the side-by-side fix was live, but the page kept a cached stylesheet under an unchanged address."""
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    page = (root / "domains/cos/templates/cos_ui.html").read_text()
    for asset in ("cos.css", "calm-confer.css", "calm-confer.js", "cos-work-cards.js", "cos-task-proposals.js", "message-text.js"):
        assert f"{asset}?v={{{{ founders_ui_version }}}}" in page, asset
    hashed = (root / "core/founders_ui/__init__.py").read_text()
    for asset in ("cos.css", "calm-confer.css", "calm-confer.js", "cos-work-cards.js", "cos-task-proposals.js"):
        assert f"domains/cos/static/{asset}'" in hashed, asset
    css = (root / "domains/cos/static/calm-confer.css").read_text()
    assert ".founders-cos.both-open .confer-picture{display:none}" in css


def test_a_service_without_the_cos_files_still_starts(monkeypatch, tmp_path):
    """Dev, 8 Nov: the portal's image holds no CoS files, and its start failed reading one for the asset version."""
    from pathlib import Path
    from flask import Flask
    import core.founders_ui as fu
    real = Path.is_file
    monkeypatch.setattr(Path, "is_file", lambda self: False if "domains/cos/static" in str(self) else real(self))
    app = Flask(__name__)
    fu.install(app)
    assert len(app.jinja_env.globals["founders_ui_version"]) == 16
