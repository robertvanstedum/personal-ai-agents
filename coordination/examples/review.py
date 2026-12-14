"""First consumer example. Use only with an isolated, synthetic route."""
from hashlib import sha256
from uuid import uuid4


def exercise(approver, lead, coordinator, reviewer, verifier, route):
    """Script both sides of a conversation. Never automate live owner consent."""
    work = uuid4()
    lead.apply(work, uuid4(), 0, "request", route=str(route), ttl="600",
               conversation="sample-43", brief="Can we index policy and technology together?")
    coordinator.apply(work, uuid4(), 1, "assign")
    coordinator.apply(work, uuid4(), 2, "offer", route=str(route),
                      reason="Preferred reviewer unavailable. Select the deferred reviewer.")
    proposal = approver.read(work)
    approver.apply(work, uuid4(), 3, "approve", confirmation="Yes " + proposal["approval"])
    reviewer.apply(work, uuid4(), 4, "claim")
    reviewer.apply(work, uuid4(), 5, "return",
                   answer="One catalogue, with topic tags and source-specific access.")
    digest = sha256(verifier.read(work)["answer"].encode("utf-8")).hexdigest()
    verifier.apply(work, uuid4(), 6, "verify", digest=digest)
    lead.apply(work, uuid4(), 7, "accept", reason="The review addresses access and discovery.")
    return coordinator.read(work)
