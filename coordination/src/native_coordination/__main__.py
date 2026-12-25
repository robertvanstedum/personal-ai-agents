"""Single-principal JSON bridge. Credentials stay in libpq configuration."""
import json
import sys
from uuid import UUID

from . import Client


def main():
    request = json.load(sys.stdin)
    client = Client("")
    operation = request.pop("operation")
    if operation == "read":
        result = client.read(UUID(request["work"]))
    elif operation == "inbox":
        result = client.inbox(request.get("after"))
    elif operation == "apply":
        result = client.apply(UUID(request["work"]), UUID(request["command"]),
                              request["revision"], request["action"], **request.get("body", {}))
    else:
        raise ValueError("Unknown operation")
    print(json.dumps(result, default=str))


if __name__ == "__main__":
    main()
