# MC searches the Vault (#594)

Design: planning `initiatives/INIT-2026-0007-interaction-vision/partner-interaction-2026-11-13/DESIGN_MC_VAULT_SEARCH_2026-11-14.md`.

```
 shelf ─┬─► full index (vault-apply / dev feed) ──► vault-ask       ◄── CoS hook (grant production-mc)      unchanged
        └─► MC index (access rules, index time) ──► vault-ask-mc    ◄── portal tools door ◄── MC: minimoi_vault_search
```

- **MC index:** `core/memory_index/mc_index.py` builds it with the access rules (`core/memory_index/career_filter.py`). See "What Master Craftsman can see" below.
- **vault-ask-mc:** `core.memory_ask.service --require-profile mc`. It answers only from an index whose metadata names `profile=mc` and a filter digest; anything else gets `503 index_unfiltered`. Its registry `agents-mc.json` holds only grant `mc`.
- **The tool:** `minimoi_vault_search` (tier 1, read, taints the turn) runs in the portal (`core/mc_tools/vault_search.py`). It needs `MINIMOI_MC_VAULT_ASK_URL` (internal `http://<container>:<port>` only) and the token file `MINIMOI_MC_VAULT_ASK_TOKEN_FILE` (default `/run/secrets/mc/vault-ask-mc-token`, owner-only).

## What Master Craftsman can see

**Now: everything in the Vault,** Chief of Staff conversations and career material included, the same as Chief of Staff. The owner decided this on 7 December 2026 for this instance: both are partners.

| Date | Decision |
|---|---|
| 14 November 2026 | Career words filtered out, Chief of Staff conversations kept out ("restrict now and open later if needed") |
| 15 November 2026 | Career filter removed on production |
| 7 December 2026 | Chief of Staff conversations opened too. No limits for now |

What does not change with these rules:
- Conversations marked private never enter the Vault, so neither partner finds them there.
- Master Craftsman's writes to public GitHub need the owner's exact approval each time.

The index stays separate, with its own service and token, so limits can return without building anything. One small difference from Chief of Staff's search remains: for a decision that was later replaced, Master Craftsman's result says so but does not attach the newer passage (`search.py`, `successor`). It can search for that passage.

**The rules files** (same schema; `config/vault/`):
- `career_filter.default.json`: no limits. Staging reads this one.
- `career_filter.restricted.json`: the limits of 14 November, kept ready.
- Production reads its own copy, `/opt/minimoi/vault-mc/rules.mc.json` (the cron's `--rules`), merged with the private file below.

### Limit it again, or set up an instance that needs separation

1. **Choose the limits.** `exclude_providers: ["minimoi-cos"]` keeps Chief of Staff conversations out. `terms` drops turns that match words. `exclude_records` holds single conversations. `career_filter.restricted.json` has the first two filled in.
2. **In the repository,** in one change:
   - Put those rules in `career_filter.default.json`.
   - Set `expect_digest` of the `mc-vault` route in `config/services.json` to the new digest. A test fails until the two agree. If the host's private file holds names, take the digest from "With private names on the host" below. Otherwise print it with:
     `python -c "from core.memory_index import career_filter as c; print(c.load().digest[:12])"`
   - Say what is left out in the `minimoi_vault_search` description (both copies of `tools.json`).
3. **Release it:** staging first, then production (a full release: it carries both the portal image, whose rules the weekly check reads, and the host's copy of `services.json`, which holds `expect_digest`), then Master Craftsman's image for the new description. Staging limits its own index from this point.
4. **On the production host:** put the same rules in `/opt/minimoi/vault-mc/rules.mc.json` (root, 0600). This is what limits production. The next index run (every 15 minutes) sees the new digest and rebuilds the whole index. The old index keeps answering until the new one is complete, so the limit takes effect only when `vault_mc_index.log` shows `"swapped": true`.
   - **If it is urgent,** do this step first. It limits production without a release.
   - **The weekly check** (`fn-mc-vault`, Mondays from 16:00 UTC) compares the published index with the released digest. It passes before either change and after both. If it runs when only one of them is live (the new index swapped in, or step 3 released), it fails with `career_filter_changed` and stays red until its next run.
5. **Check:** `fn-mc-vault` passes, and a phrase from a conversation that should be out is not found. The weekly check compares the digest and probes one fixed career question, so limits on other subjects need that second test by hand.
6. **The public descriptions** (`README.md`, `ARCHITECTURE.md`, `OPERATIONS.md`) say what Master Craftsman can search: update them once the change is proven.

**With private names on the host** (`career_filter.private.json` is not empty), the digest covers them too, so the repository cannot compute it. Before step 2:

1. Write the complete new rules to a draft on the production host, `/opt/minimoi/vault-mc/rules.mc.next.json` (root, 0600). If the names change too, draft them the same way as `career_filter.private.next.json` and use that name in the command. The index runs do not read the drafts. The live files and `vault_mc_index.log` still give the old digest.
2. Print the digest of the draft and the names, as root on that host:
   ```
   docker run --rm --network none --read-only --cap-drop ALL -v /opt/minimoi/vault-mc:/vault-mc:ro "$(docker inspect minimoi-portal --format '{{.Image}}')" python -c "from core.memory_index import career_filter as c; print(c.load('/vault-mc/rules.mc.next.json', '/vault-mc/career_filter.private.json').digest[:12])"
   ```
3. In step 2 above, use that value as `expect_digest`, and change `test_the_weekly_check_expects_the_default_rules` to expect it. The names stay on the host; only the digest goes into the repository.
4. In step 4 above, move the drafts over the live files instead of writing the rules again.

`career_filter.default.json` must then hold at least one limit of its own. The weekly check reads only that file, not the private names: if it limits nothing, any conversation the names hold back fails the check with `records_held_back`.

What the rules cannot do: they limit the search, not what Master Craftsman already read or was told in a conversation. They also do not limit Chief of Staff, whose search reads the full index. Full separation between people or companies needs separate instances, each with its own Vault.

## Private rules file

Same schema as the default file: `{"schema": "minimoi.career-filter.v1", "terms": [...], "exclude_providers": [], "exclude_records": []}`.

- **Terms** are regex fragments, matched case-insensitively as whole words.
- **Merging with the rules file** (production: `rules.mc.json`; staging: the default file): lists are united, `record_threshold` and `record_fraction` take the lower value, `turn_window` the wider.
- **Permissions:** root-owned, mode 0600. A file readable by group or others is refused (`filter_insecure`).
- Production's private file has been empty since 15 November 2026. `--require-private` still needs the file to exist.

## Dev bring-up

1. **Images:** build the portal image and MC's image from this commit. MC's image carries the new `openclaw.json` and the plugin's `tools.json`.
2. **Feed:** add `--mc-index-path <data>/memory-index/memory-mc.sqlite` to the `dev-memory-feed` run, plus `--career-rules-private <file>` if Dev has a private rules file. The feed report's `mc_index.code` should read `ok`. A failed MC build never fails the feed.
3. **MC's Ask:** start a second Dev vault container from the same image and mounts as `minimoi-dev-vault`, with `-e DEV_VAULT_PROFILE=mc`, named `minimoi-dev-vault-mc`. It serves port 8772. Put it on a network the **portal** is on and MC's agent is not, for example `minimoi-staging_default`.
4. **Grant:** run this at an interactive terminal; it refuses under a pipe or script:
   `docker exec -it minimoi-dev-vault-mc python -m core.memory_ask.agents_cli --registry /vault/memory-ask/agents-mc.json add mc --raw`.
   Write the printed token to the file the Dev portal sees as `/run/secrets/mc/vault-ask-mc-token`, mode 0600, owned by the portal's user.
5. **Portal:** set `MINIMOI_MC_VAULT_ASK_URL=http://minimoi-dev-vault-mc:8772` in the Dev portal's env.
6. **Policy:** Dev's installed policy needs the `vault_search_v1` rule (copy it from `services/mc_operations/policy/mc-policy.example.json`) plus a fresh authority record.
7. **Restart:** recreate the portal and restart `mc-agent`. Availability should show `minimoi_vault_search` enabled.

## Dev checks

1. **MC cites source and date.** Ask MC something only the Vault knows, for example a topic from a Dev MC or CoS conversation. MC calls `minimoi_vault_search` and cites the source and date. The portal log shows `mc tool minimoi_vault_search -> done/vault_read`.
2. **Only when the rules limit career material: it stays out of MC's reach.** In a Dev **MC** conversation, write a career line between two ordinary ones, for example "rewrite my resume for the recruiter call". After the next feed run (5 minutes):
   - CoS's Ask finds it: `minimoi-dev-vault`, grant `production-mc`.
   - MC's search does not find it: ask MC to search "recruiter resume", and the result is empty. A line two or more turns away from the career line is still found.
   - Directly: `POST http://minimoi-dev-vault-mc:8772/v1/ask` with MC's token returns no passage.
3. **CoS's conversations are in MC's index.** A phrase from a Dev CoS conversation is found by CoS's Ask and by MC's. (With `minimoi-cos` excluded: not by MC's.)
4. **CoS's search is unchanged.** Run the same query against `minimoi-dev-vault` before and after this release; the results are identical.
5. **The profile guard works.** Point `minimoi-dev-vault-mc` at the full index by mistake (`--index .../memory.sqlite`). Every request answers `503 index_unfiltered`.

## Production activation (on Robert's word; production writes)

1. **Folders:** `install -d -m 0700 /opt/minimoi/vault-mc /opt/minimoi/vault-mc/index /opt/minimoi/vault-mc/memory-ask`. Write the rules `/opt/minimoi/vault-mc/rules.mc.json` (a copy of the default file) and the private rules file `/opt/minimoi/vault-mc/career_filter.private.json` (both 0600).
2. **First build,** then cron (root, every 15 minutes, offset from vault-apply):
   ```
   7,22,37,52 * * * * docker run --rm --network minimoi-vault-embed --read-only --cap-drop ALL --security-opt no-new-privileges:true --tmpfs /tmp:size=16m -v /opt/minimoi/vault:/vault:ro -v /opt/minimoi/vault-mc:/vault-mc "$(docker inspect minimoi-portal --format '{{.Image}}')" python -m core.memory_index.mc_index build --embedder-url http://vault-embedder:11434 --shelf /vault/current/shelf --release-from /vault/current --out /vault-mc/index/memory-mc.sqlite --rules /vault-mc/rules.mc.json --private /vault-mc/career_filter.private.json --require-private >> /opt/minimoi/logs/vault_mc_index.log 2>&1
   ```
3. **Grant:** at an interactive terminal:
   `docker run --rm -it -v /opt/minimoi/vault-mc/memory-ask:/r <portal image> python -m core.memory_ask.agents_cli --registry /r/agents-mc.json add mc --raw`.
   Write the token to `/opt/minimoi/mc/portal/vault-ask-mc-token` (root 0600).
4. **Start the service:** add `vault-mc` to `COMPOSE_PROFILES`, set `MINIMOI_MC_VAULT_ASK_URL=http://vault-ask-mc:8772` in `/opt/minimoi/.env`, start `vault-ask-mc`, recreate the portal. Later portal releases recreate `vault-ask-mc` beside it (`deploy_scoped_release.sh`).
5. **Policy:** `deploy_mc_container_ec2.sh approve-policy "<Robert's words>"` for revision `mc-prod-20261114-web-fetch-vault-search` (one approval covers #589's web fetch rule and this one).

## CoS's held records in production (`unknown_provider`)

- **Cause** (hypothesis from the 13 Nov check; confirm in `/opt/minimoi/logs/vault_apply.log` and the index's `records` table): vault-apply's cron names a fixed `--index-runner docker:portal@sha256:bf431eab…`. That image predates the `minimoi-cos` provider. Also, an unchanged held file was never looked at again.
- **Fix in code:**
  - `--index-runner docker-container:minimoi-portal` resolves the running portal's image on each run.
  - The indexer re-checks records held as `unknown_provider` or `awaiting_reprocess`.
- **At release, once (a production write):**
  1. Change the cron line's runner to `docker-container:minimoi-portal`.
  2. Run the existing cron command once by hand with `--rebuild-index` added.
  3. Check that the index's `records` table holds no `minimoi-cos` row with `state='held'`, and that CoS finds one of her own conversations.
