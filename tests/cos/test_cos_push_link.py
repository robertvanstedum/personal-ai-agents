"""A phone notification's tap opens one Chief of Staff conversation (#787): /app/cos/?c=<id> reaches Confer's page with its
id (the /ui redirect keeps it), and only a well-formed conversation id is carried."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_history_wiring import cos  # noqa: E402,F401  (pytest fixture)

PYTEST_FIXTURES = (cos,)


def test_the_ui_redirect_keeps_a_conversation_link(cos):
    client = cos.app.test_client()
    r = client.get("/ui?c=cosc-0123456789abcdef01234567")
    assert r.status_code == 302 and r.headers["Location"].endswith("/ui/confer?c=cosc-0123456789abcdef01234567")
    assert client.get("/ui?c=cos-before-1-2").headers["Location"].endswith("/ui/confer?c=cos-before-1-2")


def test_anything_else_is_dropped(cos):
    client = cos.app.test_client()
    for query in ("", "?c=", "?c=../../etc", "?c=https://evil.example", "?c=cosc-XYZ", "?x=1"):
        r = client.get("/ui" + query)
        assert r.status_code == 302 and r.headers["Location"].endswith("/ui/confer"), query


def test_the_confer_page_renders_with_the_link(cos):
    r = cos.app.test_client().get("/ui/confer?c=cosc-0123456789abcdef01234567")
    assert r.status_code == 200
    page = r.get_data(as_text=True)
    assert "data-push-control" in page and "/founders-ui/phone-push.js" in page
