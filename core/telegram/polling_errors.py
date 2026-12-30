"""What a polling bot does with an error nobody handled.

Without a registered handler the Telegram library logs "No error handlers are registered" as an error with a
full traceback, also for a dropped connection that it retries by itself. On production that was every error
line of the system bot in a day (24 lines for 6 dropped connections, 29 December 2026), which hides a real one.
A dropped connection is one warning line; anything else stays an error with its traceback.
"""
import logging

from telegram.error import NetworkError, TimedOut

_log = logging.getLogger(__name__)


async def on_error(update, context) -> None:
    err = context.error
    if isinstance(err, (NetworkError, TimedOut)):
        _log.warning("Telegram connection dropped (%s); polling goes on", type(err).__name__)
        return
    _log.error("Telegram bot error: %s", type(err).__name__, exc_info=err)


def register(app) -> None:
    app.add_error_handler(on_error)
