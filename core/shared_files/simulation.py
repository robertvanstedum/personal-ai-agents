"""In-memory provider only. No SDK or external transport."""
from hashlib import sha256

from .dropbox_adapter import Access, Coverage, CursorExpired, Gap, Page, Revision


class SimulatedAppFolder:
    """Change pages coalesce edits. An independent submission journal witnesses coverage."""
    def __init__(self, folder):
        self.scope = Access(folder, "Apps/"+folder.app, True, True, True, True)
        self.events = []
        self.content = {}
        self.cursors = {}
        self.expired = set()
        self.omit = set()
        self.denied = set()
        self.history_available = True
        self.complete = True
        self.drop_last = False
        self.on_download = None
        self.corrupt = None
        self.requests = []

    def emit(self, fid, path, data, conflict=None):
        previous = next((v.rev for v in reversed(self.events) if v.file_id == fid), None)
        rev = "opaque-"+str(len(self.events)+1)
        v = Revision(fid,rev,previous,self.scope.folder.root+"/"+path,len(data or b""),
                     sha256(data).hexdigest() if data is not None else "",data is None,conflict)
        self.events.append(v)
        if data is not None:
            self.content[fid, rev] = data
        return v

    def conditional_emit(self, cursor, fid, path, data, ancestor):
        if self.cursors.get(cursor) != len(self.events):
            raise Gap
        return self.emit(fid,path,data,ancestor)

    def access_epoch(self, folder):
        return repr((self.scope, sorted(self.denied)))

    def access(self, folder, file_id):
        if file_id in self.denied:
            raise PermissionError
        return self.scope

    def list_folder(self, folder, cursor):
        self.requests.append(cursor)
        if cursor in self.expired:
            raise CursorExpired
        start = self.cursors[cursor] if cursor else 0
        heads = {v.file_id:v.rev for v in self.events[start:]}
        entries = list(heads.items())
        end = "cursor-"+str(len(self.events))
        self.cursors[end] = len(self.events)
        if len(entries)>1:
            yield Page((entries[0],),"intermediate",True)
            if self.drop_last:
                return
        yield Page(tuple(entries+entries),end,False)

    def coverage(self, folder, start, end):
        chains = {}
        for v in self.events[self.cursors.get(start,0):self.cursors[end]]:
            chains.setdefault(v.file_id,[]).append(v.rev)
        return Coverage(start,end,{k:tuple(values) for k,values in chains.items()},self.complete)

    def list_revisions(self, folder, file_id, end):
        if not self.history_available:
            raise OSError("simulated outage")
        return [v for v in reversed(self.events[:self.cursors[end]])
                if v.file_id==file_id and v.rev not in self.omit]

    def download(self, folder, file_id, rev):
        if self.on_download:
            self.on_download(file_id)
        data = self.content[file_id,rev]
        return self.corrupt or (file_id,rev,data)
