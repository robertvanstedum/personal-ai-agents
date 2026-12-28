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
from .library_intake import IntakeRefused, canonical_url, need, words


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

    def save(self, origin, **fields):
        """Keep the reference-only interface for callers without a signed receipt."""
        item, _ = self.save_with_receipt(origin, **fields)
        return item.reference

    def save_with_receipt(self, origin, *, operation_id, turn_id, url, reason, title=None, work_id=None):
        """Recover the original timestamp and save ID only for an exact authorized retry."""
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
                    return item, True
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
                result = item, False

            result = None
            self.intake._capture(attach, principal=origin.principal, on_record=True,
                                 operation_id=operation_id, url=url, title=title)
            need(result is not None, "library_receipt_conflict")
            return result

    def _candidates(self, data, origin):
        # A prior page comment belongs to the article, never to a later save.
        # Pair only identical native IDs and URLs. Leave conflicts separate.
        linked = {}
        for source, _, items in _groups(data):
            key = (source.article_id, source.url)
            if key in linked and linked[key] != (source, items):
                raise ValueError("Which source did you mean?")
            linked[key] = source, items
        rows = {}
        for day in data["feedback_history"].values():
            for kind in ("liked", "saved"):
                for row in day.get(kind, ()):
                    article, url = row.get("article_id"), row.get("url")
                    if not isinstance(url, str) or not url:
                        continue
                    if not article and not row.get("partner_saves"):
                        continue
                    try:
                        canonical_url(url)
                    except IntakeRefused:
                        continue
                    key = (article or url, url)
                    rows.setdefault(key, []).append(dict(row, article_id=key[0]))
        for (article, url), entries in rows.items():
            linked_row = linked.get((article, url))
            if linked_row:
                source, items = linked_row
            else:
                # Legacy identity stays local. A read must not allocate a platform ID.
                source = Source(*self.scope[:2], article, article, url)
                items = ()
            if ((source.installation, source.environment) == self.scope[:2]
                    and self.allowed(origin, source) is True):
                yield LibraryInput(source, entries[0].get("title") or url, items, tuple(entries), ())

    def get(self, origin, query):
        """Read the current visible evidence, including page-only comments, without fetching."""
        self._check(origin, "read")
        with prefs.locked(self.intake.path):
            data = prefs.load(self.intake.path)
            groups = tuple(self._candidates(data, origin))
            if isinstance(query, str) and query.strip().lower().startswith(("https://", "http://")):
                # URL paths and queries may be case-sensitive. Never substitute a
                # longer lookalike URL when the requested source is unavailable.
                target = canonical_url(query.strip())
                groups = tuple(g for g in groups if canonical_url(g.source.url) == target)
                if len(groups) == 1:
                    query = groups[0].source.url
                elif groups:
                    raise ValueError("Which source did you mean?")
            match = recall(origin, query, groups, allowed=self.allowed)
            if not match:
                return None
            source = match.evidence.source
            group = next(g for g in groups if g.source == source)
            if group.items and not match.occasions:
                return None
            enriched = LibraryInput(source, group.title, group.items, group.rows,
                                    tuple(self.findings(source)))
            result = recall(origin, query, (enriched,), allowed=self.allowed)
            self._check(origin, "read")
            prefs.confirm(self.intake.path, data.original_sha256)
            if not result or (not result.occasions and (group.items or not result.evidence.comments)):
                return None
            return result
