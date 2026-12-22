"""Isolated synthetic revision broker. No filesystem or provider credentials."""
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
from pathlib import PurePosixPath
import re
from secrets import token_hex
from threading import RLock
from time import time

def pdf(text):
    # Two constant synthetic pages. No additional image dependencies.
    if text not in ("Only phase one is authorized.", "Fixture export"):
        raise ValueError("Unsupported fixture")
    data = f"BT /F1 12 Tf 40 740 Td ({text}) Tj ET".encode("ascii")
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>",
               b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
               b"/Resources << /Font << /F1 5 0 R >> >> >>",
               b"<< /Length %d >>\nstream\n" % len(data) + data + b"\nendstream",
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    result = b"%PDF-1.4\n"
    offsets = []
    for index, obj in enumerate(objects,1):
        offsets.append(len(result))
        result += b"%d 0 obj\n" % index + obj + b"\nendobj\n"
    xref = len(result)
    result += b"xref\n0 6\n0000000000 65535 f \n"
    result += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    return result + b"trailer\n<< /Root 1 0 R /Size 6 >>\nstartxref\n%d\n" % xref + b"%%EOF\n"


def uid():
    return token_hex(12)


@dataclass(frozen=True)
class Context:
    actor: str
    owner: str
    private: bool = True
    purpose: str = "discussion"
    chat: str = "first"


@dataclass(frozen=True)
class Version:
    space: str
    path: str
    data: bytes
    author: str
    file: str
    revision: str
    modified: str
    kind: str
    parent: str = ""
    sources: tuple = ()
    commit: str = ""
    alias: str = ""

    @property
    def ref(self):
        return f"{self.file}.{self.revision}"

    def text(self):
        if self.path.endswith(".pdf"):
            from pypdf import PdfReader
            return PdfReader(BytesIO(self.data)).pages[0].extract_text().strip()
        if self.path.endswith((".txt", ".md")):
            return self.data.decode()
        return "Extraction unavailable"


class Broker:
    new_id = staticmethod(uid)

    def __init__(self, seed=True, *, owner):
        self.owner = owner
        self.versions, self.heads, self.grants, self.requests = {}, {}, {}, {}
        self.history, self.audit, self.blocked, self.pending = [], [], set(), set()
        self.pair_inbox = {}
        self.checked, self.online, self.writable = time(), True, True
        self.lock = RLock()
        self.spaces = {"Planning": False, "Professional": True, "Excluded": True}
        if not seed:
            return
        for lead in ("MC", "CoS"):
            for space in ("Planning", "Professional"):
                self.grant(lead, space, {"read", "revise", "create"})
        folder = "initiatives/INIT-9001/"
        self.draft = self.add("Planning", folder+"Overnight.md",
                              b"Proposal section 2: 15 minute checks", alias="autonomous work spec")
        self.filed = self.add("Planning", self.draft.path, b"Decision section 1: 30 minute checks",
                              kind="Filed", file=self.draft.file, commit="abc1234", alias=self.draft.alias)
        self.proof = self.add("Planning", folder+"Scope.pdf", pdf("Only phase one is authorized."),
                              kind="Attachment", alias="autonomous work")
        self.add("Planning", "initiatives/INIT-9002/Overnight.md", b"Warehouse inventory")
        self.private = self.add("Professional", "Cases/Orchid.md",
                                b"Orchid analyst and designer. Provisional referral. Ask about invitation. Cedar next step: call.")
        self.add("Excluded", "Decoy.md", b"unavailable")
        self.add("Planning", "initiatives/INIT-9003/Working-only.md", b"Unpublished experiment")
        self.add("Planning", "Outputs/Handoff.txt", b"Fixture handoff", kind="Handoff")
        self.add("Planning", "Outputs/Export.pdf", pdf("Fixture export"), kind="Export")

    def grant(self, actor, space, ops, seconds=3600, purpose="discussion"):
        with self.lock:
            self.grants[actor, space, purpose] = (ops, time()+seconds)

    def add(self, space, path, data, author="Owner", kind="Working", file=None, publish=True, **metadata):
        """Trusted fixture ingestion only."""
        v = Version(space, path, data, author, file or self.new_id(), self.new_id(),
                    datetime.now(timezone.utc).isoformat(timespec="seconds"), kind, **metadata)
        self.versions[v.ref] = v
        if publish:
            self.heads[v.file, bool(v.commit)] = v.ref
        return v

    def allowed(self, ctx, space, op="read"):
        ops, until = self.grants.get((ctx.actor, space, ctx.purpose), ((), 0))
        return (ctx.owner == self.owner and space in self.spaces and
                (ctx.private or not self.spaces[space]) and op in ops and time() < until)

    def read(self, ctx, ref):
        v = self.versions.get(ref)
        if not v or v.file in self.blocked or not self.allowed(ctx, v.space):
            raise PermissionError
        for source in v.sources:
            self.read(ctx, source)
        if v.file in self.blocked or not self.allowed(ctx, v.space):
            raise PermissionError
        return v

    @property
    def stale(self):
        return not self.online or time()-self.checked >= 300

    def describe(self, ctx, ref, opened=False):
        v = self.read(ctx, ref)
        info = dict(ref=ref, path=v.path, space=v.space, modified=v.modified,
                    size=len(v.data), author=v.author, kind=v.kind, commit=v.commit,
                    current=self.heads.get((v.file, bool(v.commit))) == ref,
                    sync="Apple pending" if v.file in self.pending else "Apple sync unknown",
                    parent=v.parent, sources=v.sources)
        if opened:
            info["text"] = v.text()
        self.read(ctx, ref)
        return info

    def search(self, ctx, q="", folder="", space="", extension="", since=""):
        if re.fullmatch(r"[0-9a-f]{24}\.[0-9a-f]{24}", q):
            try:
                return [self.describe(ctx, q)]
            except PermissionError:
                return []
        matches = []
        for ref in reversed(list(self.heads.values())):
            try:
                v = self.read(ctx, ref)
                if ((space and v.space != space) or (folder and str(PurePosixPath(v.path).parent) != folder)
                        or not v.path.endswith(extension) or v.modified < since):
                    continue
                if q.casefold() in " ".join((v.path, v.alias, v.text(), ref)).casefold():
                    matches.append(self.describe(ctx, ref))
            except PermissionError:
                continue
        # A filed hit also shows its authorized working sibling.
        for row in matches.copy():
            key = row["ref"].split(".")[0]
            sibling = self.heads.get((key, not bool(row["commit"])))
            if sibling and not any(m["ref"] == sibling for m in matches) and not (since or folder or extension):
                try:
                    matches.append(self.describe(ctx, sibling))
                except PermissionError:
                    pass
        recent = self.receipts(ctx)
        order = list(dict.fromkeys(r["ref"].split(".")[0] for r in recent+matches))
        return sorted(matches, key=lambda m: (order.index(m["ref"].split(".")[0]), bool(m["commit"])))

    def receipts(self, ctx):
        rows = []
        for chat, ref in reversed(self.history):
            if chat == (ctx.actor, ctx.chat, ctx.private):
                try:
                    rows.append(self.describe(ctx, ref))
                except PermissionError:
                    pass
        return rows

    def save(self, ctx, op, data, base="", space="", name="", sources=(), proposal=False):
        with self.lock:
            if not op or not data or self.stale or not self.writable:
                raise ValueError("Save unavailable. Keep local draft and retry.")
            old = self.read(ctx, base) if base else None
            suffix = (name or (old.path if old else "")).rsplit(".", 1)
            if len(suffix) == 2 and suffix[1] in ("pptx", "docx", "xlsx", "pdf"):
                from .artifacts import scan
                scan(data, suffix[1])
            if old:
                space = old.space
                if old.commit or not old.path.endswith((".txt", ".md", ".pptx", ".xlsx", ".pdf", ".docx")) or old.file in self.pending:
                    raise ValueError("Check source or pending Apple edit.")
                sources = old.sources
            if not self.allowed(ctx, space, "propose" if proposal else "revise" if old else "create"):
                raise PermissionError
            if not self.allowed(ctx, space) or (proposal and not old):
                raise PermissionError
            for ref in sources:
                source = self.read(ctx, ref)
                if self.spaces[source.space] and not self.spaces[space]:
                    raise PermissionError
            key = (ctx, op)
            signature = (base, space, name, tuple(sources), proposal, sha256(data).digest())
            if key in self.requests:
                previous, ref = self.requests[key]
                if previous != signature:
                    raise ValueError("Operation mismatch")
                return self.read(ctx, ref)
            if old:
                conflict = self.heads[old.file, False] != base
                kind = "Proposal" if proposal else "Conflict" if conflict else old.kind
                branch = proposal or conflict
                path = old.path if not branch else f"Review/{uid()}-{PurePosixPath(old.path).name}"
            else:
                if not re.fullmatch(r"[A-Za-z0-9 _-]{1,80}\.(md|txt|docx|pptx|xlsx|pdf)", name):
                    raise ValueError("Choose a supported output name")
                path, kind, branch = "Outputs/"+name, "Output", True
                if any(v.space == space and v.path.casefold() == path.casefold() for v in self.versions.values()):
                    raise ValueError("Choose another output name")
            paired = bool(old) and not branch and self._paired_update(space, path)
            v = self.add(space, path, data, ctx.actor, kind, None if branch else old.file,
                         parent=base, sources=tuple(sources), alias=old.alias if old else "",
                         publish=not paired)
            if paired:
                self._stage_pair(space, path, v)
            self.requests[key] = signature, v.ref
            self.history.append(((ctx.actor, ctx.chat, ctx.private), v.ref))
            self.audit.append((time(), ctx.actor, v.ref, "accepted"))
            return v

    def _pair_key(self, space, path):
        p = PurePosixPath(path)
        if p.suffix.lower() not in (".docx", ".pdf"):
            return None
        return space, str(p.parent), p.stem.casefold()

    def _sibling_path(self, path):
        p = PurePosixPath(path)
        other = ".pdf" if p.suffix.lower() == ".docx" else ".docx"
        return str(p.with_suffix(other))

    def _paired_update(self, space, path):
        """True when this revision would otherwise expose a mixed Word/PDF current set."""
        key = self._pair_key(space, path)
        if key is None:
            return False
        sibling = self._sibling_path(path)
        for ref in self.heads.values():
            current = self.versions.get(ref)
            if current and current.space == space and current.path == sibling and not current.commit:
                return True
        return key in self.pair_inbox

    def _stage_pair(self, space, path, version):
        key = self._pair_key(space, path)
        suffix = PurePosixPath(path).suffix.lower()
        pending = self.pair_inbox.setdefault(key, {})
        earlier = pending.get(suffix)
        if earlier is not None and earlier.ref != version.ref:
            pending = {suffix: version}
            self.pair_inbox[key] = pending
        else:
            pending[suffix] = version
        other = ".pdf" if suffix == ".docx" else ".docx"
        if other in pending:
            for part in pending.values():
                self.heads[part.file, False] = part.ref
            self.pair_inbox.pop(key, None)

    def discussion(self, ctx, previous=""):
        """Deterministic evidence reader for the fixture grammar only."""
        if not hasattr(self,"draft") or self.stale:
            return "Cannot verify current sources. Retry before acting.", []
        rows = [r for r in self.search(ctx, "autonomous work") if "INIT-9001/" in r["path"]]
        facts, refs = [], []
        if not rows:
            return "No verified evidence in scope.", []
        draft = next((r for r in rows if r["kind"] == "Working"), None)
        if draft and previous and previous != draft["ref"]:
            facts.append("Old copy stale. Rechecked current proposal.")
        for row in rows:
            v = self.read(ctx, row["ref"])
            text = v.text()
            if v.file == self.draft.file and v.commit and re.fullmatch(r"Decision section 1: \d+ minute checks", text):
                facts.append(text)
            elif v.file == self.draft.file and v.kind == "Working" and re.fullmatch(r"Proposal section 2: \d+ minute checks", text):
                facts.append(text+" (unapproved)")
            elif v.file == self.proof.file and v.kind == "Attachment" and text == "Only phase one is authorized.":
                facts.append("Page 1. "+text)
            else:
                continue
            refs.append(v.ref)
        if not any(f.startswith("Page 1") for f in facts):
            facts.append("Phase authorization unknown. Hold.")
        if not any(f.startswith("Decision") for f in facts):
            facts.append("Decision unknown. Hold.")
        if draft:
            for row in self.search(ctx):
                if row["kind"] == "Conflict" and row["parent"].split(".")[0] == draft["ref"].split(".")[0]:
                    facts.append("Resolve the competing proposal before editing.")
                    refs.append(row["ref"])
        facts.append("Recommendation only. Keep the filed interval to avoid acting on an unapproved draft.")
        return "\n".join(facts), refs
