"""Staging-only configuration. No principal or conversation defaults."""
from dataclasses import dataclass
import os
import re
import time

PATH = "/internal/cos/v1/working-files/scope"
ORIGIN = "https://dev.minimoi.ai"
BACKEND = "http://cos-scheduler:8769"


@dataclass(frozen=True)
class Enrollment:
    account: int
    cos: str
    expires: int
    owner: str = ""
    mc: str = ""


def enrollment(*, portal=False):
    env = os.environ
    if (env.get("MINIMOI_ENV") != "staging" or env.get("MINIMOI_ROLE") != "standby"
            or env.get("MINIMOI_FINDER") != "synthetic-v1"):
        return None
    account = env.get("FINDER_OWNER_ID", "")
    cos = env.get("FINDER_COS_CHAT", "")
    expires = env.get("FINDER_EXPIRES", "")
    if (not re.fullmatch("[1-9][0-9]{0,17}", account)
            or not re.fullmatch("cosc-[a-f0-9]{12,32}", cos)
            or not re.fullmatch("[0-9]{10}", expires)
            or not time.time() < int(expires) <= time.time()+86400):
        return None
    if not portal:
        return Enrollment(int(account), cos, int(expires))
    name = env.get("FINDER_OWNER_NAME", "")
    mc = env.get("FINDER_MC_CHAT", "")
    if (not re.fullmatch("[a-zA-Z0-9_.@-]{1,128}", name)
            or not re.fullmatch("c-[a-f0-9]{12}", mc)
            or env.get("BASE_URL") != ORIGIN or env.get("COS_BACKEND") != BACKEND):
        return None
    return Enrollment(int(account), cos, int(expires), name, mc)
