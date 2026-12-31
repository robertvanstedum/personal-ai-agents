"""Made-up mail, and a mailbox that answers like Gmail's. No network."""
from email.message import EmailMessage

OWNERS = ["owner@example.com", "owner@practice.example"]
FORWARD = "---------- Forwarded message ---------\nFrom: Jane Doe <jane@firm.example>\nSubject: Interview\n\nTuesday 12 January, 12:00.\n"
PASS = "mx.google.com;\r\n dkim=pass header.i=@{d} header.s=k1 header.b=AbC/1+2=;\r\n spf=pass (google.com: domain of x designates 1.2.3.4 as permitted sender) smtp.mailfrom=x@{d}"


def mail(body="Please file this.\n\n" + FORWARD, *, sender="The Owner <owner@example.com>", verdict=None, html=None, files=(), subject="Fwd: Interview"):
    m = EmailMessage()
    m["From"], m["To"], m["Subject"], m["Date"] = sender, "partner@example.net", subject, "Thu, 31 Dec 2026 15:08:00 -0600"
    if body is not None:
        m.set_content(body)
        if html:
            m.add_alternative(html, subtype="html")
    else:
        m.set_content(html, subtype="html")
    for name, data, kind in files:
        m.add_attachment(data, maintype=kind.split("/")[0], subtype=kind.split("/")[1], filename=name)
    verdict = PASS.format(d=sender.rpartition("@")[2].strip(" >")) if verdict is None else verdict
    heads = [verdict] if isinstance(verdict, str) else list(verdict)
    return b"".join(b"Authentication-Results: " + h.encode() + b"\r\n" for h in heads if h) + m.as_bytes()


class Box:
    """One inbox: {uid: bytes}. Records every command, so a test can say that nothing was changed."""

    def __init__(self, messages=None, validity=7):
        self.messages, self.validity, self.commands, self.down = dict(messages or {}), validity, [], False

    def connect(self):
        if self.down:
            raise OSError("no connection")
        return self

    def select(self, name, readonly=False):
        self.commands.append(("SELECT", readonly))
        return "OK", [b"1"]

    def response(self, code):
        return code, [str(self.validity).encode()]

    def uid(self, command, *args):
        self.commands.append((command, args[-1]))
        if command == "SEARCH":
            after = int(args[-1].split()[1].split(":")[0])
            found = [u for u in self.messages if u >= after] or sorted(self.messages)[-1:]
            return "OK", [" ".join(map(str, sorted(found))).encode()]
        raw = self.messages.get(int(args[0]))
        if raw is None:
            return "OK", [None]
        if "SIZE" in args[-1]:
            return "OK", [f"1 (UID {args[0]} RFC822.SIZE {len(raw)})".encode()]
        return "OK", [(b"1 (BODY[] {%d}" % len(raw), raw), b")"]

    def logout(self):
        self.commands.append(("LOGOUT", None))
