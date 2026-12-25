# MiniMoi specifications

Start here to find the live area specs, their intent, and the code or procedures to check when a change crosses an area. Handoffs link to an area entry. A delivery record should link to the spec at the revision it describes.

## Area map

This table also defines the proposed path-to-spec map for advisory checks. Covered paths are repository-relative. A trailing slash means the whole directory. A path can belong to multiple areas. The map describes documentation coverage; the application release classifier decides what deploys.

| Area | Purpose | Intent and build spec | Covered paths | Status |
| --- | --- | --- | --- | --- |
| [release-path](#release-path) | Test and promote the exact candidate safely | [Release path spec](release-path.md) | `.github/workflows/deploy.yml`, `.github/workflows/deploy-mc-agent.yml`, `.github/workflows/deploy-iotconnect.yml`, `.github/workflows/branch-guards.yml`, `.github/workflows/merge-note.yml`, `scripts/ci/`, `scripts/sync_docs.sh`, `scripts/operations/deploy_scoped_release.sh`, `scripts/operations/write_production_delivery_record.py`, `scripts/staging/beta_dev_deploy.py` | Starter |
| [master-craftsman-tools](#master-craftsman-tools) | Expose approved tools and trustworthy build and release evidence | [Master Craftsman tools spec](../core/mc_tools/SPEC.md) | `core/mc_tools/`, `minimoi_portal/guild_ui/mc_tools_wiring.py`, `scripts/operations/write_production_delivery_record.py` | Starter |
| [in-flight-notes](#in-flight-notes) | Show a line sent during a reply at once and answer it when the reply ends, on any runtime | [In-flight notes build spec](in-flight-notes.md) | `domains/cos/held_lines.py`, `domains/cos/history.py`, `domains/cos/templates/cos_ui.html`, `core/running_reply.py`, `minimoi_portal/guild_ui/static/js/mc_queue.js`, `minimoi_portal/guild_ui/static/js/mc_queue_words.js` | Draft, not yet reviewed |
| [guild-actions](#guild-actions) | One Actions table for the owner, Chief of Staff and Master Craftsman, seen from each partner's desk | [Guild Actions spec](guild-actions.md) | `domains/cos/in_flight.py`, `domains/cos/mc_actions.py`, `domains/cos/store/actions_v2.py`, `domains/cos/static/cos-in-flight.js`, `domains/cos/static/cos-work-cards.js`, `core/mc_tools/actions.py`, `minimoi_portal/guild_ui/actions_page.py`, `minimoi_portal/guild_ui/templates/guild_floor/actions.html` | Superseded before merge by the [Action Log](action-log.md). Not merged |
| [action-log](#action-log) | One list of actions and notes between the owner and any agent, kept by the partnership task service | [Action Log spec](action-log.md); how the path was chosen: [Action Log: which path](action-log-options.md) | None yet | Design for build. Step 1 proved on staging. Nothing built |

### Release path

See the [release path spec](release-path.md). This is the first area to flesh out before changing staging or production promotion.

### Master Craftsman tools

See the [Master Craftsman tools spec](../core/mc_tools/SPEC.md). This is the starting point for work affecting Master Craftsman's reading surface or tool authority.

### In-flight notes

See the [in-flight notes build spec](in-flight-notes.md). Read it before changing how either lead holds, shows or sends a line typed during a reply, or before giving an adapter the ability to take a line mid-reply.

### Guild Actions

See the [Guild Actions spec](guild-actions.md). The design is on hold while [Action Log: which path](action-log-options.md) is reviewed; read that first. Start here before changing either Actions page, the record's `desk` field, or what Master Craftsman may do to a row.

### Action Log

See the [Action Log spec](action-log.md). Start here before building any shared list of actions or notes, or anything that several agents read and change.

## Decisions and architecture

See [architecture decision records](../decisions/README.md) and the [architecture overview](../ARCHITECTURE.md).
