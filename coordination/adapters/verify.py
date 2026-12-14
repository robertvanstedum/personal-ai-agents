"""Single-assignment bounded verifier using the authenticated host route."""
from hashlib import sha256
from uuid import UUID, uuid5


def verify_one(route, credential, conversation, request):
    current = route.execute(credential, conversation, request, "read")
    if not current or current["phase"] != "returned":
        return {"status": "unavailable"}
    if set(current) != {"id","revision","phase","deadline","answer","digest"}:
        raise PermissionError("Expected the independent verifier projection")
    body = current["answer"].encode("utf-8")
    if not 0 < len(body) <= 65536:
        raise ValueError("Result outside review limit")
    digest = sha256(body).hexdigest()
    if digest != current["digest"]:
        raise ValueError("Integrity mismatch")
    revision = current["revision"]
    command = uuid5(UUID(current["id"]), f"verify-v1/{revision}/{digest}")
    receipt = route.execute(credential, conversation, request, "verify",
                            command=command, revision=revision, digest=digest)
    return {"status": receipt["phase"], "revision": receipt["revision"]}
