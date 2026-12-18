"""A request for help finding a handoff does not authorize a save."""
import re

NAVIGATION = re.compile(r"(?i)\s*(?:open where|where (?:is it|do i (?:click|open it)|is (?:the |that )?(?:card|panel|handoff(?: panel)?)))[?!. ]*(?:i don.t see (?:it|anything)(?: here)?[.?! ]*)?")
