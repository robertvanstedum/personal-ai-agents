"""One synthetic session bridging the revision broker and two simulated app roots."""
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import PurePosixPath
import sqlite3
from time import time

from .broker import Broker, Context
from .dropbox_adapter import AppFolder, Folder, Gap
from .simulation import SimulatedAppFolder


class Finder(Broker):
    """Use only with the isolated portal fixture, serialized by the broker lock."""

    def __init__(self, *, owner):
        super().__init__(owner=owner)
        self.roots = {}
        self.identities = {}  # (workspace, provider file ID) -> broker ID
        self.retired = set()
        self.links = {}       # broker ref -> adapter ref
        self.catalog = {}     # (space, file ID, provider revision) -> broker ref
        self.submissions = {} # unconfirmed edits survive a retry within this process
        self.issues = {}
        self.checked_at = {}
        self.witness = {}
        self.filed_check = self.checked
        worker = Context("synthetic-provider-sync", owner=owner, purpose="sync")
        approved = {
            "Planning": Folder("synthetic-app","Files","planning","MiniMoi/planning-studio","Planning"),
            "Professional": Folder("synthetic-app","Files","professional",
                                   "MiniMoi/minimoi-private/professional/Cases","Professional"),
        }
        for space, folder in approved.items():
            self.grant(worker.actor,space,{"read"},purpose=worker.purpose)
            transport = SimulatedAppFolder(folder)
            self.roots[space] = AppFolder(folder, transport, self, worker,
                                         sqlite3.connect(":memory:"), approved=approved)
            for v in self.versions.values():
                if v.space == space and not v.commit:
                    event = transport.emit(v.file,self._relative(space,v.path),v.data)
                    self.identities[space,v.file] = v.file
                    self.catalog[space,v.file,event.rev] = v.ref
            self._refresh(space)

    @staticmethod
    def _relative(space, path):
        return path.removeprefix("Cases/") if space == "Professional" else path

    def close(self):
        for root in self.roots.values():
            root.db.close()

    def _refresh(self, space):
        root = self.roots[space]
        root.poll()
        if root.alert:
            self.issues[space] = root.alert
            return
        # Publish only the complete transaction, retaining immutable references.
        for fid, rev, ref, raw, data in root.db.execute(
                "SELECT fid,rev,ref,metadata,payload FROM versions ORDER BY seq"):
            key = (space,fid,rev)
            if key in self.catalog:
                if self.catalog[key] is not None:
                    self.links[self.catalog[key]] = ref
                continue
            meta = json.loads(raw)
            identity = (space,fid)
            if identity not in self.identities:
                self.identities[identity] = self.new_id()
            logical = self.identities[identity]
            if meta["deleted"]:
                # Never retire a filed snapshot or another provider's namesake.
                self.retired.add(identity)
                self.heads.pop((logical,False),None)
                self.catalog[key] = None
                continue
            if identity in self.retired:
                self.issues[space] = "identity-unverified"
                return
            path = meta["path"].removeprefix(root.folder.root+"/")
            if space == "Professional":
                path = "Cases/"+path
            ancestor = meta["conflict_of"] or (fid,meta["parent"])
            parent = self.catalog.get((space,*ancestor)) or ""
            old = self.versions.get(parent)
            if meta["conflict_of"] and not parent:
                self.issues[space] = "ancestry-unverified"
                return
            kind = "Conflict" if meta["conflict_of"] else old.kind if old else "Working"
            sources = (parent,) if meta["conflict_of"] else old.sources if old else ()
            v = self.add(space,path,data,kind=kind,file=logical,parent=parent,
                         sources=sources,alias=old.alias if old else "")
            self.catalog[key] = v.ref
            self.links[v.ref] = ref
        self.issues.pop(space,None)
        self.checked_at[space] = root.db.execute("SELECT refreshed FROM checkpoint").fetchone()[0]

    def prepare(self, ctx):
        """An explicit search or open performs a foreground fixture refresh."""
        self.witness.clear()
        if not self.online:
            raise Gap
        for space, root in self.roots.items():
            if self.allowed(ctx,space):
                self._refresh(space)
                if space not in self.issues:
                    self.witness[space] = root._epoch()
        self.checked = self.filed_check = time()

    def search(self, ctx, q="", **filters):
        rows = super().search(ctx,q,**filters)
        if q:
            # Keep a working draft and its filed sibling together above attachments.
            rows.sort(key=lambda row: row["kind"] in ("Attachment","Export","Handoff"))
        return rows

    def validate(self, ctx):
        for space, epoch in self.witness.items():
            self.roots[space]._finish(ctx,epoch)

    def sources(self, ctx):
        items = []
        for space in self.roots:
            if self.allowed(ctx,space):
                items.append(dict(space=space,source="Dropbox",checked=self.checked_at.get(space),
                                  issue=self.issues.get(space)))
        if self.allowed(ctx,"Planning"):
            items.append(dict(space="Planning",source="GitHub",checked=self.filed_check,issue=None))
        return items

    def read(self, ctx, ref):
        v = super().read(ctx,ref)
        if not v.commit:
            if v.space not in self.roots or v.space in self.issues or ref not in self.links:
                raise PermissionError
            if self.roots[v.space].read(ctx,self.links[ref]) != v.data:
                raise Gap
        return v

    def describe(self, ctx, ref, opened=False):
        row = super().describe(ctx,ref,opened)
        v = self.versions[ref]
        row.update(source="GitHub" if v.commit else "Dropbox",
                   checked=self.filed_check if v.commit else self.checked_at[v.space],
                   revision=v.commit or v.revision)
        return row

    def save(self, ctx, op, data, base="", *, confirm=None):
        """Conditional fixture write. A receipt requires verified provider readback."""
        with self.lock:
            old = self.read(ctx,base)
            space = old.space
            root = self.roots[space]
            if (old.commit or not old.path.endswith((".md",".txt")) or old.file in self.pending
                    or not self.writable or not self.allowed(ctx,space,"revise")):
                raise PermissionError
            key = (ctx,op)
            signature = (base,sha256(data).digest())
            if key in self.submissions:
                previous, event = self.submissions[key]
                if signature != previous:
                    raise ValueError("Operation mismatch")
            else:
                conflict = self.heads[old.file,False] != base
                path = self._relative(space,old.path)
                _, fid, provider_rev = next(k for k,r in self.catalog.items() if r == base)
                ancestor = None
                if conflict:
                    ancestor = (fid,provider_rev)
                    fid = self.new_id()
                    path = f"Review/{fid}-{PurePosixPath(path).name}"
                self.validate(ctx)
                if confirm is None or confirm() != ctx or not self.allowed(ctx,space,"revise"):
                    raise PermissionError
                event = root.transport.conditional_emit(root.cursor,fid,path,data,ancestor)
                self.submissions[key] = signature,event
            self._refresh(space)
            if space in self.issues:
                raise Gap
            ref = self.catalog[space,event.file_id,event.rev]
            v = self.read(ctx,ref)
            if v.data != data or confirm is None or confirm() != ctx:
                raise PermissionError
            if key not in self.requests:
                self.versions[ref] = replace(v,author=ctx.actor)
                self.requests[key] = signature,ref
                self.history.append(((ctx.actor,ctx.chat,ctx.private),ref))
                self.audit.append((time(),ctx.actor,ref,"verified"))
            return self.read(ctx,ref)
