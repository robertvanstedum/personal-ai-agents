#!/usr/bin/env python3
"""Write Curator's key for the Library receiver: one line, derived from the portal's own secret. Prints no value.

Curator never holds the portal's secret itself. Run it with the portal's settings, into a new file:

    docker run --rm --network none --env-file /opt/minimoi/.env -v /opt/minimoi:/out <portal image> \
        python scripts/operations/curator_library_key.py /out/curator-library-intake.env
"""
import hmac
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from core.library_intake_transport import PURPOSE  # noqa: E402

NAME = "MINIMOI_LIBRARY_INTAKE_DERIVED_KEY"


def main(argv, environ=os.environ):
    if len(argv) != 1:
        sys.exit("Name the file to write.")
    secret = environ.get("PORTAL_SECRET_KEY", "")
    if len(secret) > 1 and secret[0] == secret[-1] and secret[0] in "'\"":
        secret = secret[1:-1]                # docker --env-file keeps the quotes that Compose takes off for the portal
        if "\\" in secret or "$" in secret:
            sys.exit("PORTAL_SECRET_KEY is quoted and holds a sign Compose may read differently. Nothing was written.")
    if not 32 <= len(secret) <= 4096:
        sys.exit("PORTAL_SECRET_KEY is missing or too short. Nothing was written.")
    line = f"{NAME}={hmac.digest(secret.encode(), PURPOSE, 'sha256').hex()}\n"
    try:
        fd = os.open(argv[0], os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        same = Path(argv[0]).read_text() == line
        print(f"{argv[0]} is already there and {'fits' if same else 'does NOT fit'} the portal. Nothing was written.")
        return 0 if same else 1
    with os.fdopen(fd, "w") as stream:
        stream.write(line)
    print(f"Wrote {NAME} to {argv[0]}. Its value is not shown.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
