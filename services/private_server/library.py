"""The process library: the skills this server may serve, read once at start.

Implements spec v0.1 section 3.3 ("one source, kept and versioned in the repository") and section 5 point 4 (what
is served is fixed and reviewable). A skill is a folder holding SKILL.md in the Agent Skills form: a short
description an agent reads to decide, then the full instructions it loads when it needs them.
"""
import hashlib
import os
import re
import stat

NAME = re.compile(r'[a-z][a-z0-9-]{1,63}\Z')
STATUSES = ('adopted', 'candidate')
MAX_FILE = 65536          # a process is a page or two; a larger file is a mistake or an attempt to exhaust a caller
MAX_SKILLS = 64
MAX_DESCRIPTION = 1024    # the Agent Skills limit for the line an agent chooses by
MAX_READ = 8192


class Refused(Exception):
    """A request this server will not serve. The message is one of a fixed set of words: it never carries a path,
    an operating-system error or file content, so a refusal cannot leak what the caller was refused."""


def _front_matter(text):
    """Split SKILL.md into its header fields and its instructions. Only `key: value` lines are understood; this is
    deliberately not a YAML parser, so a header cannot smuggle structure the reviewer did not see."""
    lines = text.split('\n')
    if not lines or lines[0].strip() != '---':
        raise Refused('skill_invalid')
    try:
        end = lines.index('---', 1)
    except ValueError:
        raise Refused('skill_invalid') from None
    fields = {}
    for line in lines[1:end]:
        if not line.strip():
            continue
        key, colon, value = line.partition(':')
        if not colon or not re.fullmatch(r'[a-z_]{1,32}', key) or key in fields:
            raise Refused('skill_invalid')
        fields[key] = value.strip()
    return fields, '\n'.join(lines[end + 1:]).strip('\n') + '\n'


class Library:
    """Every skill under one folder, loaded and checked when the server starts.

    Guarantees: what `listing` describes is exactly what `read` returns, for the life of the process; each skill
    carries the digest of the file it came from, so two agents can tell they read the same text.
    Refuses: a folder that is not a plain folder of plain files, a link anywhere, a name that is not a simple
    lower-case word, a header without name, description and status, and a library with no usable skill.
    A caller must not assume a file changed on disk is served: it is not, until the server is started again.
    """

    def __init__(self, root):
        self._skills = {}
        try:
            names = sorted(os.listdir(root))
        except OSError:
            raise Refused('library_unavailable') from None
        for name in names:
            if name.startswith('.'):
                continue
            folder = os.path.join(root, name)
            if not NAME.match(name) or os.path.islink(folder) or not os.path.isdir(folder):
                raise Refused('library_invalid')          # one bad entry stops the start: a partial library misleads
            self._skills[name] = self._load(name, os.path.join(folder, 'SKILL.md'))
        if not self._skills or len(self._skills) > MAX_SKILLS:
            raise Refused('library_invalid')

    @staticmethod
    def _load(name, path):
        try:
            # O_NOFOLLOW: a link placed in the library must not make the server read a file outside it.
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        except OSError:
            raise Refused('skill_invalid') from None
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_FILE:
                raise Refused('skill_invalid')
            raw = os.read(fd, MAX_FILE + 1)
        finally:
            os.close(fd)
        try:
            text = raw.decode('utf-8')
        except UnicodeDecodeError:
            raise Refused('skill_invalid') from None
        fields, body = _front_matter(text)
        description = fields.get('description', '')
        if (fields.get('name') != name or not 0 < len(description) <= MAX_DESCRIPTION
                or fields.get('status') not in STATUSES or not body.strip()):
            raise Refused('skill_invalid')
        return {'name': name, 'description': description, 'status': fields['status'],
                'source': fields.get('source', '')[:200], 'version': hashlib.sha256(raw).hexdigest()[:16], 'body': body}

    def knows(self, name):
        """Whether `name` is a process in this library. Guarantees a plain yes or no for any value, never an error."""
        return type(name) is str and name in self._skills

    def listing(self):
        """One entry per skill: enough to choose by, never the instructions themselves."""
        return [{'name': s['name'], 'description': s['description'], 'status': s['status'], 'version': s['version'],
                 'length': len(s['body'])} for s in self._skills.values()]

    def read(self, name, offset=0, length=MAX_READ):
        """A bounded range of one skill's instructions, with what it is and where it came from.

        Refuses a name that is not in the listing (the name is looked up, never used as a path) and a range outside
        the limits. `more` tells the caller whether another call is needed; it must not assume one call is all.
        """
        if type(name) is not str or name not in self._skills:
            raise Refused('process_unknown')
        if (type(offset) is not int or type(length) is not int or not 0 <= offset <= MAX_FILE
                or not 1 <= length <= MAX_READ):
            raise Refused('range_invalid')
        skill = self._skills[name]
        text = skill['body'][offset:offset + length]
        return {'name': name, 'status': skill['status'], 'version': skill['version'], 'source': skill['source'],
                'offset': offset, 'total': len(skill['body']), 'more': offset + len(text) < len(skill['body']),
                'text': text}
