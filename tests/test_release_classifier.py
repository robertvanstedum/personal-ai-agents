"""The release classifier must minimize restarts without guessing ownership."""

from pathlib import Path
from scripts.ci.classify_release import (
    ALL_SERVICES, classify, guildhall, mc_agent_changes, release_class_with_stacks,
)


def test_document_only_release_has_no_services():
    assert classify([
        "README.md",
        "docs/specs/spec_example_2026-08-16.md",
        "scripts/docs/render_key_doc.mjs",
    ]) == (
        "documents", ()
    )


def test_prototype_lab_and_planning_studio_are_document_releases():
    """A project home is briefs, specs and evidence; it restarts no service."""
    assert classify([
        "prototype-lab/projects/project-mini-moi-work-poc/START_HERE.md",
        "prototype-lab/projects/project-mini-moi-work-poc/docs/CASE_STUDY_AGENT_TEAM.md",
        "prototype-lab/projects/project-mini-moi-work-poc/project.yaml",
        "planning-studio/initiatives/INIT-2026-0001/README.md",
    ]) == ("documents", ())


def test_a_promoted_prototype_still_restarts_no_mini_moi_service():
    """A promoted prototype ships on its own tag workflow, not this pipeline."""
    assert classify([
        "prototype-lab/projects/project-iot-connect/Dockerfile",
        "prototype-lab/projects/project-iot-connect/app/main.py",
    ]) == ("documents", ())


def test_project_home_documents_do_not_mask_a_real_service_change():
    """A mixed push is classified by the service file, not by the documents."""
    release_class, services = classify([
        "prototype-lab/projects/project-mini-moi-work-poc/DECISIONS.md",
        "domains/cos/chief_of_staff.py",                     # a CoS-only module (confer_service is the portal's too)
    ])
    assert release_class == "domain"
    assert services == ("cos-bot", "cos-scheduler")


def test_release_pipeline_changes_bootstrap_with_full_deployment():
    # The workflow and the deploy script change how every service is deployed,
    # so they still bootstrap with a full deployment. The classifier itself no
    # longer does (PR #248 review F2): it only chooses the service list, never
    # ships in an image, and CI runs this test file before any deploy, so a
    # classifier edit alone redeploys nothing
    # (test_the_classifier_itself_redeploys_nothing).
    for path in (
        ".github/workflows/deploy.yml",
        "scripts/operations/deploy_scoped_release.sh",
    ):
        assert classify([path]) == ("full", ALL_SERVICES)


def test_german_change_restarts_german_and_its_bot_only():
    assert classify(["domains/german/html_server.py"]) == (
        "domain", ("german", "system-bot")
    )


def test_the_photo_store_restarts_the_two_language_domains_only():
    release_class, services = classify(["core/photo_store.py"])
    assert release_class == "domain" and set(services) == {"german", "portuguese", "system-bot"}


def test_cos_change_does_not_restart_language_domains():
    release_class, services = classify(["domains/cos/chief_of_staff.py"])    # CoS-only; see PORTAL_COS_FILES
    assert release_class == "domain"
    assert services == ("cos-bot", "cos-scheduler")
    assert "german" not in services
    assert "portuguese" not in services


def test_shared_voice_change_reaches_all_voice_consumers():
    assert classify(["core/realtime_voice/confer.py"]) == (
        "domain", ("portal", "german", "portuguese", "cos-bot", "cos-scheduler")
    )


def test_curator_change_includes_system_bot_commands():
    assert classify(["domains/curator/curator_feedback.py"]) == (
        "domain", ("curator", "system-bot")
    )


def test_guild_context_change_includes_portal_and_cos_consumers():
    assert classify(["domains/guild/config/cos_context.json"]) == (
        "domain", ("portal", "cos-bot", "cos-scheduler")
    )


def test_unknown_path_falls_back_to_full_release():
    assert classify(["unexpected/runtime_file.py"]) == ("full", ALL_SERVICES)


def test_staging_only_changes_do_not_mask_a_real_service_change():
    """Mac staging files (issue #234) are release-only; a portal change beside
    them still deploys the portal."""
    assert classify([
        "docker-compose.staging.yml",
        "scripts/staging/build.sh",
        "services/model_gateway/litellm.staging.yaml",
    ]) == ("documents", ())
    assert classify([
        "scripts/staging/verify.sh",
        "minimoi_portal/app.py",
    ]) == ("domain", ("portal",))


def test_the_classifier_itself_redeploys_nothing():
    """Its own edits used to fall through to a full nine-service deploy (PR #248 review F2)."""
    assert classify(["scripts/ci/classify_release.py"]) == ("documents", ())
    assert classify(["scripts/ci/classify_release.py", "minimoi_portal/app.py"]) == ("domain", ("portal",))
    assert classify(["scripts/ci/other_script.py"]) == ("full", ALL_SERVICES)   # only the exact path


def test_dormant_master_craftsman_files_redeploy_nothing_until_a_service_uses_them():
    assert classify(["docker/mc-agent/openclaw.json", "docker/mc-agent/workspace/AGENTS.md",
                     "docker/mc-agent/mc-key-check.sh", "docker/mc-agent/start-mc.sh",
                     "docker/Dockerfile.mc-agent", "docker-compose.mc.yml"]) == ("documents", ())
    # Guard: the day production's deploy path uses MC's image or files, this
    # test fails and that change must classify them as a real service.
    root = Path(__file__).resolve().parent.parent
    users = []
    import re
    for path in (root / ".github/workflows/deploy.yml", root / "scripts/operations/deploy_scoped_release.sh",
                 root / "docker-compose.prod.yml", root / "docker-compose.yml", root / "scripts/staging/build.sh"):
        text = path.read_text()
        if path.name == "deploy.yml":
            # The one MC reference the release may hold (#550): a read of the tag MC's own container runs, compared with
            # the release, to say "MC agent release needed". It never builds, pulls or deploys MC's image.
            assert "docker/mc-agent" not in text and "deploy_mc_container_ec2" not in text and "cos-scheduler:mc-agent" not in text
            text = re.sub(r"minimoi-mc-agent|deploy-mc-agent\.yml|mc-agent-v[^\s\"']*|--mc-agent[-a-z]*", "", text)
        # A host data folder MC's own stack mounts: CoS's container pins it and the release checks it. Not MC's image or files.
        text = text.replace("data/guild/mc-agent-evidence", "")
        if "docker/mc-agent" in text or "Dockerfile.mc-agent" in text or "mc-agent" in text:
            users.append(path.name)
    assert users == []
    # Only MC's own Dockerfile builds from docker/mc-agent/.
    # Instructions only: a comment that names another image's file builds nothing from it.
    def builds_from(path):
        return any("docker/mc-agent/" in line for line in path.read_text().splitlines() if not line.lstrip().startswith("#"))
    builders = sorted(p.name for p in (root / "docker").glob("Dockerfile*") if builds_from(p))
    assert builders == ["Dockerfile.mc-agent"]


def test_cos_contracts_restart_only_the_scheduler_that_copies_them():
    assert classify(["contracts/cos/v1/store-command.schema.json"]) == ("domain", ("cos-scheduler",))
    dockerfile = (Path(__file__).resolve().parent.parent / "docker" / "Dockerfile.cos-scheduler").read_text()
    assert "COPY contracts/cos/ contracts/cos/" in dockerfile
    assert classify(["contracts/domain-api/v1/guild-board/tools.json"]) == ("full", ALL_SERVICES)


def test_production_builds_exactly_the_classifier_services():
    """A new build entry in deploy.yml (for example MC under another name) must
    be a classified service first (PR #260 review F2)."""
    import re
    root = Path(__file__).resolve().parent.parent
    text = (root / ".github/workflows/deploy.yml").read_text()
    built = tuple(re.findall(r"^\s+([a-z][a-z-]*)\) dockerfile=", text, re.M))
    assert built == ALL_SERVICES
    listed = re.search(r'ALL_SERVICES="([^"]+)"', text).group(1).split()
    assert tuple(listed) == ALL_SERVICES


def test_the_workshop_backend_deploys_the_portal_only():
    """The Workshop backend's consumer is the portal (and, for the journal alone, the scheduler image that runs the task
    service: see the test below); its laptop tools run in no service."""
    assert classify(["core/workshop_journal/journal.py"]) == ("domain", ("portal", "cos-scheduler"))
    backend = [
        "core/vault_t1/reader.py",
        "minimoi_portal/workshop/record.py", "scripts/workshop/workshop.py", "scripts/vault/vault.py",
        "tests/workshop_journal/test_journal.py", "tests/test_credential_scrub.py",
    ]
    assert classify(backend) == ("domain", ("portal",))
    assert classify(["scripts/workshop/workshop.py", "scripts/vault/vault.py"]) == ("documents", ())
    # The Guild screens' own helpers (agent-turn writer and scheduled-job judge) are portal-only too, and the
    # laptop tools that drive them run in no service.
    assert classify(["core/agent_turns/writer.py"]) == ("domain", ("portal",))
    # core/jobs also reaches the helpers (the Apprentice's scheduled health check, FF-19), which run the scheduler image.
    assert classify(["core/jobs/judge.py"]) == ("domain", ("portal", "cos-scheduler"))
    assert classify(["tools/workshop/topic_inbox.py", "scripts/release/exclude_reserve_pages.py"]) == ("documents", ())
    # Neighbours keep their old ownership: only these exact places moved.
    assert classify(["core/other_module.py"]) == ("domain", ("portal", "curator", "german", "portuguese", "system-bot", "cos-bot", "cos-scheduler"))
    assert classify(["scripts/other_tool.py"]) == ("full", ALL_SERVICES)


def test_only_the_exact_scrub_files_reach_portal_tutor_and_cos_consumers():
    for path in ("utils/credential_scrub.py", "utils/payment_scrub.py"):
        assert classify([path]) == ("domain", ("portal", "german", "portuguese", "cos-bot", "cos-scheduler"))
    assert classify(["utils/credential_scrub.py.bak"]) == classify(["utils/other_helper.py"])     # neighbours keep the shared rule
    assert classify(["utils/credential_scrub.pyc"])[1] == classify(["utils/other_helper.py"])[1]
    # Both tutor images take the whole repository, and nothing keeps these files out of them.
    root = Path(__file__).resolve().parent.parent
    ignored = [line.strip() for line in (root / ".dockerignore").read_text().splitlines()]
    assert not [line for line in ignored if line.lstrip("/").startswith(("utils", "**/utils", "*.py")) and line not in ("*.pyc", "*.pyo", "*.pyd")]
    for tutor in ("german", "portuguese"):
        assert "\nCOPY . .\n" in (root / f"docker/Dockerfile.{tutor}").read_text()


# --- the ownership guard -------------------------------------------------------------------------------------------------
# The backend ownership above is honest only while no unclassified service imports it. The guard reads each file's
# imports with the parser (so formatting, aliases, parentheses and nesting do not matter) and also looks for string-named dynamic
# imports. Importing the portal's own facade (minimoi_portal.workshop) counts as using the backend, because the facade wraps it.
import ast

WORKSHOP_BACKEND_MODULES = ("core.workshop_journal", "core.vault_t1", "core.agent_turns", "core.jobs", "utils.credential_scrub",
                            "utils.payment_scrub", "minimoi_portal.workshop")
# Where an import of the backend is expected: its own code, the portal, laptop tools, tests, and project homes.
BACKEND_IMPORT_ALLOWED = ("core/workshop_journal/", "core/vault_t1/", "core/agent_turns/", "core/jobs/", "utils/credential_scrub.py",
                          "utils/payment_scrub.py", "minimoi_portal/", "scripts/workshop/", "scripts/vault/", "scripts/release/",
                          "tools/workshop/", "scripts/dev/", "tests/", "prototype-lab/", "planning-studio/")
# Exact new homes and only their actual backend dependencies, not a package/domain waiver.
BACKEND_IMPORT_EXPECTED = {
    # Dev Vault's feed and ask (04481770): read job status only, and they run on the Dev host, not in a release image.
    # The public-history leak scan (#612, PR 613): borrows the shared secret patterns; runs on the Mac, no running service imports it.
    "core/leak_scan.py": ("utils.credential_scrub",),
    # The owner's words are scrubbed before they pass between a partner and a tutor. Loaded by the portal, cos-scheduler,
    # German and Portuguese, all of which a change to either file rebuilds.
    "core/domain_operations/partner_selection.py": ("utils.credential_scrub", "utils.payment_scrub"),
    "scripts/memory/dev_ask.py": ("core.jobs.status",),
    "scripts/memory/dev_feed.py": ("core.jobs",),
    "scripts/staging/backup_staging.py": ("core.jobs",),     # the daily staging backup reports to the Dev watchdog
    # INIT-2026-0029 blocks 4 and 7: the outside watcher (Mac) and the morning record's gatherer (staging host). Both
    # run from their own installed copies, in no release image.
    "scripts/watch/watch.py": ("core.jobs",),
    "scripts/watch/install_mac.py": ("core.jobs",),
    "scripts/morning/gather.py": ("core.jobs",),
    # MC's live-status reading checks staging's delivery record with core.jobs.health (issue 952). It is loaded by the
    # portal only, which any core/jobs change rebuilds.
    "core/mc_tools/readings.py": ("core.jobs.health",),
    # P2-01. Both serving images rebuild on jobs changes. Only the read-only delivery parser is needed.
    "core/partner_work/delivery.py": ("core.jobs.health.read_delivery",),
    # The cube (INIT-2026-0038): job reports become events, and the outside signal's address. Both run in the portal image
    # only (the portal and the supervisor), which any core/jobs change rebuilds.
    "core/occurrences/producers.py": ("core.jobs.health",),
    "core/cube/warn.py": ("core.jobs.deadman",),
    "core/cube/turns.py": ("utils.credential_scrub",),   # in the portal and CoS images, which any utils change rebuilds
    # A refused host read names its path in the portal's log, scrubbed (issue 1019). Loaded by the portal only.
    "core/mc_tools/host_files.py": ("utils.credential_scrub",),
    "core/meeting_care.py": ("utils.credential_scrub",),   # read by the portal and cos-scheduler, which that file rebuilds
    "core/morning/record.py": ("utils.credential_scrub",),   # in the portal image, which any utils change rebuilds
    # Pure Board text policy moved from the portal; all classified Guild consumers ship utils.
    "domains/guild/board_text.py": ("utils.payment_scrub",),
    "core/memory_ask/context.py": ("utils.credential_scrub", "utils.payment_scrub"),
    "core/memory_ask/querylog.py": ("core.agent_turns.writer",),
    "core/memory_backup/backup.py": ("core.vault_t1.reader", "core.vault_t1.portable", "core.jobs.batch_window"),
    "core/memory_backup/production.py": ("core.vault_t1.reader", "core.vault_t1.portable"),
    "core/memory_index/embedder.py": ("core.jobs.batch_window",),
    "core/memory_index/indexer.py": ("core.jobs.batch_window",),
    "core/memory_sync/versions.py": ("core.vault_t1.reader",),
    "core/memory_sync/sync.py": ("core.jobs", "core.vault_t1.reader"),
    "core/memory_sync/apply.py": ("core.jobs", "core.vault_t1.portable", "core.vault_t1.reader"),
    "core/memory_sync/mc_pull.py": ("core.jobs",),
    "core/memory_shelf/approvals.py": ("core.vault_t1.reader",),
    "core/memory_shelf/cli.py": ("core.vault_t1.reader",),
    "core/memory_shelf/watchers.py": ("core.jobs.batch_window",),
    "scripts/mc/morning.py": ("core.jobs.registry", "core.jobs.schedule", "core.jobs.status"),
    "scripts/mc/github_awareness.py": ("core.jobs.registry", "core.jobs.status"),
    "scripts/rooms/archive.py": ("core.jobs.registry", "core.jobs.schedule", "core.jobs.status"),
    "scripts/rooms/production_connector.py": ("core.jobs.status",),
    # The fresh meeting seats' monitor (issue 973) writes the same job status files; a workstation tool, in no image.
    "scripts/rooms/fresh_seats.py": ("core.jobs.status",),
    # The agents' action-waiting CLI (Mac only) scrubs the words of its fallback Telegram message.
    "scripts/agents/waiting.py": ("utils.credential_scrub", "utils.payment_scrub"),
    # The Mac's connection manager (#784 Part A, 81f69e16): its 5-minute Telegram backstop sends through core.jobs.alert.
    # It runs from the Mac's agent-code snapshot under launchd; no release image runs it (GUILD_LOCAL_TOOLS).
    "scripts/agent_connection.py": ("core.jobs.alert",),
    "core/memory_shelf/render.py": ("utils.credential_scrub", "utils.payment_scrub"),
    "core/memory_shelf/report.py": ("core.jobs",),
    "scripts/jobs/watchdog.py": ("core.jobs",),
    # FF-19 (#537): the daily health check and the cross-host pull read job status only; host tools, not a release image.
    "scripts/jobs/daily_health.py": ("core.jobs",),
    "scripts/jobs/pull_health.py": ("core.jobs",),
    "scripts/jobs/helper_check.py": ("core.jobs",),
    "scripts/jobs/planning_health.py": ("core.jobs.registry", "core.jobs.status"),
    # The two-layer health checks (28 Nov 2026): host tools (EC2 jobs-tools; canary_emit on the Mac), not a release image.
    "scripts/jobs/service_probes.py": ("core.jobs",),
    "scripts/jobs/functional_weekly.py": ("core.jobs",),
    "scripts/jobs/canary_emit.py": ("core.jobs",),
    # The Apprentice's scheduled health check (FF-19): helpers run the cos-scheduler image, which a core/jobs change rebuilds.
    "services/helper_seats/types.py": ("core.jobs",),
    # MC's voice status digest (#542), in the portal, which a core/jobs change rebuilds.
    "core/realtime_voice/status_digest.py": ("core.jobs.health", "core.jobs.registry"),
    # The current-state block: read in the portal, shown by the portal and cos-scheduler; a core/jobs change rebuilds both.
    "core/current_state/__init__.py": ("core.jobs.health", "core.jobs.registry"),
    "scripts/memory/daily_watch.py": ("core.jobs",),
    "scripts/memory/index_job.py": ("core.jobs",),
    # MC learning (Codex's MC runtime work, 24 Oct): portal-owned, reached through mc_tools_wiring and the MC tools
    # listener inside the portal image. Exact dependencies only.
    "core/mc_learning/annotation_actions.py": ("core.workshop_journal.errors",),
    "core/mc_learning/annotation_shelf.py": ("core.vault_t1.reader", "core.workshop_journal.errors", "core.workshop_journal.fsutil"),
    "core/mc_learning/corrections.py": ("core.workshop_journal.errors",),
    "core/mc_learning/floor_source.py": ("utils.credential_scrub", "utils.payment_scrub"),
    "core/mc_learning/statement_journal.py": ("core.workshop_journal.errors", "core.workshop_journal.fsutil"),
    "core/mc_learning/statement_shelf.py": ("core.vault_t1.reader", "core.workshop_journal.errors", "core.workshop_journal.fsutil"),
    # Work artifacts and helper return (W3, 11 Nov 2026): the portal and the cos-scheduler image, which in production also
    # runs the partnership task service. A journal change rebuilds both (classify_release: core/workshop_journal/).
    "core/lead_wake/review.py": ("core.workshop_journal.artifacts",),
    "core/work_artifacts.py": ("core.workshop_journal",),
    "services/partnership_tasks/http_api.py": ("core.workshop_journal.errors",),
    "services/partnership_tasks/work_artifact_source.py": ("core.workshop_journal",),
    # The task service uses atomic job-file writes for receipts and scrubs
    # repository text. Both dependencies already rebuild its scheduler image.
    "services/partnership_tasks/planning_studio.py": ("core.jobs.status",),
    "services/partnership_tasks/team_repositories.py": ("utils.credential_scrub",),
    "services/partnership_tasks/notebook.py": ("utils.credential_scrub",),
    # INIT-2026-0024. These run in the portal and scheduler images, and a change to what they read rebuilds both: the
    # publication candidate's writer and its kept files, and the agent-work read (its journal and its scrubbed text).
    "core/agent_publisher/retained.py": ("core.workshop_journal.artifacts",),
    "services/partnership_tasks/publication_candidates.py": ("core.workshop_journal.errors",),
    "services/partnership_tasks/agent_work_journal.py": ("core.workshop_journal.artifacts",),
    "services/partnership_tasks/agent_work_view.py": ("utils.credential_scrub",),
    # INIT-2026-0024, not run by any service yet: the publisher's base check, the kept-file read, the return of a finished
    # run, and the coordinator's local design.
    "core/agent_publisher/git_base.py": ("core.workshop_journal.artifacts",),
    "services/partnership_tasks/agent_work_retained.py": ("core.workshop_journal.artifacts",),
    "services/agent_terminal_return/passive.py": ("core.workshop_journal.artifacts",),
    "services/agent_coordinator/local_design.py": ("core.workshop_journal.journal",),
}
SKIPPED_DIRS = {".git", "node_modules", "venv", "ai-env", ".venv", "_working", ".claude", "__pycache__"}


def _imported_names(source):
    """Every module name a file imports: ``import a.b``, ``from a import b`` (as a.b), ``from a.b import c``, and
    ``importlib.import_module("a.b")`` / ``__import__("a.b")`` with a literal name. Relative imports stay inside their package."""
    names = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and not node.level:
            base = node.module or ""
            names.add(base)
            names.update(f"{base}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Call):
            func = node.func
            called = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if called in ("import_module", "__import__") and node.args:
                arg = node.args[0]
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    names.add(arg.value)
    return names


def _all_imports(rel, source):
    """``_imported_names`` plus the file's relative imports, resolved from its place in the repository."""
    names, package = _imported_names(source), rel.parent.parts
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom) and node.level:
            base = ".".join((*package[:len(package) - node.level + 1], *([node.module] if node.module else [])))
            names |= {base, *(f"{base}.{a.name}" for a in node.names)}
    return names


def _uses_workshop_backend(source):
    return any(name == module or name.startswith(module + ".")
               for name in _imported_names(source) for module in WORKSHOP_BACKEND_MODULES)


def _backend_importers(root):
    found = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if SKIPPED_DIRS.intersection(rel.split("/")) or rel.startswith(BACKEND_IMPORT_ALLOWED):
            continue
        try:
            used = {name for name in _imported_names(path.read_text(errors="ignore"))
                    if any(name == module or name.startswith(module + ".") for module in WORKSHOP_BACKEND_MODULES)}
            # AST records both package and imported leaf; judge the most specific dependency.
            used = {name for name in used if not any(other.startswith(name + ".") for other in used)}
            expected = BACKEND_IMPORT_EXPECTED.get(rel, ())
            if any(not any(name == module or name.startswith(module + ".") for module in expected) for name in used):
                found.append(rel)
        except SyntaxError:
            continue
    return found


def test_the_ownership_guard_sees_every_ordinary_way_to_import_the_backend(tmp_path):
    forms = {
        "direct": "import core.workshop_journal.journal\n",
        "aliased": "import core.vault_t1.reader as reader\n",
        "from_module": "from core.workshop_journal.brief import build\n",
        "from_package": "from core import workshop_journal\n",
        "from_package_many": "from core import (\n    get_secret,\n    workshop_journal as wj,\n)\n",
        "from_utils": "from utils import credential_scrub\n",
        "from_utils_module": "from utils.credential_scrub import scrub\n",
        "facade_class": "from minimoi_portal.workshop.record import Workshop\n",
        "facade_package": "from minimoi_portal import workshop\n",
        "facade_import": "import minimoi_portal.workshop.observer\n",
        "nested_in_function": "def late():\n    from core import workshop_journal\n    return workshop_journal\n",
        "importlib": "import importlib\nmod = importlib.import_module('core.workshop_journal.journal')\n",
        "dunder": "mod = __import__('core.vault_t1.reader')\n",
    }
    for name, source in forms.items():
        folder = tmp_path / name / "domains" / "cos"
        folder.mkdir(parents=True)
        (folder / "consumer.py").write_text(source)
        assert _backend_importers(tmp_path / name) == ["domains/cos/consumer.py"], name


def test_the_morning_gatherer_redeploys_nothing_and_the_portal_never_imports_it():
    for path in ("scripts/morning/gather.py", "scripts/morning/in_flight.py", "scripts/morning/install_staging.sh"):
        assert classify([path]) == ("documents", ()), path
    root = Path(__file__).resolve().parent.parent
    for path in (root / "minimoi_portal").rglob("*.py"):
        assert "scripts.morning" not in path.read_text(errors="ignore"), path


def test_the_ownership_guard_ignores_what_is_not_an_import_or_is_allowed(tmp_path):
    quiet = {
        "domains/cos/mention.py": "# core.workshop_journal is documented elsewhere\nNAME = 'from core import workshop_journal'\n",
        "domains/cos/neighbours.py": "from core import get_secret\nfrom utils import other_helper\nfrom minimoi_portal import app\n",
        "domains/cos/relative.py": "from . import workshop_journal\n",
        "minimoi_portal/guild_ui/screen.py": "from core.workshop_journal import brief\n",
        "scripts/workshop/workshop.py": "from minimoi_portal.workshop.record import Workshop\n",
        "tests/workshop_journal/test_x.py": "import core.workshop_journal\n",
        "venv/lib/site.py": "import core.workshop_journal\n",
    }
    for rel, source in quiet.items():
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source)
    (tmp_path / "domains" / "cos" / "broken.py").write_text("def (:\n")              # unparseable files are skipped, not crashed on
    assert _backend_importers(tmp_path) == []


def test_handoff_delivery_owns_only_the_reader(tmp_path):
    """P2-01. The two images must pick up parser changes. No other jobs import is admitted here."""
    assert set(classify(["core/jobs/health.py"])[1]) >= {"portal", "cos-scheduler"}
    rel = "core/partner_work/delivery.py"
    consumer = tmp_path / rel
    consumer.parent.mkdir(parents=True)
    consumer.write_text("from core.jobs.health import read_delivery\n")
    assert _backend_importers(tmp_path) == []
    consumer.write_text("from core.jobs.health import publish\n")
    assert _backend_importers(tmp_path) == [rel]


def test_no_other_service_imports_the_workshop_backend():
    """New production consumers or unexpected dependencies in the exact laptop/context homes must update ownership."""
    assert _backend_importers(Path(__file__).resolve().parent.parent) == []


# Guild request/limit helpers are used by the portal and the laptop agents.
# Keep their release ownership coupled to actual imports and startup wiring.
GUILD_MODULES = ("core.agent_requests", "core.limits", "services.agent_installer",
                 "scripts.agent_connection", "scripts.agent_requests")
GUILD_ALLOWED_PREFIXES = ("core/agent_requests/", "minimoi_portal/", "tests/",
                          "prototype-lab/projects/project-records-room-poc/tests/",
                          "services/rooms_connector/", "services/rooms_worker/",
                          "services/agent_installer/")
GUILD_ALLOWED_FILES = {"core/limits.py", "scripts/agent_connection.py", "scripts/agent_requests.py",
                       "scripts/rooms/production_connector.py",
                       # MC tools served by the portal's MC tools listener (Codex's MC runtime work, 24 Oct).
                       "core/mc_tools/agent_contact.py", "core/mc_tools/approved_handoff.py", "core/mc_tools/task_watch.py",
                       # MC's typed requests (front door spec §4.2), the same listener.
                       "core/mc_tools/service.py",
                       # The supervision sync's relay of MC's front-door requests, served by the portal (27 Oct).
                       "core/supervision/relay.py",
                       # Host bridge (runs from the installed agent-bridge bundle on the Mac host; no production image).
                       "scripts/mc_host/agent_worker.py", "scripts/mc_host/claude_send_guard.py",
                       # Staging's Grok connection: a LaunchAgent on the owner's Mac, installed by
                       # install_grok_responder_dev.sh; no production image holds it.
                       "scripts/mc_host/grok_responder.py",
                       # Who holds Claude Code's address, for the managed helper's guard (a4309189, in 81f69e16). Both partners
                       # import the module, but only the portal reaches the ledger: Chief of Staff passes no root
                       # (domains/cos/pending_routes.ledger_root), so a core/agent_requests change stays portal-only.
                       # test_chief_of_staff_never_reads_the_guild_ledger pins that.
                       "core/pending_actions/hands.py",
                       # The Cube reads what an acceptance looks like (ledger.accepted). Only its pass loads the file, and the pass runs in
                       # the portal or in the supervisor, both from the portal image. test_only_the_cubes_pass_loads_its_obligations pins that.
                       "core/cube/obligations.py"}
SHARED_LIMIT_CONSUMERS = {"core/realtime_voice/budget.py"}
LOCAL_GUILD_ALLOWED_PREFIXES = ("tests/", "prototype-lab/projects/project-records-room-poc/tests/",
                                "services/rooms_connector/", "services/rooms_worker/", "services/agent_installer/")
LOCAL_GUILD_ALLOWED_FILES = {"scripts/agent_connection.py", "scripts/agent_requests.py"}


# The only files outside core/agent_requests/ that may import what the Mac's connections run (AGENT_CONNECTION_LOCAL_FILES).
CONNECTION_TOOLS = {"scripts/agent_connection.py", "scripts/rooms/production_connector.py"}


def _guild_importers(root):
    found = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if SKIPPED_DIRS.intersection(rel.split("/")):
            continue
        try:
            names = _imported_names(path.read_text(errors="ignore"))
        except SyntaxError:
            continue
        for module in GUILD_MODULES:
            if not any(name == module or name.startswith(module + ".") for name in names):
                continue
            if module == "core.limits" and rel in SHARED_LIMIT_CONSUMERS:
                continue
            # Core helpers may be consumed by the portal. Installer/CLI code is
            # documents-only, so even a new PORTAL consumer must trip the guard.
            prefixes, files = ((GUILD_ALLOWED_PREFIXES, GUILD_ALLOWED_FILES) if module.startswith("core.")
                               else (LOCAL_GUILD_ALLOWED_PREFIXES, LOCAL_GUILD_ALLOWED_FILES))
            if not rel.startswith(prefixes) and rel not in files:
                found.append(rel)
                break
    return found


def test_only_the_cubes_pass_loads_its_obligations():
    """A core/agent_requests change releases the portal alone, so no service with another image may load the Cube's reader of it."""
    root, homes = Path(__file__).resolve().parent.parent, {"core.cube.obligations": set(), "core.cube.passes": set()}
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if SKIPPED_DIRS.intersection(rel.split("/")) or rel.startswith("tests/"):
            continue
        try:
            source = path.read_text(errors="ignore")
            names = _imported_names(source)
            if rel.startswith("core/cube/"):
                names |= {f"core.cube.{a.name}" for n in ast.walk(ast.parse(source)) if isinstance(n, ast.ImportFrom) and n.level == 1 and not n.module
                          for a in n.names}
        except SyntaxError:
            continue
        for module, found in homes.items():
            if module in names:
                found.add(rel)
    assert homes == {"core.cube.obligations": {"core/cube/passes.py"},
                     "core.cube.passes": {"minimoi_portal/guild_ui/cube.py", "services/supervisor/main.py"}}


def test_guild_backend_and_laptop_tools_keep_the_release_on_portal():
    assert classify(["core/agent_requests/ledger.py",
                     "scripts/agent_requests.py", "scripts/agent_connection.py",
                     "services/agent_installer/installer.py"]) == ("domain", ("portal",))
    assert classify(["scripts/agent_connection.py", "services/agent_installer/installer.py"]) == ("documents", ())
    assert classify(["core/limits.py"]) == ("domain", ("portal", "cos-bot", "cos-scheduler"))
    assert classify(["core/realtime_voice/budget.py"]) == ("domain", ("portal", "german", "portuguese", "cos-bot", "cos-scheduler"))
    # Similar names do not inherit this exception.
    assert classify(["core/limits_extra.py"])[1] == ALL_SERVICES[:7]
    assert classify(["scripts/agent_connection_extra.py"]) == ("full", ALL_SERVICES)
    assert classify(["services/agent_installer_extra/start.py"]) == ("full", ALL_SERVICES)


def test_guild_guard_detects_new_consumers_even_with_dynamic_or_aliased_imports(tmp_path):
    forms = ["from core import limits as caps", "from core.agent_requests import ledger",
             "import services.agent_installer.installer as installer",
             "import importlib; importlib.import_module('core.agent_requests.connection')",
             "from scripts import agent_connection"]
    for index, source in enumerate(forms):
        root = tmp_path / str(index)
        target = root / "domains" / "cos" / "consumer.py"
        target.parent.mkdir(parents=True)
        target.write_text(source)
        assert _guild_importers(root) == ["domains/cos/consumer.py"]


def _connection_importers(root):
    """Files that import a module only the Mac's connections run, and are neither one of them nor one of their two Mac tools."""
    from scripts.ci.classify_release import AGENT_CONNECTION_LOCAL_FILES
    modules = tuple(f[:-3].replace("/", ".") for f in AGENT_CONNECTION_LOCAL_FILES)
    found = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if (SKIPPED_DIRS.intersection(rel.split("/")) or rel.startswith(("tests/", "prototype-lab/", "planning-studio/"))
                or rel in AGENT_CONNECTION_LOCAL_FILES | CONNECTION_TOOLS):
            continue
        try:
            names = _all_imports(path.relative_to(root), path.read_text(errors="ignore"))
        except SyntaxError:
            continue
        if any(n == m or n.startswith(m + ".") for n in names for m in modules):
            found.append(rel)
    return found


def test_a_change_to_the_mac_connections_releases_nothing_and_its_neighbours_release_the_portal():
    from scripts.ci.classify_release import AGENT_CONNECTION_LOCAL_FILES, GUILD_LOCAL_TOOLS
    root = Path(__file__).resolve().parent.parent
    assert CONNECTION_TOOLS <= GUILD_LOCAL_TOOLS
    for path in AGENT_CONNECTION_LOCAL_FILES:
        assert (root / path).is_file(), path
        assert classify([path]) == ("documents", ()), path
    # Every other file there, and a new or similarly named one, still releases the portal.
    others = {p.relative_to(root).as_posix() for p in (root / "core/agent_requests").glob("*.py")} - AGENT_CONNECTION_LOCAL_FILES
    for path in others | {"core/agent_requests/new_module.py", "core/agent_requests/connection.py.bak"}:
        assert classify([path]) == ("domain", ("portal",)), path


def test_only_the_macs_own_tools_import_the_connection_files(tmp_path):
    assert _connection_importers(Path(__file__).resolve().parent.parent) == []
    forms = {"minimoi_portal/guild_ui/consumer.py": "def late():\n    from core.agent_requests import processes\n",
             "services/supervisor/consumer.py": "import core.agent_requests.connection as c\n",
             "domains/cos/consumer.py": "import importlib\nm = importlib.import_module('core.agent_requests.work_trees')\n",
             # A file the portal does load may not bring one in either, by its full name or a relative one.
             "core/agent_requests/ledger.py": "from core.agent_requests.thread_sessions import ThreadSessions\n",
             "core/agent_requests/__init__.py": "from . import claude_stream\n",
             "core/agent_requests/status_v2.py": "from .codex_app_server import CodexAppServerProvider\n"}
    for index, (rel, source) in enumerate(forms.items()):
        target = tmp_path / str(index) / rel
        target.parent.mkdir(parents=True)
        target.write_text(source)
        assert _connection_importers(tmp_path / str(index)) == [rel]


def test_chief_of_staff_never_reads_the_guild_ledger(monkeypatch):
    """core/pending_actions/hands.py is a GUILD_ALLOWED_FILES entry only because Chief of Staff passes no ledger root, so her
    images never run the core.agent_requests import and a ledger change rebuilds the portal alone. If she gains a root,
    classify_release must rebuild cos-scheduler for core/agent_requests/ too, and this test must change with it."""
    import sys
    import types
    from core.pending_actions import hands
    from domains.cos import pending_routes
    # No connection mirror here: since #780's fix (88be4332) an unreadable mirror counts as managed and holds the task,
    # and other tests leave DATABASE_URL=postgresql://unused behind (tests/supervision/test_supervision.py).
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert pending_routes.ledger_root() is None
    reads = []
    package, ledger = types.ModuleType("core.agent_requests"), types.ModuleType("core.agent_requests.ledger")
    ledger.connection_owner = lambda root, agent: reads.append((root, agent))      # hands.py swallows errors, so record instead
    package.ledger = ledger
    monkeypatch.setitem(sys.modules, "core.agent_requests", package)
    monkeypatch.setitem(sys.modules, "core.agent_requests.ledger", ledger)
    row = {"kind": "send", "addressee": "Claude Code", "text": "check the voice on Dev"}
    assert pending_routes.platform_hold()(row) is None
    assert hands.present_pending([], pending_routes.ledger_root()) == []
    assert reads == []
    hands.claude_code_name("/a/root")                                               # the portal's path does read it
    assert reads == [("/a/root", "claude-code")]
    assert classify(["core/agent_requests/ledger.py"]) == ("domain", ("portal",))


def test_guild_runtime_has_no_unclassified_production_consumer():
    root = Path(__file__).resolve().parent.parent
    assert _guild_importers(root) == []
    markers = ("agent_installer", "agent_connection.py", "agent_requests.py",
               "core.agent_requests", "core/agent_requests", "core.limits", "core/limits.py",
               "rooms_worker", "rooms_connector", "rooms-worker", "rooms-connector")
    # A new production entrypoint/mount must update service ownership too.
    paths = [root / "docker-compose.prod.yml", root / "docker-compose.yml", root / "scripts/operations/deploy_scoped_release.sh"]
    # deploy.yml builds the rooms-worker image and refreshes Guildhall (#550): allowed because the classifier owns those
    # paths as the guildhall target, which this checks; the other markers stay out of it.
    assert guildhall(["services/rooms_worker/worker.py"], ())["rooms_worker_image"] is True
    deploy = (root / ".github/workflows/deploy.yml").read_text()
    assert "uses: ./.github/workflows/rooms-worker-image.yml" in deploy and "guildhall_prod.sh refresh" in deploy
    deploy = deploy.replace("rooms-worker-image.yml", "").replace("rooms_worker_image", "")
    assert not [m for m in markers if m in deploy]
    paths.extend(p for p in (root / "docker").rglob("*") if p.is_file()
                 and p.name not in {"Dockerfile.rooms-worker", "Dockerfile.rooms-codex", "requirements.rooms-worker.txt"}
                 and "mc-agent" not in str(p))
    violations = [(str(p.relative_to(root)), marker) for p in paths for marker in markers if marker in p.read_text(errors="ignore")]
    assert violations == []


def test_portal_cannot_silently_start_using_documents_only_agent_tools(tmp_path):
    for module in ("services.agent_installer.installer", "scripts.agent_connection", "scripts.agent_requests"):
        path = tmp_path / "minimoi_portal" / "consumer.py"
        path.parent.mkdir(exist_ok=True)
        path.write_text(f"import {module}\n")
        assert _guild_importers(tmp_path) == ["minimoi_portal/consumer.py"]
    path.write_text("from core.agent_requests import ledger\nfrom core import limits\n")
    assert _guild_importers(tmp_path) == []


# The MC delegation runner: the portal and scheduler images read exact files (through the dispatcher and core/agent_requests);
# the rest runs only in the Mac runner's own bundle and in the new worker an operator installs. Keep that ownership coupled to actual imports, as for the Guild helpers.
MC_RUNNER = "core.mc_delegation_runner"
MC_DISPATCHER = "core.mc_delegation_dispatcher"
# Portal-owned homes that may read the runner's portal files (and nothing else of the runner).
MC_RUNNER_PORTAL_HOMES = ("minimoi_portal/", "core/mc_delegation_dispatcher/", "core/agent_requests/")
# Who may import the portal's dispatcher: the portal, the dispatcher itself, the Mac runner's client of its door, and
# build supervision (core/supervision/, in the portal image with the supervisor): its check-in reads the runtime's
# snapshot and shares its delegation rules, and its runtime link is the owner path (host runtime S1-G).
# The task service and partnership worker (scheduler image, and the portal's client of them) compile, admit and read cards with
# it (B4 v0.6); paid-work grants and the provider broker are loaded by the dispatcher itself. A dispatcher change rebuilds both
# images (the core/ fallback), and so does a change to the runner files it carries (MC_RUNNER_SCHEDULER_FILES).
MC_DISPATCHER_HOMES = ("minimoi_portal/", "core/mc_delegation_dispatcher/", "core/supervision/", "services/partnership_tasks/",
                       "core/minimoi_actions/", "services/agent_provider_broker/")
# INIT-2026-0024's new worker, its publisher and their operator tools: installed by an operator, carried by no release. They may
# use the whole runner and the dispatcher. test_live_services_reach_only_the_runner_files_they_release keeps that true: it
# follows the live services' real imports and fails when one of them starts to load a file from here.
NEW_WORKER_HOMES = ("services/agent_executor_build/", "services/agent_executor_linux/", "services/agent_executor_observer/",
                    "services/agent_executor_runtime/", "services/agent_publisher_runtime/")
# The same, for the dispatcher alone: the new worker's admission, and the recovery rehearsal an operator runs by hand.
NEW_WORKER_FILES = {"services/agent_coordinator/executor_admission.py", "scripts/agent_framework_recovery/scenario.py"}
MC_DISPATCHER_FILES = {"core/mc_delegation_runner/cli.py",
                       "core/mc_delegation_runner/host.py",     # the door's one URL allowlist (S1-D review N4)
                       # P1-a: the witness reads the snapshot through the door's read path (its client's refusal of a
                       # redirect) and the authority file's host values; the supervisor runs the authority's timers.
                       "core/mc_delegation_runner/witness.py", "services/supervisor/main.py",
                       # MC's task tools compose cards with the authority's card catalogue (portal image).
                       "core/mc_tools/tasks_adapter.py"}


def _runner_names(rel, source):
    """``_imported_names`` plus the package's own relative imports, resolved, so a portal file's ``from . import x`` counts."""
    names = _imported_names(source)
    if rel.startswith("core/mc_delegation_runner/"):
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.ImportFrom) and node.level == 1:
                base = MC_RUNNER + (f".{node.module}" if node.module else "")
                names.add(base)
                names.update(f"{base}.{alias.name}" for alias in node.names)
    return names


# What the Mac's connections share with the runner beyond the portal files: ending a process group, and the builder's sandbox and
# command rules. Nothing else of the runner: publish.py, for one, can push, and a work session never pushes.
MC_RUNNER_CONNECTION_MODULES = (f"{MC_RUNNER}.runner", f"{MC_RUNNER}.commands")


def _mc_runner_importers(root):
    from scripts.ci.classify_release import AGENT_CONNECTION_LOCAL_FILES, MC_RUNNER_PORTAL_FILES
    portal_modules = tuple(MC_RUNNER + "." + Path(f).stem for f in MC_RUNNER_PORTAL_FILES if not f.endswith("__init__.py"))
    found = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if SKIPPED_DIRS.intersection(rel.split("/")) or rel.startswith(("tests/", "prototype-lab/", "planning-studio/", *NEW_WORKER_HOMES)):
            continue
        try:
            names = _runner_names(rel, path.read_text(errors="ignore"))
        except SyntaxError:
            continue
        used = {n for n in names if n == MC_RUNNER or n.startswith(MC_RUNNER + ".")}
        used = {n for n in used if not any(other.startswith(n + ".") for other in used)}      # judge the most specific module
        if rel.startswith("core/mc_delegation_runner/") and rel not in MC_RUNNER_PORTAL_FILES:
            allowed = (MC_RUNNER,)                                   # a runner-only file may use the whole package
        elif rel in AGENT_CONNECTION_LOCAL_FILES or rel == "scripts/agent_connection.py":
            allowed = (*portal_modules, *MC_RUNNER_CONNECTION_MODULES)   # Mac only: _connection_importers keeps services off them
        elif rel in MC_RUNNER_PORTAL_FILES or rel.startswith(MC_RUNNER_PORTAL_HOMES):
            allowed = portal_modules                                 # the portal side reaches only the portal files
        else:
            allowed = ()                                             # no other production code imports the runner
        if any(not any(n == m or n.startswith(m + ".") for m in allowed) for n in used):
            found.append(rel)
            continue
        if (any(n == MC_DISPATCHER or n.startswith(MC_DISPATCHER + ".") for n in names)
                and not rel.startswith(MC_DISPATCHER_HOMES) and rel not in MC_DISPATCHER_FILES | NEW_WORKER_FILES):
            found.append(rel)                                        # the dispatcher carries the runner's portal files
    return found


# What each release service starts from this code. Supervisor runs the portal image; the task service, the partnership worker and
# the helpers run the scheduler image.
LIVE_ENTRIES = {"portal": ("minimoi_portal", "services/supervisor"),
                "cos-scheduler": ("domains/cos", "services/partnership_tasks/http_api.py", "services/partnership_tasks/worker.py",
                                  "services/helper_seats")}


def _reached(root, starts):
    """Every repository file those entries load, following imports (also inside functions) from file to file: {file: loaded by}."""
    def file_of(module):
        base = root / module.replace(".", "/")
        return next((p for p in (base.with_suffix(".py"), base / "__init__.py") if module and p.is_file()), None)

    queue = [p for s in starts for p in ([root / s] if s.endswith(".py") else sorted((root / s).rglob("*.py")))]
    by = dict.fromkeys(queue)
    while queue:
        path = queue.pop()
        names = _all_imports(path.relative_to(root), path.read_text(errors="ignore"))
        names |= {".".join(n.split(".")[:i]) for n in names for i in range(1, n.count(".") + 1)}      # a package's __init__ runs too
        for found in filter(None, map(file_of, names)):
            if found not in by:
                by[found] = path
                queue.append(found)
    return {p.relative_to(root).as_posix(): q and q.relative_to(root).as_posix() for p, q in by.items()}


def test_live_services_reach_only_the_runner_files_they_release():
    """Read from the code, not from a list: every runner file a live service loads is released with that service, and no live
    service loads the Mac's or the new worker's own files. (8 Dec 2026: four files the scheduler loads released only the portal.)"""
    from scripts.ci.classify_release import AGENT_CONNECTION_LOCAL_FILES, MC_RUNNER_LOCAL_FILES
    root = Path(__file__).resolve().parent.parent
    for service, entries in LIVE_ENTRIES.items():
        reached = _reached(root, entries)
        runner = sorted(f for f in reached if f.startswith("core/mc_delegation_runner/"))
        assert "core/mc_delegation_runner/envelope.py" in runner                       # the trace works
        assert {f: reached[f] for f in runner if service not in classify([f])[1]} == {}, service
        assert "core/agent_requests/ledger.py" in reached                              # the folder's portal half is really loaded
        assert {f: by for f, by in reached.items() if f in MC_RUNNER_LOCAL_FILES | AGENT_CONNECTION_LOCAL_FILES | NEW_WORKER_FILES or f.startswith(NEW_WORKER_HOMES)} == {}, service


def test_the_trace_follows_relative_late_and_package_imports(tmp_path):
    for rel, source in {"svc/main.py": "def late():\n    from . import near\n", "svc/near.py": "from core.pkg.leaf import x\n",
                        "core/pkg/__init__.py": "from .side import y\n", "core/pkg/leaf.py": "x = 1\n", "core/pkg/side.py": "y = 1\n",
                        "core/pkg/unused.py": "z = 1\n"}.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(source)
    assert set(_reached(tmp_path, ("svc/main.py",))) == {"svc/main.py", "svc/near.py", "core/pkg/__init__.py", "core/pkg/leaf.py", "core/pkg/side.py"}


def test_mc_runner_files_redeploy_their_readers_or_nothing():
    from scripts.ci.classify_release import MC_RUNNER_LOCAL_FILES, MC_RUNNER_PORTAL_FILES, MC_RUNNER_SCHEDULER_FILES
    on_disk = {p.relative_to(Path(__file__).resolve().parent.parent).as_posix()
               for pattern in ("*.py", "*.json")                                 # code, and the launch policy's data file
               for p in (Path(__file__).resolve().parent.parent / "core" / "mc_delegation_runner").glob(pattern)}
    assert MC_RUNNER_PORTAL_FILES | MC_RUNNER_LOCAL_FILES == on_disk                  # every runner file has a decided owner
    assert not MC_RUNNER_PORTAL_FILES & MC_RUNNER_LOCAL_FILES
    assert MC_RUNNER_SCHEDULER_FILES < MC_RUNNER_PORTAL_FILES
    for path in MC_RUNNER_PORTAL_FILES:
        assert classify([path]) == ("domain", ("portal", "cos-scheduler") if path in MC_RUNNER_SCHEDULER_FILES else ("portal",)), path
    for path in MC_RUNNER_LOCAL_FILES:
        assert classify([path]) == ("documents", ()), path
    # Similar names, and new neighbours, keep the conservative core fallback.
    assert classify(["core/mc_delegation_runner/new_module.py"])[1] == ALL_SERVICES[:7]
    assert classify(["core/mc_delegation_runner/launch_env.py.bak"])[1] == ALL_SERVICES[:7]
    assert classify(["core/mc_delegation_runner_extra/workspace.py"])[1] == ALL_SERVICES[:7]


def test_the_agent_child_environment_change_redeploys_only_the_portal():
    assert classify(["core/agent_requests/claude_stream.py", "core/agent_requests/codex_app_server.py",
                     "core/mc_delegation_runner/launch_env.py", "core/mc_delegation_runner/workspace.py",
                     "scripts/ci/classify_release.py", "tests/mc_delegation_runner/test_launch_env.py"]) == ("domain", ("portal",))


def test_mc_runner_has_no_unclassified_production_consumer():
    root = Path(__file__).resolve().parent.parent
    assert _mc_runner_importers(root) == []
    # No production entrypoint starts the runner: it runs only from the Mac's own bundle. (P1-a's EC2 witness runs
    # the witness, a portal-side runner file, only from the runtime layer, docker-compose.runtime.prod.yml.)
    paths = [root / ".github/workflows/deploy.yml", root / "docker-compose.prod.yml",
             root / "docker-compose.yml", root / "scripts/operations/deploy_scoped_release.sh"]
    # INIT-2026-0024's new worker has its own images (docker/agent-framework-*): an operator builds them, and nothing else
    # here may name them.
    paths.extend(p for p in (root / "docker").rglob("*") if p.is_file()
                 and not p.relative_to(root / "docker").parts[0].startswith("agent-framework-"))
    assert [(str(p.relative_to(root)), word) for p in paths for word in ("mc_delegation_runner", "agent-framework-")
            if word in p.read_text(errors="ignore")] == []


def test_mc_runner_guard_detects_new_consumers_and_runner_only_files_reaching_the_portal(tmp_path):
    allowed = {"core/mc_delegation_dispatcher/store.py": "from core.mc_delegation_runner import envelope as env_mod\n",
               "core/mc_delegation_dispatcher/door.py": "def late():\n    from core.mc_delegation_runner.dispatcher_adapter import output_of\n",
               "core/agent_requests/claude_stream.py": "from core.mc_delegation_runner import launch_env\n",
               "core/agent_requests/processes.py": "from core.mc_delegation_runner.runner import _kill_group\n",
               "scripts/agent_connection.py": "from core.mc_delegation_runner.commands import builder_tmp\n",
               "minimoi_portal/guild_ui/jobs_wiring.py": "from core.mc_delegation_dispatcher.store import DispatcherStore\n",
               "core/mc_delegation_runner/workspace.py": "from core.mc_delegation_runner import launch_env\n",
               "core/mc_delegation_runner/runner.py": "from . import commands, envelope as env_mod, workspace\n",
               "core/mc_delegation_runner/cli.py": "from . import runner\nfrom core.mc_delegation_dispatcher.door import HttpDispatcher\n"}
    for rel, source in allowed.items():
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source)
    assert _mc_runner_importers(tmp_path) == []
    violations = {"domains/cos/consumer.py": "from core.mc_delegation_runner import launch_env\n",
                  "domains/german/aliased.py": "import core.mc_delegation_runner.envelope as e\n",
                  "services/usage/dynamic.py": "import importlib\nm = importlib.import_module('core.mc_delegation_runner.cli')\n",
                  "domains/curator/dispatcher.py": "from core.mc_delegation_dispatcher import store\n",
                  "minimoi_portal/runner_only.py": "from core.mc_delegation_runner import workspace\n",
                  "core/agent_requests/wider.py": "from core.mc_delegation_runner.runner import run_once\n",
                  "core/agent_requests/ledger.py": "from core.mc_delegation_runner import commands\n",
                  "core/agent_requests/work_trees.py": "from core.mc_delegation_runner import publish\n",
                  "scripts/agent_requests.py": "from core.mc_delegation_runner import commands\n",
                  "core/mc_delegation_runner/launch_env.py": "from . import workspace\n"}
    for rel, source in violations.items():
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        original = target.read_text() if target.exists() else None
        target.write_text(source)
        assert _mc_runner_importers(tmp_path) == [rel], rel
        if original is None:
            target.unlink()
        else:
            target.write_text(original)


def test_vault_release_ownership_separates_shared_context_and_portal_reports_from_local_ask():
    from scripts.ci.classify_release import VAULT_COS_FILES, VAULT_LOCAL_FILES, VAULT_SERVER_FILES
    for path in VAULT_COS_FILES:
        assert classify([path]) == ("domain", ("portal", "cos-bot", "cos-scheduler"))
    for path in (VAULT_LOCAL_FILES - VAULT_SERVER_FILES) | {"core/memory_shelf/inbox.py", "core/memory_shelf/watchers.py",
                                                            "core/memory_backup/backup.py", "core/memory_backup/production.py"}:
        assert classify([path]) == ("documents", ())
    # The production Vault Ask service runs the portal image: its modules redeploy the portal (17 Oct 2026).
    for path in VAULT_SERVER_FILES - VAULT_COS_FILES:
        assert classify([path]) == ("domain", ("portal",)), path
    assert classify(["core/memory_ask/new_consumer.py"])[1] == ALL_SERVICES[:7]
    assert classify(["core/memory_ask/context.py.bak"])[1] == ALL_SERVICES[:7]
    assert classify(["scripts/unclassified_vault_tool.py"]) == ("full", ALL_SERVICES)


def test_expected_vault_backend_homes_do_not_waive_unrelated_dependencies(tmp_path):
    for rel, modules in BACKEND_IMPORT_EXPECTED.items():
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("\n".join("import " + module for module in modules))
    assert _backend_importers(tmp_path) == []
    for rel, modules in BACKEND_IMPORT_EXPECTED.items():
        target = tmp_path / rel
        original = target.read_text()
        # A bare package is pruned beside a more specific import, so inject a leaf this home does not expect.
        unrelated = next(m for m in ("core.workshop_journal.journal", "utils.payment_scrub")
                         if not any(m == e or m.startswith(e + ".") for e in modules))
        target.write_text(original + f"\nimport {unrelated}\n")
        assert _backend_importers(tmp_path) == [rel]
        target.write_text(original)


def _vault_runtime_importers(root):
    """Exact report readers may serve portal metadata; local Ask/custody stays laptop-only."""
    from scripts.ci.classify_release import VAULT_COS_FILES, VAULT_LOCAL_FILES, VAULT_LOCAL_PREFIXES, LOCAL_TOOL_FILES, REGRESSION_REPORT_FILES
    packages = ("core.memory_ask", "core.memory_shelf", "core.memory_index", "core.memory_backup", "core.workshop_journal.vault_export") + tuple(
        path[:-3].replace("/", ".") for path in LOCAL_TOOL_FILES)
    expected_host = {"domains/cos/vault_context.py": ("core.memory_ask.consumer",),
                     "minimoi_portal/guild_ui/mc_regression.py": ("core.memory_ask.regression", "core.memory_ask.runner"),
                     # MC learning, portal-owned; only shelf modules that ship in the portal image (VAULT_SERVER_FILES).
                     "core/mc_learning/annotation_shelf.py": ("core.memory_shelf.bundle", "core.memory_shelf.codes", "core.memory_shelf.sessions",
                                                              "core.memory_shelf.shelf", "core.memory_shelf.ulid"),
                     "core/mc_learning/corrections.py": ("core.memory_shelf.render",),
                     "core/mc_learning/floor_source.py": ("core.memory_shelf.render",),
                     "core/mc_learning/statement_journal.py": ("core.memory_shelf.fsio", "core.memory_shelf.record", "core.memory_shelf.render",
                                                               "core.memory_shelf.ulid"),
                     "core/mc_learning/statement_shelf.py": ("core.memory_shelf.bundle", "core.memory_shelf.codes", "core.memory_shelf.render",
                                                             "core.memory_shelf.sessions", "core.memory_shelf.shelf", "core.memory_shelf.ulid"),
                     "core/mc_learning/statements.py": ("core.memory_shelf.render",),
                     # FF-19 (#537): the Mac push of its health report uses the Vault Dest; the import runs only on the Mac,
                     # from its runtime pin, never in a release image or on EC2/Dev (they push with the instance role).
                     "core/jobs/health.py": ("core.memory_backup.backup",),
                     # The weekly canary emit (28 Nov 2026): runs on the Mac from its runtime pin, never in an image.
                     "scripts/jobs/canary_emit.py": ("core.memory_shelf.canary", "core.memory_shelf.codes",
                                                     "core.memory_shelf.inbox", "core.memory_shelf.config",
                                                     "core.memory_shelf.shelf")}
    report_dependencies = {
        "core/memory_ask/regression.py": ("core.memory_ask.runner",),
        "core/memory_ask/runner.py": ("core.memory_ask.consumer", "core.memory_ask.context", "core.memory_ask.citation"),
        "core/memory_ask/assessment.py": ("core.memory_ask.citation", "core.memory_ask.regression", "core.memory_ask.runner"),
    }
    assert set(report_dependencies) == set(REGRESSION_REPORT_FILES)
    found = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if SKIPPED_DIRS.intersection(rel.split("/")) or rel.startswith(("tests/", "scripts/memory/", "scripts/vault/", "prototype-lab/", "planning-studio/")):
            continue
        if rel in VAULT_LOCAL_FILES or rel in LOCAL_TOOL_FILES or rel.startswith(VAULT_LOCAL_PREFIXES):
            continue
        try:
            names = _imported_names(path.read_text(errors="ignore"))
        except SyntaxError:
            continue
        # from package import module reports both names; check the specific module
        # when available, but a bare package dependency is conservatively rejected.
        used = {name for name in names if any(name == module or name.startswith(module + ".") for module in packages)}
        used = {name for name in used if not any(other.startswith(name + ".") for other in used)}
        allowed = (tuple("core.memory_ask." + Path(file).stem for file in VAULT_COS_FILES) if rel in VAULT_COS_FILES
                   else report_dependencies.get(rel, expected_host.get(rel, ())))
        if any(not any(name == module or name.startswith(module + ".") for module in allowed) for name in used):
            found.append(rel)
    return found


def test_vault_runtime_has_no_unclassified_production_consumer():
    assert _vault_runtime_importers(Path(__file__).resolve().parent.parent) == []


def test_vault_guard_rejects_production_laptop_retrieval_and_scrub_dependency_expansion(tmp_path):
    paths = {"domains/cos/vault_context.py": "from core.memory_ask.consumer import retrieve",
             "core/memory_ask/context.py": "from core.memory_ask import citation"}
    for rel, source in paths.items():
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source)
    assert _vault_runtime_importers(tmp_path) == []
    for rel in ("domains/cos/vault_context.py", "core/memory_ask/context.py", "minimoi_portal/new_reader.py", "domains/german/new_reader.py"):
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        original = target.read_text() if target.exists() else ""
        target.write_text(original + "\nfrom core.memory_ask import querylog\n")
        assert _vault_runtime_importers(tmp_path) == [rel]
        target.write_text(original)


def test_laptop_workshop_export_seam_cannot_silently_become_a_portal_consumer(tmp_path):
    target = tmp_path / "minimoi_portal" / "exporter.py"
    target.parent.mkdir(parents=True)
    target.write_text("from core.workshop_journal import vault_export\n")
    assert _vault_runtime_importers(tmp_path) == ["minimoi_portal/exporter.py"]


def test_only_reviewed_laptop_entrypoints_are_release_only():
    from scripts.ci.classify_release import LOCAL_TOOL_FILES
    assert LOCAL_TOOL_FILES == {"scripts/mc/morning.py", "scripts/mc/regression.py", "scripts/rooms/archive.py",
                                "scripts/agents/waiting.py"}
    for path in LOCAL_TOOL_FILES:
        assert classify([path]) == ("documents", ())
        assert classify([path.removesuffix(".py") + "_extra.py"]) == ("full", ALL_SERVICES)
    for path in ("core/memory_ask/assessment.py", "core/memory_ask/regression.py", "core/memory_ask/runner.py"):
        assert classify([path]) == ("domain", ("portal",))
        assert classify([path.removesuffix(".py") + "_extra.py"])[1] == ALL_SERVICES[:7]


def test_exact_laptop_files_cannot_become_production_dependencies(tmp_path):
    for module in ("core.memory_ask.assessment", "core.memory_ask.regression", "core.memory_ask.runner",
                   "scripts.mc.morning", "scripts.mc.regression", "scripts.rooms.archive", "scripts.agents.waiting"):
        target = tmp_path / "domains/cos/new_consumer.py"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("import " + module + "\n")
        assert _vault_runtime_importers(tmp_path) == ["domains/cos/new_consumer.py"]
        target.unlink()


def test_precise_laptop_backend_imports_refuse_new_dependencies(tmp_path):
    sources = {
        "core/memory_backup/backup.py": "from core.jobs import batch_window\nfrom core.vault_t1 import portable\nfrom core.vault_t1.reader import Vault\n",
        "core/memory_index/embedder.py": "from core.jobs import batch_window\n",
        "core/memory_shelf/approvals.py": "from core.vault_t1 import reader\n",
        "scripts/mc/morning.py": "from core.jobs import registry, schedule, status\n",
        "scripts/rooms/archive.py": "from core.jobs import registry, schedule, status\n",
    }
    for rel, source in sources.items():
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source)
    assert _backend_importers(tmp_path) == []
    for rel, source in sources.items():
        target = tmp_path / rel
        target.write_text(source + "from core.jobs import unrelated_new_module\n")
        assert _backend_importers(tmp_path) == [rel]
        target.write_text(source)
    nested = tmp_path / "scripts/mc/nested/morning.py"
    nested.parent.mkdir(parents=True)
    nested.write_text(sources["scripts/mc/morning.py"])
    assert _backend_importers(tmp_path) == ["scripts/mc/nested/morning.py"]


def test_exact_regression_report_family_and_host_imports_keep_local_ask_denied(tmp_path):
    from scripts.ci.classify_release import REGRESSION_REPORT_FILES, VAULT_LOCAL_FILES
    assert REGRESSION_REPORT_FILES == {"core/memory_ask/regression.py", "core/memory_ask/runner.py", "core/memory_ask/assessment.py"}
    assert not(REGRESSION_REPORT_FILES & VAULT_LOCAL_FILES)
    for rel in REGRESSION_REPORT_FILES:
        assert classify([rel]) == ("domain", ("portal",))
        assert classify([rel.removesuffix(".py")+"_extra.py"])[1] == ALL_SERVICES[:7]
    host=tmp_path/"minimoi_portal/guild_ui/mc_regression.py"
    host.parent.mkdir(parents=True)
    original="from core.memory_ask import regression, runner\n"
    host.write_text(original)
    assert _vault_runtime_importers(tmp_path) == []
    for module in ("service", "querylog"):
        host.write_text(original+"from core.memory_ask import "+module+"\n")
        assert _vault_runtime_importers(tmp_path) == ["minimoi_portal/guild_ui/mc_regression.py"]
    host.write_text(original+"from core.memory_index import search\n")
    assert _vault_runtime_importers(tmp_path) == ["minimoi_portal/guild_ui/mc_regression.py"]
    host.write_text(original)
    sibling=host.with_name("other_report.py");sibling.write_text(original)
    assert _vault_runtime_importers(tmp_path) == ["minimoi_portal/guild_ui/other_report.py"]


def test_report_reader_dependencies_are_exact_without_ask_querylog_or_index(tmp_path):
    sources={
        "core/memory_ask/regression.py":"from core.memory_ask import runner\n",
        "core/memory_ask/runner.py":"from core.memory_ask import consumer, context, citation\n",
        "core/memory_ask/assessment.py":"from core.memory_ask import citation, regression, runner\n",
    }
    for rel,source in sources.items():
        target=tmp_path/rel;target.parent.mkdir(parents=True,exist_ok=True);target.write_text(source)
    assert _vault_runtime_importers(tmp_path) == []
    for rel,source in sources.items():
        target=tmp_path/rel
        for forbidden in ("from core.memory_ask import service\n", "from core.memory_ask import querylog\n", "from core.memory_index import search\n"):
            target.write_text(source+forbidden)
            assert _vault_runtime_importers(tmp_path) == [rel]
            target.write_text(source)


def test_the_vault_sync_rebuilds_the_portal_image_its_index_step_runs_in():
    from scripts.ci.classify_release import classify
    for path in ("core/memory_sync/apply.py", "core/memory_sync/versions.py", "scripts/vault/vault_apply.py"):
        assert classify([path])[1] == ("portal",), path
    assert classify(["scripts/vault/vault_sync.py"])[1] == ()                    # the Mac job: no service image


def test_the_mc_exporter_rebuilds_the_portal_image_vault_mc_export_runs_it_in():
    from scripts.ci.classify_release import classify
    assert classify(["scripts/vault/export_mc_conversations.py"]) == ("domain", ("portal",))   # docker exec minimoi-portal ... --stdout-tar
    assert classify(["scripts/vault/vault_mc_export.py"])[1] == ()               # the EC2 host job, from the tools bundle: no image
    for path in ("core/memory_sync/mc_batch.py", "core/memory_sync/mc_export.py"):
        assert classify([path])[1] == ("portal",), path


# --- production Compose: only the services whose own block changed (26 Oct 2026) ----------------------------------------
from scripts.ci.classify_release import COMPOSE_SERVICE_OWNERS, compose_changed_services, git_compose_diff

COMPOSE = """\
x-hardening: &hardening
  security_opt: [no-new-privileges:true]
services:
  postgres:
    image: postgres:latest
  model-gateway:
    image: gateway:${MINIMOI_IMAGE_TAG:-latest}
    healthcheck: {start_period: 20s}
  portal:
    <<: *hardening
    image: portal:${MINIMOI_IMAGE_TAG:-latest}
    environment: [A=1]
  vault-ask:
    profiles: [vault]
    image: portal:${MINIMOI_IMAGE_TAG:-latest}
networks:
  default: {}
"""


def test_a_compose_change_restarts_only_the_services_whose_block_changed():
    gateway = COMPOSE.replace("start_period: 20s", "start_period: 120s")
    assert compose_changed_services(COMPOSE, gateway) == ("model-gateway",)
    both = gateway.replace("environment: [A=1]", "environment: [A=1, B=2]")
    assert compose_changed_services(COMPOSE, both) == ("portal", "model-gateway")
    # vault-ask runs the portal image; the scoped deploy recreates it beside the portal.
    assert compose_changed_services(COMPOSE, COMPOSE.replace("profiles: [vault]", "profiles: [vault, x]")) == ("portal",)
    # A shared anchor changes every service that merges it, and only those.
    assert compose_changed_services(COMPOSE, COMPOSE.replace("no-new-privileges:true", "no-new-privileges:false")) == ("portal",)


def test_named_volumes_and_networks_belong_to_the_services_that_use_them():
    """PR #330 added a named volume for the portal: that restarts the portal, not all nine."""
    volume = (COMPOSE.replace("    environment: [A=1]\n", "    environment: [A=1]\n    volumes: [mc-observations:/app/runtime/mc-observations]\n")
              .replace("networks:\n", "volumes:\n  mc-observations:\nnetworks:\n"))
    assert compose_changed_services(COMPOSE, volume) == ("portal",)
    # Bind mounts are not named volumes; an unused top-level definition restarts nothing.
    bind = COMPOSE.replace("    environment: [A=1]\n", "    environment: [A=1]\n    volumes: [/opt/minimoi/data:/app/data:ro]\n")
    assert compose_changed_services(COMPOSE, bind) == ("portal",)
    unused = COMPOSE.replace("networks:\n", "volumes:\n  spare:\nnetworks:\n")
    assert compose_changed_services(COMPOSE, unused) == ()
    # A network only the gateway joins restarts the gateway; changing it touches only its users.
    joined = (COMPOSE.replace("    healthcheck: {start_period: 20s}\n", "    healthcheck: {start_period: 20s}\n    networks: [default, mc]\n")
              .replace("  default: {}\n", "  default: {}\n  mc: {internal: true}\n"))
    assert compose_changed_services(COMPOSE, joined) == ("model-gateway",)
    assert compose_changed_services(joined, joined.replace("mc: {internal: true}", "mc: {internal: false}")) == ("model-gateway",)


def test_comments_and_layout_in_compose_restart_nothing():
    edited = COMPOSE.replace("  portal:\n", "  # the portal\n  portal:\n").replace("environment: [A=1]", "environment:\n      - A=1")
    assert compose_changed_services(COMPOSE, edited) == ()
    assert classify(["docker-compose.prod.yml"], compose_diff=lambda: ()) == ("documents", ())


def test_compose_changes_the_classifier_cannot_own_stay_full():
    cases = {
        "postgres": COMPOSE.replace("postgres:latest", "postgres:17"),                         # the scoped deploy never recreates it
        "new service": COMPOSE.replace("networks:\n", "  mc:\n    image: mc\nnetworks:\n"),
        "removed service": COMPOSE.replace("  vault-ask:\n    profiles: [vault]\n    image: portal:${MINIMOI_IMAGE_TAG:-latest}\n", ""),
        "top-level key": COMPOSE.replace("networks:\n", "name: other\nnetworks:\n"),
        "postgres's network": COMPOSE.replace("default: {}", "default: {driver: bridge}"),       # every service is on default
        "unparseable": "services: [",
        "not a mapping": "- a list\n",
    }
    for name, head in cases.items():
        assert compose_changed_services(COMPOSE, head) is None, name
    assert compose_changed_services(None, COMPOSE) is None
    assert compose_changed_services(COMPOSE, None) is None


def test_classify_uses_the_compose_diff_and_falls_back_to_full_without_one():
    assert classify(["docker-compose.prod.yml"]) == ("full", ALL_SERVICES)
    assert classify(["docker-compose.prod.yml"], compose_diff=lambda: None) == ("full", ALL_SERVICES)
    assert classify(["docker-compose.prod.yml"], compose_diff=lambda: ("model-gateway",)) == ("domain", ("model-gateway",))
    # An unknown path beside it still forces the full release.
    assert classify(["docker-compose.prod.yml", "unexpected/x.py"], compose_diff=lambda: ("portal",)) == ("full", ALL_SERVICES)


def test_pr_385_deploys_the_portal_and_the_gateway_not_all_nine():
    """PR #385: compose (gateway env_file + start_period, portal env), two ops scripts, a runbook, a test, and a lock file."""
    paths = ["docker-compose.prod.yml", "docs/runbooks/mc_container_prod.md", "minimoi_portal/auth/.auth.lock",
             "scripts/credentials/sync_cos_runtime_secrets_from_ssm.sh", "scripts/operations/deploy_mc_container_ec2.sh",
             "tests/test_staging_environment.py"]
    assert classify(paths) == ("full", ALL_SERVICES)                                               # before: no compose diff
    assert classify(paths, compose_diff=lambda: ("portal", "model-gateway")) == ("domain", ("portal", "model-gateway"))


def test_git_compose_diff_reads_both_commits(tmp_path):
    import subprocess
    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)
    git("init", "-q")
    git("config", "user.email", "ci@example.invalid")
    git("config", "user.name", "ci")
    (tmp_path / "docker-compose.prod.yml").write_text(COMPOSE)
    git("add", ".")
    git("commit", "-qm", "base")
    (tmp_path / "docker-compose.prod.yml").write_text(COMPOSE.replace("start_period: 20s", "start_period: 120s"))
    git("commit", "-qam", "head")
    assert git_compose_diff("HEAD^", "HEAD", cwd=tmp_path)() == ("model-gateway",)
    assert git_compose_diff("no-such-commit", "HEAD", cwd=tmp_path)() is None


def test_every_production_compose_service_has_an_owner_except_postgres():
    import yaml
    root = Path(__file__).resolve().parent.parent
    text = (root / "docker-compose.prod.yml").read_text()
    services = set(yaml.safe_load(text)["services"])
    assert services - set(COMPOSE_SERVICE_OWNERS) == {"postgres"}
    assert compose_changed_services(text, text) == ()


# --- operator scripts no service image runs ----------------------------------------------------------------------------
def test_the_outside_watcher_is_release_only():
    for path in ("scripts/watch/watch.py", "scripts/watch/install_mac.py", "config/watch.json", "config/watch_drill.json"):
        assert classify([path]) == ("documents", ()), path
    assert classify(["config/watch_other.json"]) == ("full", ALL_SERVICES)


def test_the_ui_review_kit_is_release_only():
    """A builder's tool: no service reads it, so a merge restarts nothing. A similar folder name stays a full release."""
    assert classify(["tools/ui-review-kit/bin/run.mjs", "tools/ui-review-kit/TEMPLATE/index.html",
                     ".github/workflows/ui-review-kit.yml"]) == ("documents", ())
    assert classify(["tools/ui-review-kit-other/run.mjs"]) == ("full", ALL_SERVICES)
    assert not [path for folder in ("core", "domains", "minimoi_portal", "services", "docker")
                for path in Path(folder).rglob("*")
                if path.is_file() and path.suffix in {".py", ".sh", ".yml", ""} and b"ui-review-kit" in path.read_bytes()]


def test_ops_only_scripts_are_release_only():
    for path in ("scripts/credentials/sync_cos_runtime_secrets_from_ssm.sh", "scripts/credentials/credential_manager.py",
                 "scripts/credentials/ensure_model_gateway_key.py", "scripts/operations/deploy_mc_container_ec2.sh",
                 "scripts/operations/mc_prod_db_migrate.sh", "scripts/operations/mm13_production/setup.py",
                 "scripts/operations/mm13_production/seats.production.json", "scripts/operations/route_default.py"):
        assert classify([path]) == ("documents", ()), path
    # Neighbours keep the full fallback.
    for path in ("scripts/credentialsx/tool.sh", "scripts/operations/deploy_mc_container_ec2_extra.sh",
                 "scripts/operations/other.sh"):
        assert classify([path]) == ("full", ALL_SERVICES), path


def test_the_working_files_workstation_scripts_release_nothing_and_no_service_runs_them():
    """Issue 977: the Mac's publisher, its installer and the consent script. The day a service imports, copies by
    name or starts one, it must be classified as that service."""
    from scripts.ci.classify_release import WORKSTATION_ONLY_FILES
    assert WORKSTATION_ONLY_FILES == {"scripts/operations/working_files_publish.py",
                                      "scripts/operations/working_files_publish_install.sh",
                                      "scripts/dropbox_oauth_authorize.py"}
    for path in sorted(WORKSTATION_ONLY_FILES):
        assert classify([path]) == ("documents", ()), path
    assert classify(sorted(WORKSTATION_ONLY_FILES) + ["specs/working-files-read-977.md",
                                                      "tests/test_working_files_publish_upload.py"]) == ("documents", ())
    # The host's side and neighbours keep the full fallback; core/ still releases its services.
    for path in ("scripts/operations/working_files_worker.sh", "scripts/operations/working_files_consent_put.sh",
                 "scripts/operations/working_files_publish_extra.py", "scripts/dropbox_oauth_authorize_extra.py"):
        assert classify([path]) == ("full", ALL_SERVICES), path
    assert classify(["core/shared_files/dropbox_oauth.py"])[0] != "documents"
    root = Path(__file__).resolve().parent.parent
    markers = ("working_files_publish", "dropbox_oauth_authorize")

    def code(path):
        return "\n".join(line for line in path.read_text(errors="ignore").splitlines() if not line.lstrip().startswith("#"))
    production = [root / "docker-compose.prod.yml", root / "scripts/operations/deploy_scoped_release.sh",
                  root / "scripts/operations/working_files_worker.sh"]
    production.extend(p for p in (root / "docker").rglob("*") if p.is_file())
    production.extend(p for p in (root / ".github/workflows").glob("*.yml"))
    assert [(str(p.relative_to(root)), m) for p in production for m in markers if m in code(p)] == []
    importers = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if SKIPPED_DIRS.intersection(rel.split("/")) or rel.startswith("tests/") or rel in WORKSTATION_ONLY_FILES:
            continue
        try:
            names = _imported_names(path.read_text(errors="ignore"))
        except SyntaxError:
            continue
        if any(name.endswith(markers) for name in names):
            importers.append(rel)
    assert importers == []


def test_no_service_image_runs_the_ops_only_scripts():
    """The day a service imports, copies or starts one, it must be classified as that service."""
    root = Path(__file__).resolve().parent.parent
    importers = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if SKIPPED_DIRS.intersection(rel.split("/")) or rel.startswith(("tests/", "scripts/credentials/")):
            continue
        try:
            names = _imported_names(path.read_text(errors="ignore"))
        except SyntaxError:
            continue
        if any(name == "scripts.credentials" or name.startswith("scripts.credentials.") for name in names):
            importers.append(rel)
    assert importers == []
    markers = ("scripts/credentials", "credential_manager", "ensure_model_gateway_key", "ensure_cos_agent_a_token",
               "deploy_mc_container_ec2", "mc_prod_db_migrate", "mm13_production", "route_default")
    def code(path):
        return "\n".join(line for line in path.read_text(errors="ignore").splitlines() if not line.lstrip().startswith("#"))
    production = [root / "docker-compose.prod.yml", root / "scripts/operations/deploy_scoped_release.sh"]
    production.extend(p for p in (root / "docker").rglob("*") if p.is_file() and "mc-agent-container" not in p.parts)
    assert [(str(p.relative_to(root)), m) for p in production for m in markers if m in code(p)] == []
    # MC's host scripts ship only in MC's own image (deploy-mc-agent.yml).
    mc = (root / "docker/mc-agent-container/Dockerfile").read_text()
    assert "scripts/operations/deploy_mc_container_ec2.sh" in mc and "scripts/operations/mc_prod_db_migrate.sh" in mc
    # deploy.yml only pushes the host secret sync, on every deploy, before it runs it.
    workflow = (root / ".github/workflows/deploy.yml").read_text()
    assert [m for m in markers if m in workflow] == ["scripts/credentials"]
    assert workflow.count("scripts/credentials/") == 1 and "scripts/credentials/sync_cos_runtime_secrets_from_ssm.sh" in workflow
    deploy_job = workflow[workflow.index("  deploy:"):workflow.index("  deploy-docs:")]
    assert deploy_job.index("COS_SECRET_SYNC=") < deploy_job.index("/opt/minimoi/scripts/sync_cos_runtime_secrets_from_ssm.sh /opt/minimoi/.env")


def test_the_host_runtime_installer_redeploys_nothing_and_no_service_runs_it():
    """S1-H: the installer and its systemd templates are operator files (MC_HOST_INSTALL_FILES). The day a service
    image copies, imports or starts one, this fails and it must be classified as that service."""
    from scripts.ci.classify_release import MC_HOST_INSTALL_FILES
    for path in sorted(MC_HOST_INSTALL_FILES):
        assert classify([path]) == ("documents", ()), path
    for path in ("scripts/mc_host/agent_worker.py", "scripts/mc_host/other.sh", "scripts/mc_host/runtime_install2.py"):
        assert classify([path]) == ("full", ALL_SERVICES), path               # neighbours keep the full fallback
    root = Path(__file__).resolve().parent.parent
    markers = ("install_delegation_runner", "runtime_install", "minimoi-runtime.service", "minimoi-authority.service",
               "install_builder_tests", "builder_runs_tests_runner", "install_three_builders")
    production = [root / "docker-compose.prod.yml", root / "scripts/operations/deploy_scoped_release.sh"]
    production.extend(p for p in (root / "docker").rglob("*") if p.is_file())
    production.extend((root / ".github" / "workflows").glob("*.yml"))
    assert [(str(p.relative_to(root)), m) for p in production for m in markers
            if m in p.read_text(errors="ignore")] == []
    importers = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if SKIPPED_DIRS.intersection(rel.split("/")) or rel.startswith("tests/"):
            continue
        try:
            names = _imported_names(path.read_text(errors="ignore"))
        except SyntaxError:
            continue
        if any(n == "scripts.mc_host.runtime_install" or n.startswith("scripts.mc_host.runtime_install.") for n in names):
            importers.append(rel)
    assert importers == []


def test_the_test_selector_and_nightly_workflow_redeploy_nothing():
    assert classify(["scripts/ci/select_tests.py", "scripts/ci/nightly_report.py", ".github/workflows/nightly-tests.yml",
                     ".github/workflows/branch-guards.yml"]) == ("documents", ())
    assert classify([".github/workflows/deploy-mc-agent.yml"]) == ("full", ALL_SERVICES)          # other workflows keep the fallback


def test_mc_container_files_redeploy_nothing_and_no_service_reads_them():
    assert classify(["docker/mc-agent-container/openclaw.json", "docker/mc-agent-container/start.sh"]) == ("documents", ())
    root = Path(__file__).resolve().parent.parent
    readers = [str(p.relative_to(root)) for top in ("minimoi_portal", "core", "domains", "services", "utils")
               for p in (root / top).rglob("*") if p.is_file() and p.suffix in (".py", ".sh", ".js", ".mjs", ".json", ".yml", ".yaml")
               and "mc-agent-container" in p.read_text(errors="ignore")]
    assert readers == []


# --- Master Craftsman's persona releases and their tools (Spec 165 §11.7; Gate 2 Q S5) -------------------------------
def test_mc_persona_releases_redeploy_the_portal_only():
    """The portal's voice card loader is their only production image reader; before this rule each path was full."""
    for path in ("services/mc_operations/personas/mc-chat/pin.json",
                 "services/mc_operations/personas/mc-chat/releases/0.1.18/voice.json",
                 "services/mc_operations/personas/mc-chat/releases/0.1.18/manifest.json",
                 "services/mc_operations/personas/mc-chat/releases/0.1.18/AGENTS.md",
                 "services/mc_operations/personas/mc-chat/releases/0.1.18/SOUL.md"):
        assert classify([path]) == ("domain", ("portal",)), path
    # Neighbours keep the full fallback.
    for path in ("services/mc_operations/profile.py", "services/mc_operations/personasx/x.json", "services/mc_operations/relay.py"):
        assert classify([path]) == ("full", ALL_SERVICES), path


def test_mc_persona_tools_redeploy_nothing():
    assert classify(["scripts/mc_persona/make_header_release.py", "scripts/mc_persona/project_agents.py",
                     "scripts/mc_persona/pin_release.py"]) == ("documents", ())
    assert classify(["scripts/mc_personas/x.py"]) == ("full", ALL_SERVICES)
    assert classify(["scripts/mc_persona/project_agents.py", "minimoi_portal/app.py"]) == ("domain", ("portal",))


def test_mc_persona_folder_and_tools_have_no_unclassified_production_reader():
    """The day another production file reads MC's persona folder, or a service runs the persona tools, this fails and that
    change must classify them as that service too."""
    root = Path(__file__).resolve().parent.parent
    readers, tool_users = set(), set()
    for top in ("minimoi_portal", "core", "domains", "services", "utils", "docker"):
        for p in (root / top).rglob("*"):
            rel = p.relative_to(root).as_posix()
            if (not p.is_file() or SKIPPED_DIRS.intersection(rel.split("/")) or rel.startswith("services/mc_operations/personas/")
                    or p.suffix not in (".py", ".sh", ".js", ".mjs", ".json", ".yml", ".yaml", "") ):
                continue
            text = p.read_text(errors="ignore")
            if "mc_operations/personas" in text:
                readers.add(rel)
            if "mc_persona" in text.replace("mc_operations/personas", ""):
                tool_users.add(rel)
    # The portal's card root, the loader's docstring naming it, and MC's own image (tag-only, deploy-mc-agent.yml).
    # core/mc_tools/cards.py (#553): the portal's MC tools service opens a card of the pinned release; persona changes
    # already redeploy the portal.
    assert readers == {"minimoi_portal/guild_ui/mc_voice_direct.py", "core/realtime_voice/voice_card.py",
                       "docker/mc-agent-container/Dockerfile", "core/mc_tools/cards.py"}
    assert tool_users <= {"core/realtime_voice/voice_card.py"}                         # its docstring names the tools
    for path in (root / "docker-compose.prod.yml", root / "scripts/operations/deploy_scoped_release.sh",
                 root / ".github/workflows/deploy.yml"):
        text = path.read_text()
        assert "mc_operations/personas" not in text and "mc_persona" not in text, path.name


def test_the_voice_branch_deploys_seven_services_not_nine():
    """Spec 165 §2.4: with the persona rules the branch's paths are seven services (core/mc_tools adds curator and
    system-bot), not the full nine."""
    paths = ["services/mc_operations/personas/mc-chat/pin.json",
             "services/mc_operations/personas/mc-chat/releases/0.1.18/voice.json",
             "scripts/mc_persona/make_header_release.py", "core/mc_tools/service.py", "core/realtime_voice/direct_host.py",
             "domains/cos/direct_voice.py", "minimoi_portal/guild_ui/mc_voice_direct.py"]
    assert classify(paths) == ("domain", ("portal", "curator", "german", "portuguese", "system-bot", "cos-bot", "cos-scheduler"))



# --- the CoS modules the portal runs too (A4 fix round, review N-8) ------------------------------------------------------

def test_a_cos_module_the_portal_imports_redeploys_the_portal_too():
    from scripts.ci.classify_release import PORTAL_COS_FILES
    for path in sorted(PORTAL_COS_FILES):
        assert classify([path]) == ("domain", ("portal", "cos-bot", "cos-scheduler")), path
    for path in ("domains/cos/chief_of_staff.py", "domains/cos/direct_voice.py", "domains/cos/voice_store.py"):
        assert classify([path]) == ("domain", ("cos-bot", "cos-scheduler")), path


def _portal_cos_closure(root):
    """The domains/cos files the portal image runs: imported by minimoi_portal/ or by core/ (all but core/telegram/, which
    is cos-bot's own), then everything those import inside domains/cos, transitively."""
    readers = [p for p in (root / "minimoi_portal").rglob("*.py")]
    readers += [p for p in (root / "core").rglob("*.py") if "telegram" not in p.relative_to(root / "core").parts]
    pending = {name for p in readers if not (set(p.relative_to(root).parts) & SKIPPED_DIRS)
               for name in _imported_names(p.read_text(encoding="utf-8")) if name.startswith("domains.cos.")}
    found = set()
    while pending:
        name = pending.pop()
        for rel in ("/".join(name.split(".")) + ".py", "/".join(name.split(".")[:-1]) + ".py"):
            path = root / rel
            if rel.startswith("domains/cos/") and path.is_file() and rel not in found:
                found.add(rel)
                pending.update(n for n in _imported_names(path.read_text(encoding="utf-8")) if n.startswith("domains.cos."))
    return found


def test_portal_cos_files_are_exactly_the_cos_modules_the_portal_imports():
    from scripts.ci.classify_release import PORTAL_COS_FILES
    assert _portal_cos_closure(Path(__file__).resolve().parents[1]) == set(PORTAL_COS_FILES)


def test_the_build_supervisor_redeploys_only_the_portal_image_it_runs():
    """services/supervisor/ runs from the portal image, recreated with each portal release (deploy_scoped_release.sh);
    a change to it is the portal's, as its Compose block already is (COMPOSE_SERVICE_OWNERS)."""
    assert classify(["services/supervisor/main.py"]) == ("domain", ("portal",))
    assert classify(["services/supervisor/main.py", "core/supervision/watch.py"])[0] == "domain"
    deploy = (Path(__file__).resolve().parent.parent / "scripts/operations/deploy_scoped_release.sh").read_text()
    assert "--profile supervisor up -d --no-deps supervisor" in deploy


# --- host runtime P1-a ---------------------------------------------------------------------------------------------------
def test_p1a_files_classify_by_the_image_that_runs_them():
    assert classify(["core/mc_delegation_runner/witness.py"]) == ("domain", ("portal",))   # the EC2 witness's image
    assert classify(["scripts/mc_host/host.mac-prod-1.json"]) == ("documents", ())         # the installer's template
    assert classify(["tests/harness_acceptance/p1a.py", "tests/harness_acceptance/p1a_mac.py"]) == ("documents", ())
    assert classify(["scripts/operations/mc_prod_db_migrate.sh"]) == ("documents", ())     # operations-only, as before
    # The deploy scripts layer the runtime file when present: they keep their own full-release fallback.
    assert classify(["scripts/operations/deploy_scoped_release.sh"]) == ("full", ALL_SERVICES)
    # New modules in the dispatcher and supervision packages keep the conservative core fallback (seven services).
    assert classify(["core/mc_delegation_dispatcher/production.py"])[1] == ALL_SERVICES[:7]
    assert classify(["core/supervision/switch_on.py"])[1] == ALL_SERVICES[:7]


def test_p1as_production_compose_layer_is_an_operator_file_and_production_compose_is_untouched():
    """P1-a's Compose changes live in docker-compose.runtime.prod.yml, which no workflow ships (the operator copies it
    at switch-on); production's own compose file is the base's, so P1-a restarts nothing through it."""
    root = Path(__file__).resolve().parent.parent
    assert classify(["docker-compose.runtime.prod.yml"]) == ("documents", ())
    workflows = [p for p in (root / ".github" / "workflows").glob("*.yml")]
    assert [p.name for p in workflows if "docker-compose.runtime.prod.yml" in p.read_text()] == []
    # Production's own compose holds today's values, read from the committed golden (no git: CI checks out one
    # commit), never skipped; tests/test_p1a_compose.py holds the same guard and how to regenerate the golden.
    import json
    import yaml
    golden = json.loads((root / "tests" / "p1a_prod_compose_golden.json").read_text())["services"]
    rendered = json.loads(json.dumps(yaml.safe_load((root / "docker-compose.prod.yml").read_text())["services"],
                                     sort_keys=True, default=str))
    assert rendered == golden


def test_canonical_records_changes_keep_conservative_full_release():
    for path in ("domains/records/app.py", "domains/records/store.py",
                 "domains/records/static/style.css"):
        assert classify([path]) == ("full", ALL_SERVICES)


def test_the_upload_reader_the_scheduler_image_copies_rebuilds_it_too():
    """cos-scheduler copies the portal's upload reader and loads it by path (domains/cos/files.py): a change to it
    rebuilds both images (#542 found the gap)."""
    dockerfile = (Path(__file__).resolve().parent.parent / "docker" / "Dockerfile.cos-scheduler").read_text()
    path = "minimoi_portal/guild_ui/doc_reader.py"
    assert f"COPY {path} {path}" in dockerfile
    assert classify([path]) == ("domain", ("portal", "cos-scheduler"))
    assert classify(["minimoi_portal/guild_ui/release_context.py"]) == ("domain", ("portal",))


def test_a_workshop_journal_change_also_rebuilds_the_scheduler_image_that_runs_the_task_service():
    assert set(classify(["core/workshop_journal/artifacts.py"])[1]) == {"portal", "cos-scheduler"}
    assert set(classify(["core/jobs/judge.py"])[1]) == {"portal", "cos-scheduler"}     # FF-19: the helpers read core.jobs.health
    assert "portal" in classify(["domains/cos/history.py"])[1]


# ---- the Guildhall stack and MC's own image (#550) ----------------------------------------------------------------------
from scripts.ci.classify_release import mc_agent_changes, mc_image_sources, release_class_with_stacks


def test_guildhall_is_named_whenever_the_portal_image_moves():
    services = classify(["minimoi_portal/app.py"])[1]
    assert services == ("portal",)
    assert guildhall(["minimoi_portal/app.py"], services) == {
        "guildhall": True, "rooms_worker_image": False, "reasons": ["new portal image (Records runs it)"]}
    # A release without the portal leaves Records where it is.
    assert guildhall(["domains/german/app.py"], classify(["domains/german/app.py"])[1])["guildhall"] is False


def test_records_code_names_guildhall_and_still_releases_the_portal_it_runs_in():
    for path in ("domains/records/store.py", "services/records_runtime.py", "services/records_prepare.py"):
        release_class, services = classify([path])
        assert "portal" in services
        stacks = guildhall([path], services)
        assert stacks["guildhall"] and "Records code changed" in stacks["reasons"] and not stacks["rooms_worker_image"]


def test_worker_files_build_the_worker_image_and_restart_no_main_service():
    for path in ("services/rooms_worker/cos.py", "services/records_door/door.py", "docker/Dockerfile.rooms-worker",
                 "docker/requirements.rooms-worker.txt", ".github/workflows/rooms-worker-image.yml"):
        release_class, services = classify([path])
        assert (release_class, services) == ("documents", ()), path
        stacks = guildhall([path], services)
        assert stacks["guildhall"] and stacks["rooms_worker_image"], path
        assert release_class_with_stacks(release_class, stacks) == "guildhall"
    # What the worker image copies is exactly what names it.
    dockerfile = (Path(__file__).resolve().parent.parent / "docker/Dockerfile.rooms-worker").read_text()
    copied = {line.split()[1] for line in dockerfile.splitlines() if line.startswith("COPY ") and not line.split()[1].startswith("docker/")}
    assert copied == {"services/__init__.py", "services/rooms_worker/", "services/records_door/"}


def test_guildhall_deployment_files_refresh_guildhall_alone():
    for path in ("scripts/operations/guildhall_prod.sh", "docker-compose.guildhall-production.yml",
                 "docker-compose.records-production.yml"):
        release_class, services = classify([path])
        assert services == (), path
        stacks = guildhall([path], services)
        assert stacks == {"guildhall": True, "rooms_worker_image": False, "reasons": ["Guildhall deployment files changed"]}
        assert release_class_with_stacks(release_class, stacks) == "guildhall"
    # The main project's own Records and Guildhall layers still release the main services.
    assert classify(["docker-compose.records-production-portal.yml"]) == ("full", ALL_SERVICES)
    assert classify(["docker-compose.guildhall-production-main.yml"]) == ("full", ALL_SERVICES)


def test_documents_alone_name_no_stack():
    stacks = guildhall(["docs/x.md"], ())
    assert stacks["guildhall"] is False and release_class_with_stacks("documents", stacks) == "documents"
    assert release_class_with_stacks("domain", guildhall(["minimoi_portal/x.py"], ("portal",))) == "domain"


def test_the_cli_writes_the_stack_outputs_the_workflow_reads(tmp_path):
    import json, subprocess, sys
    root = Path(__file__).resolve().parent.parent
    output = tmp_path / "out"
    result = subprocess.run([sys.executable, str(root / "scripts/ci/classify_release.py"), "--github-output", str(output)],
                            input="services/rooms_worker/cos.py\nminimoi_portal/app.py\n", capture_output=True, text=True, cwd=root)
    values = dict(line.split("=", 1) for line in output.read_text().splitlines())
    assert values["stacks"] == "main guildhall" and values["guildhall"] == "true" and values["rooms_worker_image"] == "true"
    assert values["release_class"] == "domain" and values["services"] == "portal"
    assert json.loads(result.stdout)["guildhall_reasons"] == "worker image files changed; new portal image (Records runs it)"
    workflow = (root / ".github/workflows/deploy.yml").read_text()
    for key in ("stacks", "guildhall", "guildhall_reasons", "rooms_worker_image"):
        assert f"{key}: ${{{{ steps.changes.outputs.{key} }}}}" in workflow


def test_mc_image_sources_are_what_its_dockerfile_copies():
    sources = mc_image_sources()
    assert "docker/mc-agent-container/Dockerfile" in sources and "services/mc_operations/personas/mc-chat/pin.json" in sources
    assert "docker/mc-agent/relay_v2.mjs" in sources and "services/mc_operations/plugins/minimoi-tools/" in sources
    # The pinned persona release folder, whatever its number is.
    assert any(s.startswith("services/mc_operations/personas/mc-chat/releases/") and s.endswith("/") for s in sources)
    # A continuation line's sources count too.
    assert "scripts/operations/mc_prod_db_migrate.sh" in sources


def test_mc_agent_changes_match_files_and_folders_only():
    sources = ("docker/mc-agent/relay_v2.mjs", "services/mc_operations/plugins/minimoi-tools/")
    paths = ["docker/mc-agent/relay_v2.mjs", "services/mc_operations/plugins/minimoi-tools/index.js",
             "docker/mc-agent/relay_v2.mjs.bak", "services/mc_operations/plugins/minimoi-toolsX/a", "minimoi_portal/app.py"]
    assert mc_agent_changes(paths, sources) == ["docker/mc-agent/relay_v2.mjs", "services/mc_operations/plugins/minimoi-tools/index.js"]


def test_mc_agent_cli_mode(tmp_path):
    import json, subprocess, sys
    root = Path(__file__).resolve().parent.parent
    result = subprocess.run([sys.executable, str(root / "scripts/ci/classify_release.py"), "--mc-agent"],
                            input="services/mc_operations/personas/mc-chat/pin.json\ndocs/a.md\n", capture_output=True, text=True, cwd=root)
    assert json.loads(result.stdout) == {"mc_agent_changes": ["services/mc_operations/personas/mc-chat/pin.json"], "count": 1}


def test_production_connector_is_a_workstation_operator_not_a_service():
    assert classify(["scripts/rooms/production_connector.py"]) == ("documents", ())
    assert classify(["scripts/rooms/fresh_seats.py"]) == ("documents", ())

def test_area_spec_layout_does_not_trigger_service_or_host_deploys():
    paths = [
        "specs/README.md", "specs/release-path.md", "decisions/0001-example.md",
        "core/mc_tools/SPEC.md", "domains/records/SPEC.md", "core/jobs/INTENT.md",
    ]
    kind, services = classify(paths)
    stacks = guildhall(paths, services)
    assert services == ()
    assert release_class_with_stacks(kind, stacks, paths, shipped=frozenset()) == "documents"
    assert mc_agent_changes(paths, ("core/mc_tools/",)) == []


def test_area_docs_preserve_real_code_and_explicit_host_shipments():
    for changed in ("domains/records/api.py", "core/jobs/task.py", "specs/runner.py"):
        paths = [changed, "domains/records/SPEC.md"]
        assert classify(paths) == classify([changed])
        assert guildhall(paths, classify(paths)[1]) == guildhall([changed], classify([changed])[1])
    kind, services = classify(["core/jobs/SPEC.md"])
    assert release_class_with_stacks(
        kind, guildhall([], services), ["core/jobs/SPEC.md"], shipped={"core/jobs/SPEC.md"},
    ) == "host"


# --- F1 · coordination package (Package 43) ------------------------------------------------------------------

def test_coordination_source_rebuilds_portal_only():
    """The portal is the only production consumer (minimoi_portal/native_review.py)."""
    release_class, services = classify(["coordination/src/native_coordination/__init__.py"])
    assert release_class == "domain"
    assert services == ("portal",)


def test_coordination_schema_rebuilds_portal_only():
    release_class, services = classify(["coordination/src/native_coordination/schema.sql"])
    assert release_class == "domain"
    assert services == ("portal",)


def test_coordination_tests_and_docs_deploy_nothing():
    """Package tests, integration tooling, docs and the demo are not in any service image."""
    for path in (
        "coordination/tests/run.sh",
        "coordination/tests/exercise.py",
        "coordination/integration/staging/service.py",
        "coordination/integration/skills/SPEC.md",
        "coordination/demo/local.py",
        "coordination/adapters/minimoi.py",
        "coordination/OPERATING_GUIDE.md",
        "coordination/TEST_RESULTS.txt",
        "coordination/pyproject.toml",
    ):
        release_class, services = classify([path])
        assert services == (), f"{path} should deploy nothing but got {services}"
        assert release_class == "documents", f"{path} should be documents but got {release_class}"


def test_coordination_mixed_with_service_change():
    """A coordination source change alongside a CoS change selects both consumers."""
    release_class, services = classify([
        "coordination/src/native_coordination/__init__.py",
        "domains/cos/chief_of_staff.py",
    ])
    assert release_class == "domain"
    assert "portal" in services
    assert "cos-bot" in services
    assert "cos-scheduler" in services


def test_coordination_does_not_trigger_full_release():
    """The coordination prefix is known, so it must not hit the unknown-path fallback."""
    release_class, services = classify([
        "coordination/src/native_coordination/schema.sql",
    ])
    assert release_class != "full"


def test_unknown_path_still_falls_back_to_full():
    """Genuinely unknown paths must still trigger the full-deploy fallback."""
    release_class, services = classify(["unexpected/runtime_file.py"])
    assert release_class == "full"
    assert services == ALL_SERVICES
