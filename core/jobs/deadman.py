"""The outer dead-man's switch (WS3 C0.4): one ping per watchdog or daily-sender run to an outside check service.

If a sender stops running, nothing on the host can say so. An outside service that expects a ping every period and
pages when one is missing can (healthchecks.io, plan v0.2 §6.3). A run that finished cleanly pings the check's URL; a
run that exited non-zero pings ``<url>/fail``, so the outside service also hears about a sender that runs but cannot
deliver.

Where the URL comes from (the URL is a capability, treated like a secret: never printed, logged or put in an error):

* Linux hosts: the SSM parameter ``$MINIMOI_DEADMAN_SSM_PREFIX<job_id>``, read with the host's own role
  (``/minimoi/production/deadman_url_jobs-watchdog-ec2`` and so on). Robert creates the checks and stores the URLs.
* the Mac: the Keychain, service ``healthchecks``, account ``<job_id>``.

No source configured, or nothing stored, means no ping and no error (``not_configured``). Only ``https`` URLs on the
fixed hosts in ``ALLOWED_HOSTS`` with a plain path are used; anything else is ``invalid`` and never fetched. A failed
ping never changes the job's exit code. Rollback: delete the parameter (or Keychain item) and the pings stop.
"""
from __future__ import annotations

import os
import re
import sys
import urllib.request
from typing import Callable
from urllib.parse import urlsplit

SENT, NOT_SENT, NOT_CONFIGURED, INVALID = "sent", "not_sent", "not_configured", "invalid"
ALLOWED_HOSTS = ("hc-ping.com",)
_PATH = re.compile(r"^/[A-Za-z0-9_-]{1,64}(/[A-Za-z0-9_-]{1,64})?$")   # /<uuid> or /<ping-key>/<slug>
KEYCHAIN_SERVICE = "healthchecks"


def _keychain(account: str) -> str | None:
    try:
        import keyring
        return keyring.get_password(KEYCHAIN_SERVICE, account) or None
    except Exception:                                   # noqa: BLE001 - no keyring, locked, not found
        return None


def _ssm(name: str) -> str | None:
    from core.jobs.alert import _ssm as read
    return read(name)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: only the validated URL is ever fetched. A 3xx reply raises, so the ping is not_sent."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401, PLR0913
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _get(url: str, timeout: float) -> int:
    with _OPENER.open(urllib.request.Request(url, method="GET"), timeout=timeout) as response:  # noqa: S310
        return response.status


def valid(url) -> bool:
    if not isinstance(url, str) or len(url) > 200:
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return (parts.scheme == "https" and parts.hostname in ALLOWED_HOSTS and parts.port is None
            and not parts.username and not parts.password and not parts.query and not parts.fragment
            and bool(_PATH.match(parts.path)))


def url_for(job_id: str, *, env=None, ssm: Callable[[str], str | None] | None = None,
            keychain: Callable[[str], str | None] | None = None) -> str | None:
    env = os.environ if env is None else env
    ssm, keychain = ssm or _ssm, keychain or _keychain      # looked up at call time, so the module's readers apply
    prefix = env.get("MINIMOI_DEADMAN_SSM_PREFIX")
    if prefix:
        return ssm(prefix + job_id)
    return keychain(job_id)


def ping(job_id: str, exit_code: int, *, env=None, ssm: Callable[[str], str | None] | None = None,
         keychain: Callable[[str], str | None] | None = None, get: Callable[[str, float], int] | None = None,
         timeout: float = 10.0) -> str:
    """One ping for one finished run. Returns a fixed word; never raises, never echoes the URL."""
    get = get or _get
    try:
        url = url_for(job_id, env=env, ssm=ssm, keychain=keychain)
        if not url:
            return NOT_CONFIGURED
        url = url.strip()
        if not valid(url):
            return INVALID
        target = url if exit_code == 0 else url + "/fail"
        return SENT if get(target, timeout) == 200 else NOT_SENT
    except Exception:                                   # noqa: BLE001 - the exception text can hold the URL
        return NOT_SENT


def report(job_id: str, exit_code: int, *, err=None, **kwargs) -> str:
    """Ping, then write one fixed line to the log (``deadman: sent``). The job's exit code is the caller's, unchanged."""
    result = ping(job_id, exit_code, **kwargs)
    if result != NOT_CONFIGURED:
        try:
            print(f"deadman: {result}", file=err or sys.stderr, flush=True)
        except Exception:                               # noqa: BLE001 - a broken log stream never changes the job's code
            pass
    return result
