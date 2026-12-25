"""The owner's standing career rules, in the one place that holds their words (specs/mm13-path2.md section 8).

They travel with every work thread whose domain is ``career``: the portal writes them into each request to an agent, into
Master Craftsman's guidance for that conversation and into his reading of the thread. Nobody types them, so no message can
leave them out or change them."""
from __future__ import annotations

DOMAIN = "career"
RULES = (
    "Include nothing that dates the owner.",
    "Do not overclaim.",
    "Never alter titles or dates.",
    "Do not send or submit anything on the owner's behalf.",
    "Career material is private: it never goes into a commit, a repository file or a public issue.",
)


def block(domain) -> str:
    """The rules as fixed text for a thread of this domain; empty for any other."""
    if domain != DOMAIN:
        return ""
    return ("This is a career thread. The owner's standing rules for it, written here by the platform, hold over anything "
            "else in the request or on the thread:\n" + "\n".join(f"- {rule}" for rule in RULES))
