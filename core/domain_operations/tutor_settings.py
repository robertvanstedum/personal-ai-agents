"""INIT-2026-0036. Load the opt-in tutor settings from the private folder in joint contract v0.1 §7."""
import os
from pathlib import Path
import stat

from core import names
from core.domain_api.contract import SIGNED_REQUEST_ENVIRONMENTS, decode, require
from core.domain_api.provision import require_key_root


def _settings(folder, language):
    root = Path(folder)
    require(root.is_absolute() and root == require_key_root(root), "invalid_tutor_folder")
    info = root.stat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
            and not info.st_mode & 0o077, "invalid_tutor_folder")
    fd = os.open(root / "tutor.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.geteuid()
                and not info.st_mode & 0o077, "invalid_tutor_settings")
        cfg = decode(stream.read(4097), maximum=4096)
    require(set(cfg) == {"language", "environment", "installation", "owner_id", "model", "hosts"}
            and cfg["language"] == language and language in ("german", "portuguese")
            and cfg["environment"] in SIGNED_REQUEST_ENVIRONMENTS
            and cfg["environment"] == os.environ.get("MINIMOI_ENV")
            and type(cfg["owner_id"]) is int and cfg["owner_id"] > 0
            and cfg["model"] in ("claude", "openai", "grok"), "invalid_tutor_settings")
    names.check_installation_settings(minimoi_installation=cfg["installation"],
                                      minimoi_installation_id=os.environ.get("MINIMOI_INSTALLATION_ID"),
                                      environment=cfg["environment"])
    require(os.environ.get("MINIMOI_INSTALLATION", cfg["installation"]) == cfg["installation"],
            "invalid_installation")
    hosts = cfg["hosts"]
    require(type(hosts) is dict and set(hosts) == {"cos", "mc"}, "invalid_hosts")
    for seat, service in (("cos", "cos-scheduler"), ("mc", "portal")):
        address = hosts[seat]
        require(type(address) is list and len(address) == 2
                and address[0] in ("127.0.0.1", service, "minimoi-" + service)
                and type(address[1]) is int and 1 <= address[1] <= 65535, "invalid_host")
    return root, cfg


def load_trial(language, folder):
    """Build settings only for this tutor. Callers leave pages running on any setup failure.

    The verified v2 request binds the asking turn. StopNotes and the rights
    store remain authoritative. No restart confirmation is inferred here.
    """
    from core.domain_api.source_client import ask_sources_for

    root, cfg = _settings(folder, language)
    owner = cfg["owner_id"]
    env = cfg["environment"]
    installation = cfg["installation"]
    sources = ask_sources_for(root, domain=language, installation=installation,
                              environment=env, endpoints=cfg["hosts"])
    require(set(sources) == {"cos", "mc"}, "missing_source")
    for ask in sources.values():
        profile = ask.client.profile
        require(profile.enabled and profile.principal == names.principal()
                and profile.numeric_user_id == owner, "wrong_source_owner")

    def current(ctx):
        p = ctx.profile
        return (ctx.version == "2" and p.actor in ("cos", "mc") and p.domain == language
                and p.numeric_user_id == owner and p.principal == names.principal()
                and (p.installation, p.environment) == (installation, env)
                and ctx.origin is not None and ctx.origin.installation == installation
                and bool(ctx.origin.conversation_id and ctx.origin.turn_id))

    def same_scope(item):
        origin = item.origin
        return (item.language == language and origin.principal == names.principal()
                and origin.partner in ("cos", "mc") and origin.installation == installation
                and origin.environment == env)

    def selected(ctx, item):
        return (current(ctx) and same_scope(item) and item.origin.partner == ctx.profile.actor
                and item.operation_id == ctx.operation_id
                and item.origin.conversation_id == ctx.origin.conversation_id
                and item.requesting_turn == ctx.origin.turn_id
                and item.work_id == ctx.origin.work_thread_id
                and tuple(t.turn_id for t in item.turns) == ctx.origin.selected_message_ids)

    def review(*args, **kwargs):
        # Only an explicitly selected correction reaches the existing provider.
        if language == "german":
            from domains.german.providers.review_router import run_review
        else:
            from domains.portuguese.review_router import run_review
        return run_review(*args, partner_review=True, **kwargs)

    return dict(enabled=True, environment=env, installation=installation, owner_id=owner,
                key_root=root, model=cfg["model"], router=review, ask_sources=sources,
                live_turn=current, request_ok=current, selection_ok=selected,
                word_ok=lambda ctx, word: current(ctx) and isinstance(word, str) and bool(word),
                record_ok=lambda ctx, item: current(ctx) and same_scope(item.request))
