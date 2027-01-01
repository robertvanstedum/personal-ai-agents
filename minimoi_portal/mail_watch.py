"""Tells the owner when a mailbox he forwards to cannot be read, or when a mail could not be put in a chat (issue 958).

It runs inside the notices service's regular round (``minimoi_portal.action_waiting``), so there is no thread of its own and
nothing happens while that service is off. Master Craftsman's reader is in this process; Chief of Staff's process answers
``MAIL_STATUS`` with the same few fields: no address, no word of any mail. A reader that is off, or a process that does not
answer, says nothing about the mailbox, so nothing is raised or settled from it.
"""
from __future__ import annotations

import logging

MAIL_STATUS = "/internal/cos/v1/mail-status"
AFTER_S = 1800.0                     # a short outage at Google is not worth a message
NAMES = {"cos": "Chief of Staff", "mc": "Master Craftsman"}
_log = logging.getLogger("partner_mail")
_SAVE = "Save the mail password on the Mac: scripts/set_partner_mail_password.sh {agent}"
WORDS = {                                  # must pass the notices' secret filter unchanged: "password is ..." does not
    "no_password": "{name}'s mailbox cannot be opened because it has no mail password here, so mail you forward there is not read. " + _SAVE,
    "sign_in_refused": "Google refuses the sign-in to {name}'s mailbox, so mail you forward there is not read. " + _SAVE,
    "not_reached": "{name}'s mailbox has not answered for over 30 minutes, so mail you forward there is not read. "
                   "It keeps trying by itself, and nothing is lost: the mail waits in the mailbox.",
}
GAVE_UP = ("A mail you forwarded to {name} could not be put in the chat after several tries. It is still in the mailbox. "
           "Ask {name} in the chat if you miss an answer, or forward it again. Number {n} so far.")


def cos_status(origin, get=None):
    """What Chief of Staff's process says about her reader, or None."""
    if get is None:
        import requests
        get = requests.get
    answer = get(origin.rstrip("/") + MAIL_STATUS, timeout=3, allow_redirects=False)
    got = answer.json() if answer.status_code == 200 else None
    return got if isinstance(got, dict) and got.get("on") is True else None


class Watch:
    """``readers``: {"cos" | "mc": a call that gives its reader's ``status()``, or None}."""

    def __init__(self, service, readers):
        self.service, self.readers = service, readers
        self.told, self.gave_up = {}, {}

    def __call__(self) -> None:
        for agent, ask in self.readers.items():
            try:
                status = ask()
                if status:
                    self._one(agent, status)
            except Exception as exc:                        # one partner's trouble never hides the other's
                _log.warning("mail watch: %s not looked at (%s)", agent, type(exc).__name__)

    def _one(self, agent, status) -> None:
        problem = status.get("problem") or ""
        late = float(status.get("for_s") or 0) >= AFTER_S
        problem = (problem if problem in WORDS else "not_reached") if late else ""
        if (late or not status.get("problem")) and self.told.get(agent) != problem:
            # Told once per trouble, so a notice the owner dismissed does not come back while the same trouble lasts.
            for other in WORDS:
                if other != problem:
                    self.service.resolve_agent(agent, {"key": f"mail-{other}"})
            if problem:
                self.service.raise_agent(agent, {"key": f"mail-{problem}",
                                                 "words": WORDS[problem].format(name=NAMES[agent], agent=agent)})
                _log.warning("mail watch: the owner is told that %s's mailbox is not read (%s)", agent, problem)
            self.told[agent] = problem
        lost = int(status.get("gave_up") or 0)              # kept with the mailbox, so a restart does not tell it twice
        if lost > self.gave_up.get(agent, lost):
            self.service.raise_agent(agent, {"key": f"mail-gave-up-{lost}", "words": GAVE_UP.format(name=NAMES[agent], n=lost)})
        self.gave_up[agent] = lost


def attach(app, service, cos_origin):
    """Called once when the portal starts. None while the notices service is off."""
    if service is None:
        return None

    def mc():
        reader = next((m["mc_mail"] for m in app.extensions.values() if isinstance(m, dict) and m.get("mc_mail")), None)
        return reader.status() if reader is not None else None
    watch = Watch(service, {"mc": mc, "cos": lambda: cos_status(cos_origin)})
    service.checks.append(watch)
    return watch
