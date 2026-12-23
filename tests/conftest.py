import os
import sys
from pathlib import Path

# Before any test module imports Chief of Staff. A full run otherwise starts the live Telegram poller (#767).
os.environ["DISABLE_TELEGRAM_POLL"] = "1"

import pytest

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "domains" / "german"))
# The portal and scheduler images copy this package to /app (docker/Dockerfile.portal). Last, so it hides nothing.
sys.path.append(str(ROOT / "coordination" / "src"))

# Importing the German Flask application must not create a repository-local
# .flask_secret during tests.
os.environ.setdefault("FLASK_SECRET", "minimoi-test-secret")


def pytest_addoption(parser):
    """For tests/smoke. Here, not beside them: pytest reads no option from a test module, and a second conftest.py
    would shadow this one for ``from conftest import ...``."""
    parser.addoption("--base-url", default=None, help="Base URL for live smoke tests")


def pytest_sessionfinish(session, exitstatus):
    """Record a shop-floor browser run (#214).

    This hook stays in the root conftest. A conftest.py under tests/guild/shop_floor
    is imported as the module name ``conftest``, and tests/cos does ``from conftest
    import OWNER_SIGNING_KEY`` (#634).
    """
    folder = str(Path(__file__).parent / "guild" / "shop_floor")
    if folder not in sys.path:
        sys.path.append(folder)
    import browser_host
    browser_host.finish_session(exitstatus)

# NOTE on all four fixtures below: none use `with app.test_client() as
# client:`. That form preserves each request's context on Flask's global
# context stack for later inspection (e.g. flask.g) -- safe with a single
# such client, but multiple session-scoped preserving clients (one per
# domain app under test in the same pytest session) corrupt the shared
# stack once their requests interleave across test functions ("Popped
# wrong app context" / "Popped wrong request context"). Confirmed directly
# when adding portuguese_client alongside the pre-existing three: the
# collision reproduced between german_client and portal_client, not
# portuguese_client itself, and depends on pytest's test collection order
# rather than any one fixture. A plain (non-`with`) test client pushes and
# pops its own context per request instead, which is self-contained and
# safe to interleave. No existing test relies on post-request context
# inspection -- every usage only reads the response object or `.application`
# -- so this changes no test's observable behavior.


@pytest.fixture(scope="session", autouse=True)
def no_live_telegram_poller():
    """Issue 767: the session must not finish with the live tg-poll thread running."""
    yield
    import threading
    alive = [t.name for t in threading.enumerate() if t.name == "tg-poll" and t.is_alive()]
    assert not alive, "a test run left the live Chief of Staff Telegram poller running"


@pytest.fixture(scope="session")
def portal_client():
    from minimoi_portal.app import app
    app.config["TESTING"] = True
    app.config["SESSION_COOKIE_SECURE"] = False
    return app.test_client()


@pytest.fixture(scope="session")
def curator_client():
    from domains.curator.curator_server import app
    app.config["TESTING"] = True
    return app.test_client()


@pytest.fixture(scope="session")
def german_client():
    from domains.german.html_server import app
    app.config["TESTING"] = True
    return app.test_client()


@pytest.fixture(scope="session")
def portuguese_client():
    from domains.portuguese.html_server import app

    app.config["TESTING"] = True
    return app.test_client()
