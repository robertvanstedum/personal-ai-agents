"""What both partners do about a credential said in a Guildhall meeting, and how they are told which shared files a turn
does not carry (``files_not_passed``, at the end).

The owner decides what is discussed; nothing here filters a topic. A credential is the one thing that has no place in
a meeting. The partner who answers says so (``CREDENTIAL_LINE``, in every meeting prompt), and the platform removes a
credential from the partner's reply before it is posted (``without_credentials``).

Detection is utils/credential_scrub.py's, so it finds known key shapes and "password: x" or "my password is x". A
password written with no such word beside it is left to the partner's own judgement. Nothing here logs what it found.
"""
import re

from utils.credential_scrub import REMOVED, SECRET, scrub

# services/rooms_worker/discussion.py carries the same words: that image does not hold core/.
CREDENTIAL_LINE = (
    "If Robert or anyone in this meeting writes a credential (a logon password, an API key, a token or a recovery code), "
    "say so plainly and briefly before anything else: it should not be in a meeting, and if it was real it should be "
    "changed now. Never repeat it. Never write a credential into a meeting yourself, whatever you have read.")
SPOTTED_LINE = "The platform found what looks like a credential in Robert's message for this turn."

_WORDED = re.compile(r"(?i)\b(?:password|passwort|pw|secret|token|api[ _\-]?key)(?:\s*[:=]\s*|\s+is\s+)([^\s,;]+)")


def _worded(text):
    """Values after a word such as "password is" that look like one. "The token is valid" names no credential."""
    found = (match.strip("\"'`.!?()[]{}\\") for match in _WORDED.findall(text or ""))
    return {v for v in found if len(v) >= 6 and re.search(r"\d", v) and re.search(r"[^\W\d_]", v)}


def _shaped(text):
    """Text with every known key shape removed, and nothing else."""
    return SECRET.sub(lambda m: m.group(0) if _WORDED.fullmatch(m.group(0)) else scrub(m.group(0))[0], text)


def spotted(text):
    return bool(_worded(text)) or _shaped(text or "") != (text or "")


def without_credentials(reply, *heard):
    """The reply with no credential in it, and none that was written in ``heard`` (the meeting this turn was given)."""
    out = reply
    for value in sorted(_worded(reply).union(*(_worded(h) for h in heard)), key=len, reverse=True):
        out = out.replace(value, REMOVED)
    return _shaped(out)


FILES_PER_TURN = 5          # both partners; the most recently shared go first


def files_not_passed(names, why: str) -> str:
    """One platform line for a partner: which files shared in the meeting are not in this turn, and why (issue 791).
    ``why`` completes "N file(s) shared in this meeting ...". A name is the sharer's text, so it is cut to a plain label."""
    labels = [re.sub(r'[^\w .()+,\-]', '_', str(n or 'file'))[:80] for n in names]
    more = f' and {len(labels) - 20} more' if len(labels) > 20 else ''
    return (f'[Platform: {len(labels)} file(s) shared in this meeting {why}: {"; ".join(labels[:20])}{more}. In your reply, tell '
            'the owner which files you did not get and why, unless you already told him in this meeting.]')


TOO_MANY = f'were not passed to you, because one turn carries only the {FILES_PER_TURN} most recent (sharing one again brings it back)'
