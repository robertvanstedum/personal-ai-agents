"""A polling bot's unhandled errors: a dropped connection is one warning line, anything else an error."""
import asyncio
import logging
from types import SimpleNamespace

from telegram.error import NetworkError, TimedOut

from core.telegram import polling_errors


def run(err, caplog):
    with caplog.at_level(logging.WARNING, logger=polling_errors.__name__):
        asyncio.run(polling_errors.on_error(None, SimpleNamespace(error=err)))
    return [(r.levelname, r.getMessage(), bool(r.exc_info)) for r in caplog.records]


def test_a_dropped_connection_is_one_warning_without_a_traceback(caplog):
    for err in (NetworkError("httpx.ReadError: "), TimedOut()):
        caplog.clear()
        (level, text, traced), = run(err, caplog)
        assert level == "WARNING" and not traced and "polling goes on" in text


def test_anything_else_stays_an_error_with_its_traceback(caplog):
    (level, text, traced), = run(KeyError("x"), caplog)
    assert level == "ERROR" and traced and "KeyError" in text


def test_both_polling_bots_register_it():
    from core.telegram.telegram_cos_bot import build_application
    app = build_application("123456:" + "A" * 35, 1)
    assert polling_errors.on_error in app.error_handlers
    import inspect
    from core.telegram import telegram_system_bot
    assert "polling_errors.register(app)" in inspect.getsource(telegram_system_bot.main)
