```
Initiative:   INIT-2026-0036 Multidimensional MiniMoi
Serves:       START_1_5_RETURNS_v0.3.md v0.3 and OWNER_1_5_CURATOR_COMMENTS_2026-12-26.md
Purpose:      Recover owner-directed Library saves and prior page comments from either partner.
Departs:      Nothing
Supersedes:   None
Status:       Isolated implementation · Codex · 27 December 2026
```

# Curator partner link

This increment is off. No service imports the blueprint at startup. Only a disposable, single-process dev or staging receiver is supported. It uses the existing signed version 2 client and authenticator, a 33-second startup quarantine, a dedicated Curator registry and current per-seat Library grants. The host must supply its own live record and owner-turn checks. A key, ID or quoted URL grants no access.

The host supplies the retained choice from one owner turn. The adapter checks it against those words, rejects scrubbed material and partial URLs, binds stable conversation and turn IDs and checks the live choice before and after transport. A save accepts one URL and a reason. Each asking turn has one operation. Retry the same turn after a lost response. A different reason on a later turn creates another save. The receipt names the saved occasion and records that the source was not fetched.

The two POST paths under /internal/domain-api/v1/curator/library are /saves (change) and /query (question). Each takes its own right, curator.library.save or curator.library.read. A question returns the URL, authorized reasons and original turn references, comments with available attribution and dates, and supplied current findings with dates. An empty findings list makes no research claim. The receiver has no tool to start research. A title fragment matching multiple visible sources requests clarification. URL queries use the full canonical URL.

A page comment can be returned before the first partner save. Native article identity and URL must agree. No ID or save is allocated for a read. Historical signals and preference learning are untouched.

Before real use, connect trusted host choices and record authority, bind the existing Curator research reader, provision separate private keys and single-receiver ownership, and verify the separate access prerequisite. No real-data activation is authorized. Exercise tests/test_curator_partner_http.py for both directions, loss and retry, read-only retrieval, attribution, filtering and withdrawal.
