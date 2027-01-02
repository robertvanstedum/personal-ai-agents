#!/usr/bin/env python3
"""Map changed repository paths to the smallest safe production service set."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Callable, Optional


ALL_SERVICES = (
    "portal",
    "curator",
    "german",
    "portuguese",
    "system-bot",
    "cos-bot",
    "cos-scheduler",
    "cos-agent-a",
    "model-gateway",
)
PYTHON_SERVICES = ALL_SERVICES[:7]


def _is_area_document(path: str) -> bool:
    """Recognize the spec layout independently of the advisory area map."""
    directory, _, name = path.rpartition("/")
    return name in ("SPEC.md", "INTENT.md") or (
        name.endswith(".md") and directory.split("/", 1)[0] in ("specs", "decisions")
    )


def _is_release_only(path: str) -> bool:
    exact = {
        "README.md", "README.pdf", "ARCHITECTURE.md", "ARCHITECTURE.pdf",
        "OPERATIONS.md", "OPERATIONS.pdf", "ROADMAP.md", "ROADMAP.pdf",
        "data/guild/build_queue.json", "scripts/sync_docs.sh",
        # The classifier itself runs in CI (deploy.yml) and is never part of a
        # service image, so changing it redeploys nothing.
        "scripts/ci/classify_release.py",
        # Chooses the commit the classifier diffs against; CI only, like the
        # classifier, and never in a service image.
        "scripts/ci/release_base.sh",
        # Chooses which tests CI runs; CI only, never in a service image.
        "scripts/ci/select_tests.py",
        # The deploy job's SSM runner and its stacks summary (#550); CI only, never in a service image.
        "scripts/ci/ssm_run.sh", "scripts/ci/release_summary.py", "scripts/ci/nightly_report.py",
        # A nightly full-suite run on GitHub's runners; it deploys nothing.
        ".github/workflows/nightly-tests.yml",
        ".github/workflows/branch-guards.yml",
        # The pull request's note on what a merge deploys, and its workflow: CI only, they deploy nothing.
        "scripts/ci/merge_effect.py",
        ".github/workflows/merge-note.yml",
        # The outside watcher's settings (INIT-2026-0029 block 4); see scripts/watch/ below.
        "config/watch.json", "config/watch_drill.json",
    }
    return (
        path in exact
        or path.startswith("docs/")
        or path.startswith("scripts/docs/")
        or path.startswith("tests/")
        # The outside watcher runs on the owner's Mac from its own installed copy; no service runs it.
        or path.startswith("scripts/watch/")
        # Prototype Lab and Planning Studio project homes are documentation:
        # briefs, specifications, decision records, and preserved evidence. A
        # promoted prototype's runnable code lives with it (for example
        # prototype-lab/projects/<name>/Dockerfile) and is released by its own
        # tag workflow, never by this pipeline, so no mini-moi service restarts
        # for a change under these trees.
        or path.startswith("prototype-lab/")
        or path.startswith("planning-studio/")
        # The Mac's scheduled jobs and their launchd files (job-observability): run on the laptop, in no service image.
        or path.startswith(("scripts/jobs/", "scripts/memory/", "infrastructure/launchd/"))
        # The morning record's gatherer: copied to the staging host and run there by its own installer
        # (scripts/morning/push_to_staging.sh). No image starts it; the portal imports only core/morning.
        or path.startswith("scripts/morning/")
        or path in {"requirements.test.txt", "pytest.ini", ".gitignore"}
        or _is_staging_only(path)
        or path.startswith(DORMANT_PREFIXES)
        or path.startswith(LOCAL_TOOL_PREFIXES)
        or path in LOCAL_TOOL_FILES
        or ((path.startswith(VAULT_LOCAL_PREFIXES) or path in VAULT_LOCAL_FILES) and path not in VAULT_SERVER_FILES)
        or path in GUILD_LOCAL_TOOLS
        or path in AGENT_CONNECTION_LOCAL_FILES
        or path in MC_RUNNER_LOCAL_FILES
        or path.startswith("services/agent_installer/")
        or path.startswith(PRIVATE_SERVER_PREFIXES)
        or path.startswith(OPS_ONLY_PREFIXES)
        or path in OPS_ONLY_FILES
        or path in WORKSTATION_ONLY_FILES
        or path in MC_HOST_INSTALL_FILES
        or (path.startswith(MC_IMAGE_PREFIXES) and path != CLAUDE_BLOCK_FILE)
        or path.startswith(VAULT_EMBEDDER_IMAGE_PREFIXES)
        or path.startswith(MC_PERSONA_TOOL_PREFIXES)
    )


# The private server (INIT-2026-0034, spec v0.1 step 1): a read-only MCP server an agent command line starts for
# itself, the processes it serves, and the script that attaches it on a machine. No service image, compose file or
# workflow starts or imports any of it (tests/private_server guards this). Without this line the three folders are
# unknown paths, and a change to a process text would be a full nine-service release for files no service reads.
PRIVATE_SERVER_PREFIXES = ("services/private_server/", "processes/", "scripts/private_server/")


# Operator scripts no service image runs. scripts/credentials/ holds the
# laptop's Keychain tools and the EC2 host's secret sync; none is imported or
# started by a service (tests/test_release_classifier.py guards this). The host
# sync (sync_cos_runtime_secrets_from_ssm.sh) is pushed to EC2 and run by every
# deploy in deploy.yml, so an edit to it alone reaches the host with the next
# service deploy, which pushes it before running it. MC's host scripts ship in
# MC's own image through deploy-mc-agent.yml (docker/mc-agent-container), never
# through this pipeline.
# scripts/operations/mm13_production/ is the one-time setup of the 1.3 release (specs/mm13-path2.md, section 19): an
# operator brings it to the host as its own bundle, before the release, and no service reads it.
OPS_ONLY_PREFIXES = ("scripts/credentials/", "scripts/operations/mm13_production/")
OPS_ONLY_FILES = frozenset({"scripts/operations/deploy_mc_container_ec2.sh",
                            "scripts/operations/mc_prod_db_migrate.sh",
                            # Moves tasks to another route in a host's own catalogue; an operator brings it and runs it.
                            "scripts/operations/route_default.py",
                            # Host runtime P1-a's production Compose layer: no workflow ships it; an operator copies the
                            # reviewed file to the host at switch-on, on Robert's word, and the deploy scripts layer it
                            # only when it is there (tests/test_p1a_compose.py guards both).
                            "docker-compose.runtime.prod.yml",
                            # MC's 1.2 layer: travels in MC's own image and is refreshed by MC's tag release, only where
                            # an operator already placed it. No service in this pipeline reads it.
                            "docker-compose.mc-1-2-production.yml",
                            # MC's own compose project and its security check: copied into MC's image (mc-release) and
                            # deployed by deploy-mc-agent.yml; the dev file runs only on a Mac. No main service reads
                            # them (#584).
                            "docker-compose.mc.prod.yml",
                            "docker-compose.mc-agent.dev.yml",
                            "scripts/ops/mc_container_security_test.py",
                            # Guildhall on production (#550): no main service runs these. They name the guildhall
                            # target instead (GUILDHALL_DEPLOY_FILES below), which deploy.yml refreshes on its own.
                            ".github/workflows/rooms-worker-image.yml",
                            # The Vault's embedder image (#660): built by hand for a commit on main, pinned by digest in
                            # the host's .env; no release builds, starts or recreates it.
                            ".github/workflows/vault-embedder-image.yml",
                            "scripts/operations/guildhall_prod.sh",
                            "docker-compose.guildhall-production.yml",
                            "docker-compose.records-production.yml"})
# Working files (issue 977), the owner's workstation side: the publisher, its launchd installer and the consent script.
# The owner's Mac runs them, the publisher from its own installed copy; no service image, compose file, Dockerfile or
# workflow starts or imports any of them (tests/test_release_classifier.py guards this). Without this line an edit
# to one is an unknown path and a full nine-service release for a file no service runs. The host's side
# (working_files_worker.sh, working_files_consent_put.sh) is not listed: it keeps the full fallback.
WORKSTATION_ONLY_FILES = frozenset({"scripts/operations/working_files_publish.py",
                                    "scripts/operations/working_files_publish_install.sh",
                                    "scripts/dropbox_oauth_authorize.py"})
# The host runtime's installer (host runtime spec v0.5 R3.4-a; S1-H): run by an operator on the Mac (launchd) or on
# the staging host (the systemd templates), on Robert's word, from a checkout; it installs a bundle outside any
# checkout and is in no service image's command, compose file, Dockerfile or workflow (the test guards this). Without
# this line any edit to the installer is an unknown path, a full nine-service release, for a file no service runs.
MC_HOST_INSTALL_FILES = frozenset({"scripts/mc_host/install_delegation_runner.sh", "scripts/mc_host/runtime_install.py",
                                   "scripts/mc_host/minimoi-runtime.service.in",
                                   "scripts/mc_host/minimoi-authority.service.in",
                                   # P1-a: production's Mac worker's host.yaml template, read only by the installer.
                                   "scripts/mc_host/host.mac-prod-1.json",
                                   # The builder-runs-tests install (9 Dec): run by hand on the Mac, changes only the runner's bundle.
                                   "scripts/mc_host/install_builder_tests.sh",
                                   "scripts/mc_host/patches/builder_runs_tests_runner.patch",
                                   # Three builders (10 Dec): run by hand on the Mac, changes only the runner's bundle.
                                   "scripts/mc_host/install_three_builders.sh"})


# MC's own container: built and deployed only by deploy-mc-agent.yml on an mc-agent-v* tag. The portal image copies the
# repository, but no service reads these files (tests/test_release_classifier.py guards this).
MC_IMAGE_PREFIXES = ("docker/mc-agent-container/",)
# The one file of MC's that CoS's image copies too: its list of Claude's own tools to refuse (#962).
CLAUDE_BLOCK_FILE = "docker/mc-agent-container/model-access.cjs"
# The Vault's embedder (#660): its own image (docker/vault-embedder/Dockerfile), built only by vault-embedder-image.yml and run by
# digest from the host's .env. No mini-moi service is built from these files.
VAULT_EMBEDDER_IMAGE_PREFIXES = ("docker/vault-embedder/",)


# Master Craftsman's persona releases (Spec 165 §11.7). Their readers in a production image: the portal only, whose voice
# card loader (core/realtime_voice/voice_card.py, through minimoi_portal/guild_ui/mc_voice_direct.py's CARD_ROOT) reads
# pin.json and a release's voice.json and manifest.json; the portal image copies the repository. MC's own image copies one
# pinned release folder (docker/mc-agent-container/Dockerfile) and deploys only by tag through deploy-mc-agent.yml, never
# through this pipeline. tests/test_release_classifier.py fails if another production file starts reading them.
MC_PERSONA_PREFIXES = ("services/mc_operations/personas/",)
# The persona release tools: make_header_release.py writes a new release folder and project_agents.py projects one into
# the native mc-chat workspace, pin_release.py moves the pin in a checkout; all run by the operator on the laptop. The portal image copies them with the rest of the
# repository (docker/Dockerfile.portal), but no service imports, names or starts them (the same test checks that no
# service file names them), so a change to them deploys nothing.
MC_PERSONA_TOOL_PREFIXES = ("scripts/mc_persona/",)


# docker-compose.prod.yml: a change restarts only the services whose own
# block changed. Each production Compose service is owned by the classifier
# service deploy_scoped_release.sh recreates for it; vault-ask runs the portal
# image and is recreated beside the portal. postgres is absent on purpose: the
# scoped deploy never recreates it (--no-deps), so its block keeps the full
# fallback, as does any other service or top-level key (networks, volumes).
PROD_COMPOSE = "docker-compose.prod.yml"
COMPOSE_SERVICE_OWNERS = {**{service: (service,) for service in ALL_SERVICES}, "vault-ask": ("portal",), "vault-ask-mc": ("portal",),
                          "supervisor": ("portal",),
                          # #660: run by digest from .env and started only by its activation, so an edit to its block alone
                          # restarts no release service (adding or removing the service is still a full release).
                          "vault-embedder": ()}


# Top-level definitions a service uses by name: they are part of its rendered config.
COMPOSE_NAMED = ("volumes", "networks", "secrets", "configs")


def _compose_references(service: dict, kind: str) -> set[str]:
    entries = service.get(kind)
    if kind == "networks" and entries is None and "network_mode" not in service:
        return {"default"}
    if isinstance(entries, dict):
        return {str(name) for name in entries}
    names: set[str] = set()
    for entry in entries or ():
        if isinstance(entry, dict):
            entry = entry.get("source") if entry.get("type", "volume") == "volume" or kind != "volumes" else None
        elif isinstance(entry, str) and kind == "volumes":
            entry = entry.split(":", 1)[0]
            entry = None if entry.startswith(("/", ".", "~", "$")) else entry          # a bind mount, not a named volume
        if entry:
            names.add(str(entry))
    return names


def _compose_view(config: dict, name: str):
    """A service's rendered config: its block plus the top-level definitions it names."""
    service = (config.get("services") or {}).get(name)
    if not isinstance(service, dict):
        return service
    named = {kind: {ref: (config.get(kind) or {}).get(ref) for ref in sorted(_compose_references(service, kind))}
             for kind in COMPOSE_NAMED}
    return service, named


def compose_changed_services(base_text: Optional[str], head_text: Optional[str]) -> Optional[tuple[str, ...]]:
    """Classifier services whose rendered Compose config differs, or None when only a full release is safe.

    Compares the parsed YAML (anchors and merge keys resolved; comments and
    layout ignored), so a comment-only edit restarts nothing. A service's
    config includes the top-level volumes, networks, secrets and configs it
    names, so a new named volume restarts only the service that mounts it.
    None for a file that is missing on either side or fails to parse, for any
    other top-level change (x-* extension fields aside), and for a service that
    is added, removed or changed without an owner.
    """
    try:
        import yaml
    except ImportError:
        return None
    if base_text is None or head_text is None:
        return None
    try:
        base, head = yaml.safe_load(base_text), yaml.safe_load(head_text)
    except yaml.YAMLError:
        return None
    if not isinstance(base, dict) or not isinstance(head, dict):
        return None
    for config in (base, head):
        if not isinstance(config.get("services") or {}, dict) or not all(
                isinstance(config.get(kind) or {}, dict) for kind in COMPOSE_NAMED):
            return None
    # x-* extension fields do nothing themselves; their anchors are already
    # resolved into the services that merge them.
    def rest(config: dict) -> dict:
        return {k: v for k, v in config.items() if k not in ("services", *COMPOSE_NAMED) and not str(k).startswith("x-")}
    if rest(base) != rest(head):
        return None
    owners: set[str] = set()
    for name in set(base.get("services") or {}) | set(head.get("services") or {}):
        before, after = _compose_view(base, name), _compose_view(head, name)
        if before == after:
            continue
        if before is None or after is None or name not in COMPOSE_SERVICE_OWNERS:
            return None
        owners.update(COMPOSE_SERVICE_OWNERS[name])
    return tuple(service for service in ALL_SERVICES if service in owners)


def git_compose_diff(base: str, head: str, cwd: Optional[Path] = None) -> Callable[[], Optional[tuple[str, ...]]]:
    """compose_diff for classify(): the services whose block changed between two commits."""
    def show(commit: str) -> Optional[str]:
        result = subprocess.run(["git", "show", f"{commit}:{PROD_COMPOSE}"], capture_output=True, text=True, cwd=cwd)
        return result.stdout if result.returncode == 0 else None
    return lambda: compose_changed_services(show(base), show(head))


# Files that no production service is built from or mounts yet. Master
# Craftsman's own image (docker/Dockerfile.mc-agent) and its config, workspace
# seed and scripts run only in MC's own staging Compose project
# (docker-compose.mc.yml, scripts/staging/mc.sh); production has no MC service
# until the production MC spec. tests/test_release_classifier.py fails if
# deploy.yml, the deploy script or docker-compose.prod.yml starts using them,
# so that change must classify them as a real production service.
DORMANT_PREFIXES = ("docker/mc-agent/", "docker/Dockerfile.mc-agent",
                    # Records (Rooms) runs only in its own staging project (Guild 1.1 slice 4).
                    "docker/Dockerfile.records", "docker/requirements.records.txt",
                    # The Rooms worker (Rooms R1) runs only beside Records in that project.
                    "docker/Dockerfile.rooms-worker", "docker/requirements.rooms-worker.txt", "docker/Dockerfile.rooms-codex",
                    "docker/fetch_codex.py", "services/rooms_worker/",
                    # Rooms R2: the Mac connector and the door sidecar, staging/Mac only.
                    "services/rooms_connector/", "services/records_door/")


# The Mac Docker staging stack (dev.minimoi.ai, scripts/staging/README.md).
# Production never reads these paths: EC2 receives only docker-compose.prod.yml
# and the model-gateway image bakes litellm.prod.yaml. docker-compose.prod.yml
# itself is NOT staging-only and keeps the full-deploy fallback.
STAGING_ONLY_FILES = frozenset({
    "docker-compose.staging.yml",
    # Master Craftsman's own Compose project (MC spec v0.9 §3), staging only.
    "docker-compose.mc.yml",
    # The gateway's key database overlay (MC stage C), staging only.
    "docker-compose.staging-keys.yml",
    # CoS's own capped gateway key (cos.sh key), staging only.
    "docker-compose.staging-cos-key.yml",
    # The CoS turn log, scheduled-jobs and MC turn-log mounts, staging only.
    "docker-compose.staging-cos-turns.yml",
    "docker-compose.staging-jobs.yml",
    "docker-compose.staging-mc-turns.yml",
    # Records (Rooms)' own Compose project (Guild 1.1 slice 4), staging only.
    "docker-compose.records.yml",
    "services/model_gateway/litellm.staging.yaml",
})
STAGING_ONLY_PREFIXES = ("scripts/staging/",)


# Operator tools that run on the owner's laptop: no production service image
# runs them (the Dockerfiles copy the repository, but nothing starts these).
LOCAL_TOOL_PREFIXES = ("scripts/workshop/", "scripts/vault/", "tools/workshop/", "scripts/release/", "scripts/dev/")
# Exact laptop operator entrypoints; no production service starts or mounts these.
LOCAL_TOOL_FILES = frozenset({"scripts/mc/morning.py", "scripts/mc/regression.py", "scripts/rooms/archive.py",
                              # The agents' action-waiting CLI (notices spec v0.2 §3.8): runs on the Mac, calls the
                              # portal's door over HTTPS; no service starts or imports it.
                              "scripts/agents/waiting.py"})

# Workshop readers/writers remain portal-owned, with laptop-only callers.
# The two exact scrub modules also serve the CoS Vault context renderer below;
# and the tutors' partner routes (core/domain_operations/partner_selection.py), so
# changing them must rebuild every production consumer. Import guards keep
# expected laptop homes separate from any newly introduced production consumer.
# Portal files the cos-scheduler image copies and loads by path (docker/Dockerfile.cos-scheduler): the upload reader for
# Confer attachments (domains/cos/files.py). A change to it rebuilds both images.
SCHEDULER_PORTAL_FILES = frozenset({"minimoi_portal/guild_ui/doc_reader.py"})
WORKSHOP_BACKEND_PREFIXES = ("core/workshop_journal/", "core/vault_t1/", "core/agent_turns/", "core/jobs/")
SHARED_SCRUB_FILES = frozenset({"utils/credential_scrub.py", "utils/payment_scrub.py"})

# The remote consumer, renderer and citation checker serve CoS and are also
# loaded transitively by the portal regression reader; rebuild all consumers.
# The actual Ask service/query log, shelf, index and backup remain on the laptop.
# Unknown neighbouring paths retain the conservative fallback; import guards
# fail if a production service starts depending on a laptop-only module.
# The Chief of Staff modules the portal image also runs (Dockerfile.portal copies the repository): MC's owner notes read
# her note grammar (minimoi_portal/guild_ui/owner_actions.py -> confer_service), the Board its pointer check
# (board_commands.py -> owner_words), MC's turns her file-claim check (api.py -> claim_truth), MC's managed voice the
# grammar (core/realtime_voice/controlled_session.py -> confer_service), and what those import inside domains/cos
# (reminders). A change to one redeploys the portal too, so MC and CoS never run two grammars (A4 fix round, review N-8).
# tests/test_release_classifier.py derives this set from the imports and fails when it drifts.
PORTAL_COS_FILES = frozenset({
    "domains/cos/in_flight.py", "domains/cos/work_files.py", "domains/cos/mc_send.py",
    "domains/cos/flow_context.py", "domains/cos/files.py",
    # Helper return's CoS host (core/lead_wake/hosts.py) reads CoS history from the portal's process too (W3, 11 Nov 2026).
    "domains/cos/history.py",
    # Phone push (#787): History.answer's raise call; in the portal process it sends nothing (no raise URL there).
    "domains/cos/push_raise.py",
    "domains/cos/store/contracts.py",
    "domains/cos/confer_service.py",
    "domains/cos/owner_words.py",
    "domains/cos/claim_truth.py",
    "domains/cos/reminders.py",
})
VAULT_COS_FILES = frozenset({"core/memory_ask/consumer.py", "core/memory_ask/context.py", "core/memory_ask/citation.py"})
# The production Vault Ask service (vault-ask, behind the compose `vault` profile) runs the portal image, so every module
# it imports (measured 17 Oct 2026: import core.memory_ask.service with sqlite_vec absent) must rebuild and redeploy the
# portal; deploy_scoped_release.sh then recreates vault-ask beside it when that container exists.
VAULT_SERVER_FILES = frozenset({
    "core/memory_ask/__init__.py",
    "core/memory_ask/ask.py",
    # The weekly functional check (28 Nov 2026) runs these inside the vault-ask and vault-ask-mc containers (portal image):
    # ``docker exec minimoi-vault-ask python -m core.memory_ask.route_check ...`` (scripts/jobs/functional_weekly.py).
    "core/memory_ask/canary_check.py",
    "core/memory_ask/route_check.py",
    "core/memory_ask/citation.py",
    "core/memory_ask/identity.py",
    "core/memory_ask/querylog.py",
    "core/memory_ask/service.py",
    "core/memory_ask/tool.py",
    "core/memory_index/__init__.py",
    "core/memory_index/adjacent.py",
    "core/memory_index/career_filter.py",
    "core/memory_index/chunker.py",
    "core/memory_index/cli.py",
    "core/memory_index/embedder.py",
    "core/memory_index/health.py",
    "core/memory_index/indexer.py",
    "core/memory_index/policy.py",
    "core/memory_index/resolver.py",
    "core/memory_index/search.py",
    "core/memory_index/store.py",
    "core/memory_shelf/__init__.py",
    "core/memory_shelf/bundle.py",
    "core/memory_shelf/codes.py",
    "core/memory_shelf/editions.py",
    "core/memory_shelf/events.py",
    "core/memory_shelf/fsio.py",
    "core/memory_shelf/ledger.py",
    "core/memory_shelf/record.py",
    "core/memory_shelf/render.py",
    "core/memory_shelf/review.py",
    "core/memory_shelf/sessions.py",
    "core/memory_shelf/shelf.py",
    "core/memory_shelf/ulid.py",
    "core/memory_shelf/weight.py",
})
VAULT_LOCAL_PREFIXES = ("core/memory_shelf/", "core/memory_index/", "core/memory_backup/", "core/memory_sync/")
# The Vault incremental sync (17 Oct 2026): the Mac runs vault-sync, the EC2 HOST runs vault-apply from the root-only tools bundle,
# and vault-apply's index step runs INSIDE the portal image (``docker run <portal image> /app/scripts/vault/vault_apply.py index-step``,
# because the host SQLite may not write the index's FTS5 table). So these must rebuild the portal image the index step executes;
# no service imports them.
VAULT_SYNC_PREFIXES = ("core/memory_sync/",)
# The production MC capture path (17 Oct 2026): the EC2 host's vault-mc-export runs the MC exporter INSIDE the portal container
# (``docker exec minimoi-portal python3 /app/scripts/vault/export_mc_conversations.py --stdout-tar``), so a change to the exporter must
# rebuild and redeploy the portal image it runs from. (vault_mc_export.py itself runs on the host from the tools bundle: no image.)
# MC's Vault index (#594): the EC2 host's vault-mc-index cron runs ``python -m core.memory_index.mc_index`` INSIDE the portal image,
# reading the generic career rules the image carries, so both rebuild the portal image.
VAULT_SYNC_IMAGE_FILES = frozenset({"scripts/vault/vault_apply.py", "scripts/vault/export_mc_conversations.py",
                                    "core/memory_index/mc_index.py", "config/vault/career_filter.default.json",
                                    "config/vault/career_filter.restricted.json",
                                    # #660: the embedder's known-answer probe, read by every client in the portal image
                                    "core/memory_index/embedder_probe.json"})
# The portal metadata view loads regression -> runner -> existing remote
# consumer/context/citation. Assessment is the coupled report-family reader;
# it currently depends on that pair, rather than being imported by the host.
# Route this exact reviewed family conservatively to portal, never documents.
REGRESSION_REPORT_FILES = frozenset({"core/memory_ask/assessment.py", "core/memory_ask/regression.py", "core/memory_ask/runner.py"})
VAULT_LOCAL_FILES = frozenset({"core/memory_ask/agents_cli.py", "core/memory_ask/ask.py", "core/memory_ask/canary_check.py",
                             "core/memory_ask/route_check.py",
                             "core/memory_ask/cli.py", "core/memory_ask/identity.py", "core/memory_ask/querylog.py",
                             "core/memory_ask/service.py", "core/memory_ask/tool.py",
                             # Pure shelf export seam: only fixture/laptop callers, never a portal entrypoint.
                             "core/workshop_journal/vault_export.py"})


# Agent request helpers are consumed by the Guild portal only. Shared voice
# also reads core.limits in the CoS images; keep that exact file distinct.
# Agent runners and installers also use these modules on the laptop;
# ownership tests fail if a
# second production consumer appears. Unknown core/scripts paths stay broad.
GUILD_BACKEND_PREFIXES = ("core/agent_requests/",)
# GitHub awareness: the observation module and its one-shot CLI run only in the
# portal image (it copies the repository); nothing else imports them.
GUILD_BACKEND_FILES = frozenset({"core/limits.py", "core/github_awareness.py", "scripts/mc/github_awareness.py"})
GUILD_LOCAL_TOOLS = frozenset({"scripts/agent_connection.py", "scripts/agent_requests.py",
                               "scripts/rooms/production_connector.py",
                               "scripts/rooms/fresh_seats.py",
                               "scripts/rooms/staging_seats.py", "scripts/rooms/staging_seats_relay.py"})
# The part of core/agent_requests/ that only the Mac's agent connections run (scripts/agent_connection.py, from its own
# installed copy): it starts, resumes and ends the agents' own programs. The portal image holds these files, as it holds the
# whole repository, and no service imports them, so a change releases nothing; the operator reinstalls the connection.
# They alone in that folder may use the Mac runner's own modules (MC_RUNNER_LOCAL_FILES: how a process group is ended, the
# builder's sandbox and command rules), so there is one copy of each. Exact files: anything else in core/agent_requests/
# releases the portal. tests/test_release_classifier.py fails if a service, or any file but the two Mac tools above, starts
# to import one (specs/mm13-path2.md section 13).
AGENT_CONNECTION_LOCAL_FILES = frozenset({"core/agent_requests/claude_stream.py", "core/agent_requests/codex_app_server.py",
                                          "core/agent_requests/grok_build_session.py",
                                          "core/agent_requests/grok_review.py",
                                          "core/agent_requests/connection.py", "core/agent_requests/processes.py",
                                          "core/agent_requests/thread_sessions.py", "core/agent_requests/work_trees.py"})

# The MC delegation runner (core/mc_delegation_runner/). Its production consumers are the portal image and, for the four
# MC_RUNNER_SCHEDULER_FILES, the scheduler image. The portal reads it through:
# - the delegation dispatcher the portal runs (core/mc_delegation_dispatcher: store.py reads envelope.py, door.py reads
#   dispatcher_adapter.py), and
# - the host's witness (witness.py, started from the portal image by the runtime layer), which reads the launch contract:
#   launch_policy.json (the one policy data file), launch_env.py (its reader) and launch.py (pins, checks, records);
# - census.py, the agent census (spec v0.5 §6.6): the dispatcher applies and reads census events with it, and the
#   connections and the Codex desktop queue write their root rows with it.
# Importing any of them runs the package's __init__.py. The Mac runner and the Mac connections use them too, from their
# own installed copies. The rest runs only on the Mac: in the runner's own bundle (scripts/mc_host/install_delegation_runner.sh)
# and, for runner.py and commands.py, in the connections (AGENT_CONNECTION_LOCAL_FILES); no service image imports it.
# Exact files: a new module here keeps the conservative core/ fallback, and tests/test_release_classifier.py fails if another
# production consumer appears or the portal side reaches a runner-only file.
MC_RUNNER_PORTAL_FILES = frozenset({"core/mc_delegation_runner/__init__.py", "core/mc_delegation_runner/envelope.py",
                                    "core/mc_delegation_runner/dispatcher_adapter.py", "core/mc_delegation_runner/launch_env.py",
                                    "core/mc_delegation_runner/launch.py", "core/mc_delegation_runner/launch_policy.json",
                                    "core/mc_delegation_runner/census.py",
                                    # The host's witness (S1-H, R5.6-a): the runtime's bundle, and since P1-a also
                                    # production's EC2 witness (the runtime layer's runtime-witness, the portal image).
                                    "core/mc_delegation_runner/witness.py"})
MC_RUNNER_LOCAL_FILES = frozenset({"core/mc_delegation_runner/cli.py", "core/mc_delegation_runner/runner.py",
                                   "core/mc_delegation_runner/commands.py", "core/mc_delegation_runner/cost.py",
                                   "core/mc_delegation_runner/workspace.py", "core/mc_delegation_runner/host.py",
                                   "core/mc_delegation_runner/journal.py", "core/mc_delegation_runner/fakework.py",
                                   # The census's OTLP/JSON writer and the Claude Code hook (built, never installed):
                                   # the runtime's bundle only.
                                   "core/mc_delegation_runner/otel.py", "core/mc_delegation_runner/claude_hook.py",
                                   # The runner-side push and draft pull request (#693): runs on the Mac only.
                                   "core/mc_delegation_runner/publish.py",
                                   # INIT-2026-0024's new worker: starting a job in its own container, and reading its
                                   # subscription result. An operator installs that worker; no release carries it.
                                   "core/mc_delegation_runner/container_backend.py", "core/mc_delegation_runner/subscription.py",
                                   # The builder's checked test command (9 Dec): started by the Mac runner's builder only.
                                   "core/mc_delegation_runner/builder_pytest.py",
                                   # The fence around a Grok build (10 Dec): started by the Mac runner only.
                                   "core/mc_delegation_runner/grok_fence.py"})
# The portal files the scheduler image loads too: its task service and partnership worker run the dispatcher's store and door
# (services/partnership_tasks). A change to one rebuilds both images, so the two never disagree about a job.
MC_RUNNER_SCHEDULER_FILES = frozenset({"core/mc_delegation_runner/__init__.py", "core/mc_delegation_runner/envelope.py",
                                       "core/mc_delegation_runner/census.py", "core/mc_delegation_runner/dispatcher_adapter.py"})


# The Guildhall stack (#550): minimoi-records runs the portal image (so every portal release moves it onto the new digest),
# and the guildhall-cos and guildhall-mc workers run the rooms-worker image, which CI builds when its files change
# (docker/Dockerfile.rooms-worker copies exactly these). guildhall_prod.sh refresh, run by deploy.yml's deploy job,
# applies both. None of these files restarts a main service: the main project never reads them.
GUILDHALL_WORKER_IMAGE_PREFIXES = ("services/rooms_worker/", "services/records_door/")
GUILDHALL_WORKER_IMAGE_FILES = frozenset({"services/__init__.py", "docker/Dockerfile.rooms-worker",
                                          "docker/requirements.rooms-worker.txt", ".github/workflows/rooms-worker-image.yml"})
# How Guildhall is deployed: the refresh itself, the workers' project and Records' own project.
GUILDHALL_DEPLOY_FILES = frozenset({"scripts/operations/guildhall_prod.sh", "docker-compose.guildhall-production.yml",
                                    "docker-compose.records-production.yml"})
# What Records runs from the portal image. These already release the portal (a full fallback), which names guildhall; listed
# so the reason says Records.
GUILDHALL_RECORDS_PREFIXES = ("domains/records/", "services/records_runtime.py", "services/records_prepare.py")


def guildhall(paths: list[str], services: tuple[str, ...]) -> dict:
    """{"guildhall": bool, "rooms_worker_image": bool, "reasons": [...]}: whether this release refreshes the Guildhall stack."""
    paths = [path for item in paths if (path := item.strip()) and not _is_area_document(path)]
    worker = [p for p in paths if p.startswith(GUILDHALL_WORKER_IMAGE_PREFIXES) or p in GUILDHALL_WORKER_IMAGE_FILES]
    reasons = []
    if worker:
        reasons.append("worker image files changed")
    if any(p.startswith(GUILDHALL_RECORDS_PREFIXES) for p in paths):
        reasons.append("Records code changed")
    if any(p in GUILDHALL_DEPLOY_FILES for p in paths):
        reasons.append("Guildhall deployment files changed")
    if "portal" in services:
        reasons.append("new portal image (Records runs it)")
    return {"guildhall": bool(reasons), "rooms_worker_image": bool(worker), "reasons": reasons}


HOST_SCRIPTS_CONFIG = "config/host_scripts.json"
# Deliberately broader than the ship=true list: a new file under these prefixes deploys even before it is listed in
# config/host_scripts.json (and ship=false does not override a prefix match). A needless 'host' deploy builds no image
# and restarts nothing; a skipped one leaves the hosts on old tools.
HOST_SCRIPT_PREFIXES = ("scripts/jobs/", "core/jobs/")


def shipped_host_scripts(root: Optional[Path] = None) -> frozenset[str]:
    """Every repository path the deploy job installs on a production host (config/host_scripts.json, ship=true)."""
    path = (root or Path(__file__).resolve().parents[2]) / HOST_SCRIPTS_CONFIG
    try:
        entries = json.loads(path.read_text("utf-8"))["entries"]
    except (OSError, ValueError, KeyError, TypeError):
        return frozenset()
    return frozenset(e["repo"] for e in entries
                     if isinstance(e, dict) and e.get("ship") and isinstance(e.get("repo"), str))


def touches_host_scripts(paths, shipped: Optional[frozenset] = None) -> bool:
    shipped = shipped_host_scripts() if shipped is None else shipped
    return any(p in shipped or (not _is_area_document(p) and (p == HOST_SCRIPTS_CONFIG or p.startswith(HOST_SCRIPT_PREFIXES)))
               for p in (item.strip() for item in paths) if p)


def release_class_with_stacks(release_class: str, stacks: dict, paths=(), shipped: Optional[frozenset] = None) -> str:
    """A release that changes only Guildhall still deploys: 'guildhall' rather than 'documents'.

    A release that changes only host scripts (files the deploy job installs on the hosts, outside any image) is 'host':
    no image is built and no service restarts, but the deploy job runs, so its host-script install puts the new files
    in place. As 'documents' they were skipped and reached the hosts only with the next real deploy (#716 review,
    28 Nov 2026)."""
    if release_class != "documents":
        return release_class
    if stacks["guildhall"]:
        return "guildhall"
    if touches_host_scripts(paths, shipped):
        return "host"
    return release_class


# Master Craftsman's own image (deploy-mc-agent.yml, on an mc-agent-v* tag). What it holds is what its Dockerfile copies,
# plus the persona pin; deploy.yml compares the tag production runs with the release and says so loudly when MC is behind.
MC_DOCKERFILE = "docker/mc-agent-container/Dockerfile"
MC_PIN = "services/mc_operations/personas/mc-chat/pin.json"


def mc_image_sources(root: Optional[Path] = None) -> tuple[str, ...]:
    """Repository paths the MC image copies (a trailing / is a folder), read from its Dockerfile."""
    root = root or Path(__file__).resolve().parents[2]
    text = (root / MC_DOCKERFILE).read_text(encoding="utf-8").replace("\\\n", " ")
    sources = {MC_DOCKERFILE, MC_PIN}
    for line in text.splitlines():
        words = line.split()
        if not words or words[0].upper() not in ("COPY", "ADD") or any(w.startswith("--from") for w in words):
            continue
        operands = [w for w in words[1:] if not w.startswith("--")]
        sources.update(operands[:-1])
    return tuple(sorted(sources))


def mc_agent_changes(paths: list[str], sources: tuple[str, ...]) -> list[str]:
    """Changed paths the MC image holds."""
    return sorted({p.strip() for p in paths if p.strip() and not _is_area_document(p.strip())
                   and any(p.strip() == s or (s.endswith("/") and p.strip().startswith(s))
                                                                    for s in sources)})


def _is_staging_only(path: str) -> bool:
    return path in STAGING_ONLY_FILES or path.startswith(STAGING_ONLY_PREFIXES)


def classify(paths: list[str],
             compose_diff: Optional[Callable[[], Optional[tuple[str, ...]]]] = None) -> tuple[str, tuple[str, ...]]:
    """compose_diff returns the services whose docker-compose.prod.yml block changed
    (or None when it cannot tell); without it a production Compose change is full."""
    services: set[str] = set()
    for path in (item.strip() for item in paths if item.strip()):
        if _is_area_document(path):
            continue
        if path == PROD_COMPOSE:
            changed = compose_diff() if compose_diff else None
            if changed is None:
                return "full", ALL_SERVICES
            services.update(changed)
            continue
        # Records is no longer an unrelated prototype: the approved production
        # profile reuses the portal image as its code consumer. Until the actual
        # production service/deploy closure is installed, retain full fallback
        # rather than inventing a deployable Records service in ALL_SERVICES.
        if path.startswith("domains/records/"):
            return "full", ALL_SERVICES
        prefix = "prototype-lab/projects/project-records-room-poc/"
        relative = path.removeprefix(prefix)
        if (path.startswith(prefix) and not relative.startswith(("tests/", "docs/"))
                and not relative.endswith((".md", ".pdf"))):
            return "full", ALL_SERVICES
        if path in VAULT_SYNC_IMAGE_FILES or path.startswith(VAULT_SYNC_PREFIXES):
            services.add("portal")                                   # vault-apply's index step and the MC exporter run in the portal image
            continue
        if _is_release_only(path):
            continue
        # Package 43 has a standalone installation and a portal binding.
        # Keep unknown package paths on the same conservative fallback.
        if path.startswith(("coordination/", "packages/coordination/", "platform/coordination/")):
            relative = path.split("coordination/", 1)[1]
            if relative.startswith("src/"):
                services.add("portal")
            elif not (relative.startswith(("tests/", "integration/", "demo/", "adapters/"))
                      or relative.endswith((".md", ".txt")) or relative == "pyproject.toml"):
                return "full", ALL_SERVICES
            continue
        if path.startswith("domains/german/"):
            services.update(("german", "system-bot"))
        elif path.startswith("domains/portuguese/"):
            services.add("portuguese")
        elif path.startswith("domains/curator/") or path.startswith("config/curator/"):
            services.update(("curator", "system-bot"))
        elif path.startswith("contracts/cos/"):
            services.add("cos-scheduler")          # copied into the scheduler image; the store writer reads it
        elif path.startswith("domains/cos/"):
            services.update(("cos-bot", "cos-scheduler"))
            if path in PORTAL_COS_FILES:
                services.add("portal")                               # the portal runs these too (PORTAL_COS_FILES)
        elif path.startswith("domains/guild/"):
            services.update(("portal", "cos-bot", "cos-scheduler"))
        elif path in SCHEDULER_PORTAL_FILES:
            services.update(("portal", "cos-scheduler"))             # the scheduler image copies these (by path)
        elif path.startswith("minimoi_portal/"):
            services.add("portal")
        elif path.startswith(MC_PERSONA_PREFIXES):
            services.add("portal")                                   # the voice card loader is its only image reader
        elif path.startswith("services/supervisor/"):
            # The build supervisor runs the portal image (docker-compose.prod.yml's supervisor, its own command), and
            # deploy_scoped_release.sh recreates it with every portal release once supervisor_ec2.sh activated it.
            services.add("portal")
        elif path.startswith("services/usage/"):
            # The usage record (usage-record U1/U2): the CoS images and the
            # production gateway image copy it; the staging gateway mounts it.
            # Production's folders come from docker-compose.minimoi-1-2-production.yml.
            # The portal imports it too (streaming S1: MC's runtime-stream records;
            # the portal image copies the repository), so a change here redeploys it.
            services.update(("model-gateway", "portal", "cos-bot", "cos-scheduler"))
        elif path.startswith("services/model_gateway/"):
            services.update(("model-gateway", "cos-bot", "cos-scheduler"))
        elif path.startswith("docker/cos-agent-a/") or path in ("docker/Dockerfile.cos-agent-a", CLAUDE_BLOCK_FILE):
            services.add("cos-agent-a")
        elif path == "core/photo_store.py":
            services.update(("german", "system-bot", "portuguese"))
        elif path.startswith("core/realtime_voice/"):
            services.update(("portal", "german", "portuguese", "cos-bot", "cos-scheduler"))
        elif path.startswith("core/telegram/"):
            services.update(("curator", "system-bot", "cos-bot"))
        elif path in SHARED_SCRUB_FILES:
            services.update(("portal", "german", "portuguese", "cos-bot", "cos-scheduler"))
        elif path in REGRESSION_REPORT_FILES:
            services.add("portal")
        elif path in VAULT_COS_FILES:
            services.update(("portal", "cos-bot", "cos-scheduler"))
        elif path in VAULT_SERVER_FILES:
            services.add("portal")                                   # vault-ask shares the portal image
        elif path.startswith(WORKSHOP_BACKEND_PREFIXES) or path == "config/scheduled_jobs.json":
            services.add("portal")
            if path.startswith(("core/workshop_journal/", "core/jobs/")):
                # The partnership task service and helper return use the journal's artifacts, and the Apprentice's
                # scheduled health check reads core.jobs.health (FF-19, #537); in production the task service and the
                # helpers run the cos-scheduler image (docker-compose.minimoi-1-2-production.yml), so it rebuilds too.
                services.add("cos-scheduler")
        elif path == "core/limits.py":
            services.update(("portal", "cos-bot", "cos-scheduler"))
        elif path.startswith(GUILD_BACKEND_PREFIXES) or path in GUILD_BACKEND_FILES:
            services.add("portal")
        elif path in MC_RUNNER_PORTAL_FILES:
            services.add("portal")                                   # the portal's dispatcher and its witness read these
            if path in MC_RUNNER_SCHEDULER_FILES:
                services.add("cos-scheduler")                        # the task service and worker load these with the dispatcher
        elif path.startswith(("core/", "utils/")):
            services.update(PYTHON_SERVICES)
        elif path == "docker/Dockerfile.portal" or path == "docker/requirements.portal.txt":
            services.add("portal")
        elif path == "docker/Dockerfile.curator" or path == "docker/requirements.curator.txt":
            services.add("curator")
        elif path == "docker/Dockerfile.german" or path == "docker/requirements.german.txt":
            services.update(("german", "system-bot"))
        elif path == "docker/Dockerfile.portuguese" or path == "docker/requirements.portuguese.txt":
            services.add("portuguese")
        elif path == "docker/Dockerfile.telegram" or path == "docker/requirements.telegram.txt":
            services.add("system-bot")
        elif path in {
            "docker/Dockerfile.cos", "docker/Dockerfile.cos-bot",
            "docker/Dockerfile.cos-scheduler", "docker/requirements.cos-agent.txt",
        }:
            services.update(("cos-bot", "cos-scheduler"))
        elif path == "docker/Dockerfile.model-gateway":
            services.add("model-gateway")
        else:
            # Unknown ownership is a deliberate full-deploy fallback.
            return "full", ALL_SERVICES

    ordered = tuple(service for service in ALL_SERVICES if service in services)
    if not ordered:
        return "documents", ()
    return ("domain" if len(ordered) < len(ALL_SERVICES) else "full"), ordered


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("paths", nargs="*")
    parser.add_argument("--github-output", type=Path)
    parser.add_argument("--base", help="commit the paths were diffed from (reads docker-compose.prod.yml per service)")
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--mc-agent", action="store_true",
                        help="print only the changed paths MC's own image holds (paths diffed from the tag production runs)")
    args = parser.parse_args()
    paths = args.paths or sys.stdin.read().splitlines()
    if args.mc_agent:
        changes = mc_agent_changes(paths, mc_image_sources())
        print(json.dumps({"mc_agent_changes": changes, "count": len(changes)}))
        return 0
    release_class, services = classify(paths, git_compose_diff(args.base, args.head) if args.base else None)
    stacks = guildhall(paths, services)
    result = {
        "release_class": release_class_with_stacks(release_class, stacks, paths),
        "services": " ".join(services),
        "services_json": json.dumps(services),
        "guildhall": "true" if stacks["guildhall"] else "false",
        "rooms_worker_image": "true" if stacks["rooms_worker_image"] else "false",
        "guildhall_reasons": "; ".join(stacks["reasons"]),
        "stacks": " ".join(name for name, on in (("main", bool(services)), ("guildhall", stacks["guildhall"])) if on),
    }
    if args.github_output:
        with args.github_output.open("a", encoding="utf-8") as stream:
            for key, value in result.items():
                stream.write(f"{key}={value}\n")
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
