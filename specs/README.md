# MiniMoi specifications

Start here to find the live area specs, their intent, and the code or procedures to check when a change crosses an area. Handoffs link to an area entry. A delivery record should link to the spec at the revision it describes.

## Area map

This table also defines the proposed path-to-spec map for advisory checks. Covered paths are repository-relative. A trailing slash means the whole directory. A path can belong to multiple areas. The map describes documentation coverage; the application release classifier decides what deploys.

| Area | Purpose | Intent and build spec | Covered paths | Status |
| --- | --- | --- | --- | --- |
| [release-path](#release-path) | Test and promote the exact candidate safely | [Release path spec](release-path.md) | `.github/workflows/deploy.yml`, `.github/workflows/deploy-mc-agent.yml`, `.github/workflows/deploy-iotconnect.yml`, `.github/workflows/branch-guards.yml`, `.github/workflows/merge-note.yml`, `scripts/ci/`, `scripts/sync_docs.sh`, `scripts/operations/deploy_scoped_release.sh`, `scripts/operations/write_production_delivery_record.py`, `scripts/staging/beta_dev_deploy.py` | Starter |
| [master-craftsman-tools](#master-craftsman-tools) | Expose approved tools and trustworthy build and release evidence | [Master Craftsman tools spec](../core/mc_tools/SPEC.md) | `core/mc_tools/`, `minimoi_portal/guild_ui/mc_tools_wiring.py`, `scripts/operations/write_production_delivery_record.py` | Starter |
| [in-flight-notes](#in-flight-notes) | Show a line sent during a reply at once and answer it when the reply ends, on any runtime | [In-flight notes build spec](in-flight-notes.md) | `domains/cos/held_lines.py`, `domains/cos/history.py`, `domains/cos/templates/cos_ui.html`, `core/running_reply.py`, `minimoi_portal/guild_ui/static/js/mc_queue.js`, `minimoi_portal/guild_ui/static/js/mc_queue_words.js` | Draft, not yet reviewed |
| [action-log](#action-log) | One list of actions and notes between the owner and any agent, kept by the partnership task service | [Action Log spec](action-log.md); how the path was chosen: [Action Log: which path](action-log-options.md) | `services/partnership_tasks/action_log.py`, `docker-compose.action-log.yml` | Built, off until switched on, not on production |
| [partners-on-production](#partners-on-production) | Switch the partners' access to the tutors on and off on a production host | [The partners and the tutors on production](partners-on-production.md) | `docker-compose.partner-tutors.yml`, `scripts/domain_api/set_up_partner_tutors.py` | Built, off until switched on, not on production |
| [cos-to-mc](#from-chief-of-staff-to-master-craftsman) | Carry what the owner means from Chief of Staff's chat to Master Craftsman, and the answer back | [Chief of Staff to Master Craftsman build spec](cos-to-mc.md) | `domains/cos/mc_send.py`, `core/owner_referent.py`, `minimoi_portal/guild_ui/cos_delivery.py`, `docker/cos-agent-a/plugins/cos-bound/` | Draft, not yet run on staging |

### Release path

See the [release path spec](release-path.md). This is the first area to flesh out before changing staging or production promotion.

### Master Craftsman tools

See the [Master Craftsman tools spec](../core/mc_tools/SPEC.md). This is the starting point for work affecting Master Craftsman's reading surface or tool authority.

### In-flight notes

See the [in-flight notes build spec](in-flight-notes.md). Read it before changing how either lead holds, shows or sends a line typed during a reply, or before giving an adapter the ability to take a line mid-reply.

### Partners on production

See [the partners and the tutors on production](partners-on-production.md). Read it before changing the layer, the key folders or either agent's flag.

### Action Log

See the [Action Log spec](action-log.md). Start here before building any shared list of actions or notes, or anything that several agents read and change.

## Decisions and architecture

See [architecture decision records](../decisions/README.md) and the [architecture overview](../ARCHITECTURE.md).

### From Chief of Staff to Master Craftsman

See the [build spec](cos-to-mc.md). Read it before changing what travels between the two, what counts as the owner's instruction to send, or what the receipt lets Chief of Staff say.

## Decisions and architecture

See [architecture decision records](../decisions/README.md) and the [architecture overview](../ARCHITECTURE.md).
