"""App-folder Dropbox transport. Token stays in a host file; never logged.

Enrollment proves account, folder id, Apps/<app> path, app-only scope,
private parents, and no shared links. Incomplete revision history is a
coverage gap (fail closed). No backup writes and no private-file copy.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from .dropbox_adapter import Access, Coverage, CursorExpired, Folder, Gap, Page, Revision
from .register import ALLOWED_APP, ALLOWED_ROOTS, api_path

API = "https://api.dropboxapi.com/2/"
CONTENT = "https://content.dropboxapi.com/2/"


def _complete_private_links(data):
    """Empty sharing list is proof only when the page is complete."""
    if not isinstance(data, dict) or not isinstance(data.get("links"), list):
        return False
    if data.get("has_more") is True or data.get("cursor"):
        return False
    return data["links"] == []


class DropboxLive:
    def __init__(self, token: str, *, post=None):
        if not isinstance(token, str) or not token or any(c.isspace() for c in token):
            raise PermissionError
        self._token = token
        self._post = post or _post

    def _rpc(self, method, payload):
        body, _hdr = self._post(API + method, self._token, payload, content=False)
        try:
            data = json.loads(body.decode())
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise Gap from exc
        if not isinstance(data, dict):
            raise Gap
        if data.get("error_summary", "").startswith("reset"):
            raise CursorExpired
        return data

    def enroll(self, folder):
        account = self._rpc("users/get_current_account", {})
        if account.get("account_id") != folder.account:
            raise PermissionError
        meta = self._rpc("files/get_metadata", {"path": api_path(folder), "include_deleted": False})
        if (meta.get(".tag") != "folder" or meta.get("id") != folder.folder_id
                or meta.get("sharing_info")):
            raise PermissionError
        links = self._rpc("sharing/list_shared_links", {"path": api_path(folder), "direct_only": True})
        if not _complete_private_links(links):
            raise PermissionError
        return self.access(folder, None)

    def discover(self, account: str, app: str = ALLOWED_APP):
        """List the two v0.6 folder ids. Does not grant agents or copy files."""
        info = self._rpc("users/get_current_account", {})
        if info.get("account_id") != account:
            raise PermissionError
        found = {}
        for root, workspace in ALLOWED_ROOTS.items():
            folder = Folder(account, app, "id:pending", root, workspace)
            meta = self._rpc("files/get_metadata", {"path": api_path(folder), "include_deleted": False})
            ident = meta.get("id")
            if meta.get(".tag") != "folder" or not isinstance(ident, str) or not ident.startswith("id:"):
                raise PermissionError
            if meta.get("sharing_info"):
                raise PermissionError
            links = self._rpc("sharing/list_shared_links", {"path": api_path(folder), "direct_only": True})
            if not _complete_private_links(links):
                raise PermissionError
            found[workspace] = {"root": root, "folder_id": ident}
        return {"account": account, "app": app, "workspaces": found}

    def access_epoch(self, folder):
        a = self.access(folder, None)
        return json.dumps([a.physical_app_path, a.app_only, a.parents_private,
                           a.links_absent, a.effective_access, folder.folder_id], sort_keys=True)

    def access(self, folder, file_id):
        path = {"path": "id:" + file_id.split(":", 1)[-1]} if file_id else {"path": api_path(folder)}
        meta = self._rpc("files/get_metadata", {**path, "include_deleted": False})
        if meta.get("sharing_info"):
            raise PermissionError
        links = self._rpc("sharing/list_shared_links", {**path, "direct_only": True})
        if not _complete_private_links(links):
            raise PermissionError
        if file_id and meta.get("id") != (file_id if file_id.startswith("id:") else "id:" + file_id):
            raise PermissionError
        physical = "Apps/" + folder.app
        return Access(folder, physical, True, True, True, True)

    def list_folder(self, folder, cursor):
        if cursor:
            data = self._rpc("files/list_folder/continue", {"cursor": cursor})
        else:
            data = self._rpc("files/list_folder", {
                "path": api_path(folder), "recursive": True, "include_deleted": True,
                "include_mounted_folders": False, "limit": 100,
            })
        entries = tuple((e["id"], e.get("rev") or "deleted") for e in data.get("entries") or ()
                        if e.get("id") and e.get(".tag") in ("file", "folder", "deleted"))
        nxt = data.get("cursor")
        if not nxt:
            raise Gap
        yield Page(entries, nxt, bool(data.get("has_more")))
        while data.get("has_more"):
            data = self._rpc("files/list_folder/continue", {"cursor": nxt})
            nxt = data.get("cursor")
            if not nxt:
                raise Gap
            more = tuple((e["id"], e.get("rev") or "deleted") for e in data.get("entries") or ()
                         if e.get("id") and e.get(".tag") in ("file", "folder", "deleted"))
            yield Page(more, nxt, bool(data.get("has_more")))

    def coverage(self, folder, start, end):
        """Polling is not retention proof. Always incomplete until a journaled witness exists."""
        seen = {}
        matched = False
        for page in self.list_folder(folder, start):
            for fid, rev in page.entries:
                seen.setdefault(fid, []).append(rev)
            if page.cursor == end:
                matched = True
                break
        if not matched:
            return Coverage(start, end, {}, False)
        chains = {fid: tuple(revs) for fid, revs in seen.items()}
        return Coverage(start, end, chains, False)

    def list_revisions(self, folder, file_id, end):
        data = self._rpc("files/list_revisions", {
            "path": file_id if str(file_id).startswith("id:") else "id:" + file_id,
            "mode": "id", "limit": 100,
        })
        if data.get("is_deleted") and not data.get("entries"):
            return []
        if data.get("is_deleted") is None and "entries" not in data:
            raise Gap
        out = []
        parent = None
        for entry in reversed(data.get("entries") or ()):
            rev = entry.get("rev")
            ident = entry.get("id") or file_id
            path = (folder.root + "/" + (entry.get("path_display") or "").lstrip("/"))
            if entry.get("path_display", "").startswith("/"):
                # App-folder path_display is /planning-studio/...; logical root already has MiniMoi.
                rel = entry["path_display"].lstrip("/")
                prefix = folder.root[len(folder.app) + 1:] + "/"
                path = folder.root + "/" + rel[len(prefix):] if rel.startswith(prefix) else folder.root + "/" + rel
            raw = entry.get("content_hash") or ""
            deleted = entry.get(".tag") == "deleted"
            digest = raw if len(raw) == 64 else ""
            out.append(Revision(ident, rev, parent, path,
                                0 if deleted else int(entry.get("size") or 0),
                                digest, deleted))
            parent = rev
        return list(reversed(out))

    def pages(self, folder, cursor):
        """Current state of one enrolled folder, a page at a time: (entries, cursor, has_more).

        Guarantees every entry is the provider's own metadata object, untouched, and that each page names the
        cursor that follows it. Refuses (Gap) a page without a cursor. Unlike list_folder above it keeps the path,
        size, hash and times, and it keeps deletions, which carry no id. Read only.
        """
        if cursor:
            data = self._rpc("files/list_folder/continue", {"cursor": cursor})
        else:
            data = self._rpc("files/list_folder", {
                "path": api_path(folder), "recursive": True, "include_deleted": True,
                "include_mounted_folders": False, "limit": 2000,
            })
        while True:
            entries, nxt = data.get("entries"), data.get("cursor")
            if not isinstance(entries, list) or not isinstance(nxt, str) or not nxt:
                raise Gap
            more = data.get("has_more") is True
            yield tuple(e for e in entries if isinstance(e, dict)), nxt, more
            if not more:
                return
            data = self._rpc("files/list_folder/continue", {"cursor": nxt})

    def fetch(self, rev):
        """Bytes of one exact revision, with the provider's metadata for it. Read only."""
        if not isinstance(rev, str) or not rev or any(c.isspace() for c in rev):
            raise Gap
        body, hdr = self._post(CONTENT + "files/download", self._token, None, content=True,
                               arg={"path": "rev:" + rev})
        try:
            meta = json.loads(hdr)
        except (TypeError, json.JSONDecodeError) as exc:
            raise Gap from exc
        if not isinstance(meta, dict) or not isinstance(body, bytes):
            raise Gap
        return meta, body

    def download(self, folder, file_id, rev):
        body, hdr = self._post(CONTENT + "files/download", self._token, None, content=True,
                               arg={"path": "rev:" + rev})
        try:
            meta = json.loads(hdr)
        except (TypeError, json.JSONDecodeError) as exc:
            raise Gap from exc
        ident = meta.get("id")
        got = meta.get("rev")
        if ident != file_id or got != rev:
            raise Gap
        return ident, got, body


def _post(url, token, payload, *, content, arg=None):
    if not url.startswith("https://api.dropboxapi.com/") and not url.startswith("https://content.dropboxapi.com/"):
        raise PermissionError
    data = b"" if content else json.dumps(payload or {}).encode()
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Authorization", "Bearer " + token)
    if content:
        req.add_header("Dropbox-API-Arg", json.dumps(arg or {}))
    else:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            result = resp.read()
            result_hdr = resp.headers.get("Dropbox-API-Result") if content else "{}"
    except urllib.error.HTTPError as exc:
        text = exc.read()[:200]
        if b"reset" in text:
            raise CursorExpired from None
        raise OSError("dropbox-http") from None
    except urllib.error.URLError as exc:
        raise OSError("dropbox-unreachable") from exc
    return result, result_hdr or "{}"
