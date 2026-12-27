"""INIT-2026-0036. Domain boundary for owner-directed saves and fresh conversations.

The host binds one owner Library per installation/environment. Hold the host
admission lock across these calls and delivery. Never take rights from text.
"""
from dataclasses import asdict
from hashlib import sha256

from core import names, platform_ids
from core.domain_operations.curator_returns import Source, Save
from core.domain_operations.curator_search import LibraryInput, recall
from core.domain_operations.first_save import SaveRequest, SavedItem, curator_record
from core.domain_operations.return_context import Conversation
from . import preferences_store as prefs
from .library_intake import canonical_url, need, words


def _read(record):
    raw = record["save"]
    source = Source(**raw["source"])
    item = SavedItem(Save(**{**raw, "source": source}), Conversation(**record["origin"]),
                     record["saved_at"], record["fingerprint"])
    save = item.save
    request = SaveRequest(item.origin, source, save.operation_id, save.turn_id, save.reason, save.work_id)
    return curator_record(request, item, saved_at=item.saved_at)


def _groups(data):
    for day in data["feedback_history"].values():
        for kind in ("saved", "liked"):
            for row in day.get(kind, ()):
                records = row.get("partner_saves", {})
                if not records:
                    continue
                items = tuple(_read(record) for record in records.values())
                source = items[0].save.source
                need(all(i.save.source == source for i in items), "library_source_conflict")
                need(source.article_id == (row.get("article_id") or row["url"]) and
                     source.url == row["url"], "library_source_changed")
                yield source, row, items


class PartnerLibrary:
    def __init__(self, intake, *, installation, environment, allowed, findings):
        self.intake = intake
        self.scope = (installation, environment, names.principal())
        self.allowed = allowed
        self.findings = findings

    def _check(self, origin, action):
        need((origin.installation, origin.environment, origin.principal) == self.scope,
             "library_wrong_scope")
        platform_ids.parse(origin.conversation_id, "cnv")
        need(self.allowed(origin, action) is True, "library_refused")

    def save(self, origin, *, operation_id, turn_id, url, reason, title=None, work_id=None):
        self._check(origin, "save")
        need(words(operation_id, 160) and operation_id.strip(), "library_operation_invalid")
        need(words(reason, 4000) and reason.strip(), "library_reason_required")
        key = sha256(operation_id.encode()).hexdigest()
        canonical = canonical_url(url)

        def request(source):
            return SaveRequest(origin, source, operation_id, turn_id, reason, work_id)

        with prefs.locked(self.intake.path):
            data = prefs.load(self.intake.path)
            # A removed row must never be reconstructed from a stale intake receipt.
            if key in data.get("owner_library_operations", {}):
                for source, row, items in _groups(data):
                    if key not in row["partner_saves"]:
                        continue
                    prior = _read(row["partner_saves"][key])
                    need(canonical_url(source.url) == canonical and
                         row["partner_saves"][key]["title"] == title, "library_request_changed")
                    item = curator_record(request(source), prior, saved_at=prior.saved_at)
                    self._check(origin, "save")
                    need(self.allowed(origin, source) is True and self.allowed(origin, item) is True
                         and self.allowed(origin, item.save) is True, "library_refused")
                    prefs.confirm(self.intake.path, data.original_sha256)
                    return item.reference
                raise ValueError("Original save unavailable")

            def attach(snapshot, row, now):
                nonlocal result
                records = row.setdefault("partner_saves", {})
                if records:
                    source = _read(next(iter(records.values()))).save.source
                else:
                    source = Source(origin.installation, origin.environment, platform_ids.make("lib"),
                                    row.get("article_id") or row["url"], row["url"])
                need((source.article_id, source.url) == (row.get("article_id") or row["url"], row["url"]),
                     "library_source_changed")
                item = curator_record(request(source), None, saved_at=now)
                self._check(origin, "save")
                need(self.allowed(origin, source) is True, "library_refused")
                records[key] = dict(asdict(item), title=title)
                result = item.reference

            result = None
            self.intake._capture(attach, principal=origin.principal, on_record=True,
                                 operation_id=operation_id, url=url, title=title)
            need(result is not None, "library_receipt_conflict")
            return result

    def get(self, origin, query):
        self._check(origin, "read")
        with prefs.locked(self.intake.path):
            data = prefs.load(self.intake.path)
            groups = []
            for source, row, items in _groups(data):
                if ((source.installation, source.environment) != self.scope[:2]
                        or self.allowed(origin, source) is not True):
                    continue
                groups.append(LibraryInput(source, row.get("title") or source.url,
                                           items, (row,), ()))
            match = recall(origin, query, tuple(groups), allowed=self.allowed)
            if not match or not match.occasions:
                return None
            source = match.evidence.source
            # Read existing findings only for the selected source. Never run research.
            group = next(g for g in groups if g.source == source)
            enriched = LibraryInput(source, group.title, group.items, group.rows,
                                    tuple(self.findings(source)))
            result = recall(origin, query, (enriched,), allowed=self.allowed)
            self._check(origin, "read")
            prefs.confirm(self.intake.path, data.original_sha256)
            return result if result and result.occasions else None
