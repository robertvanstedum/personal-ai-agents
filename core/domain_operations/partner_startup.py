"""Switch on a partner's tutor access in its own process. Off unless its private folders are named.

Serves DESIGN_CLAUDE_CHAT_PARTNER_PERMISSION v0.2 section 6, step 8, and the
contract's section 5. ``partner.json`` in the settings folder says where the
tutors are and who the owner is. Any fault leaves the partner itself running and
its tutor tool unavailable. The log names the setting at fault, never its value.
"""
from dataclasses import dataclass
import logging
import os
from pathlib import Path
import stat

from core import names
from core.domain_api.contract import SIGNED_REQUEST_ENVIRONMENTS, decode
from core.domain_api.provision import load_caller_profile, load_source_host_keys, require_key_root
from .owner_choice import OwnerChoices
from .partner_access import PartnerAccess
from .source_answer import source_blueprint
from .stop_sender import StopSender
from .tutor_sources import TutorSource

# The first holds this partner's keys and partner.json. The second keeps its journal, choices and identity map.
KEYS, STATE = "MINIMOI_PARTNER_TUTOR_DIR", "MINIMOI_PARTNER_TUTOR_STATE_DIR"
FILE = "partner.json"
LANGUAGES = ("german", "portuguese")
_FIELDS = ("seat", "installation", "environment", "owner_id", "tutors", "other_partner_may_read")
_log = logging.getLogger("tutor_access")


class SettingRefused(ValueError):
    """``args[0]`` names the setting that is missing or wrong."""


@dataclass(frozen=True)
class Connected:
    """What a host hands on: the tool for its listener, and the sender for the place where it records a Stop."""
    access: PartnerAccess
    stops: StopSender


def _need(ok, setting):
    if not ok:
        raise SettingRefused(setting)


def _private_folder(value, setting):
    """An existing folder only this process's user can open, with no link on the way and outside data/."""
    try:
        path = Path(value)
        _need(value and path.is_absolute() and path == require_key_root(path), setting)
        info = path.stat()
    except (OSError, ValueError):
        raise SettingRefused(setting) from None
    _need(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o077, setting)
    return path


def _file(folder):
    try:
        fd = os.open(folder / FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            _need(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o077, FILE)
            settings = decode(stream.read(4097), maximum=4096)
    except (OSError, ValueError):
        raise SettingRefused(FILE) from None
    for field in _FIELDS:
        _need(field in settings, field)
    _need(set(settings) == set(_FIELDS), FILE)
    return settings


def _settings(environ, seat, environment):
    keys, state = (environ.get(name, "").strip() for name in (KEYS, STATE))
    _need(keys, KEYS)
    _need(state, STATE)
    keys, state = _private_folder(keys, KEYS), _private_folder(state, STATE)
    # The keys can then be mounted read-only, and a copy of the records never carries a key.
    _need(not state.is_relative_to(keys) and not keys.is_relative_to(state), STATE)
    cfg = _file(keys)
    _need(cfg["seat"] == seat, "seat")
    # The host's own environment decides. The file can only agree with it.
    _need(environment in SIGNED_REQUEST_ENVIRONMENTS and cfg["environment"] == environment, "environment")
    try:
        names.require_installation(cfg["installation"])
    except names.UnknownName:
        raise SettingRefused("installation") from None
    _need(environ.get("MINIMOI_INSTALLATION", cfg["installation"]) == cfg["installation"], "installation")
    _need(type(cfg["owner_id"]) is int and cfg["owner_id"] > 0, "owner_id")
    _need(type(cfg["other_partner_may_read"]) is bool, "other_partner_may_read")
    tutors = cfg["tutors"]
    _need(type(tutors) is dict and set(tutors) == set(LANGUAGES), "tutors")
    for language, address in tutors.items():
        _need(type(address) is list and len(address) == 2 and address[0] in ("127.0.0.1", "minimoi-" + language)
              and type(address[1]) is int and 0 < address[1] < 65536, "tutors")
    _need(len({address[0] == "127.0.0.1" for address in tutors.values()}) == 1, "tutors")
    return keys, state, cfg


def owner_ids(owner_id):
    """The two forms a host may use for the one owner: the portal's number and the installation's name."""
    return {str(owner_id), names.principal()}


def start_partner(seat, app, environ, *, environment, reader, recent, turn):
    """Build this partner's tutor access and serve the source question on ``app``. Returns ``Connected`` or None.

    With neither folder named it does nothing. It never raises. ``turn`` is
    called with the owner's ids and returns the check for one live binding.
    ``other_partner_may_read`` is the owner's own setting: without it a tutor
    shows this partner's saves to this partner only.
    """
    if not environ.get(KEYS) and not environ.get(STATE):
        return None
    step = "tutor access"
    try:
        keys, state, cfg = _settings(environ, seat, environment)
        installation, owner = cfg["installation"], cfg["owner_id"]
        scope = dict(installation=installation, environment=environment)
        step = "callers"
        profiles = {language: load_caller_profile(keys, actor=seat, domain=language, environment=environment)
                    for language in LANGUAGES}
        step = "source-hosts"
        tutors = load_source_host_keys(keys, seat=seat, **scope)

        def allowed(actor, conversation):
            return actor == seat or (actor in ("cos", "mc") and cfg["other_partner_may_read"])

        step = "tutors"
        source = TutorSource(state, installation, seat, reader, allowed, environment=environment)
        choices, stops = OwnerChoices(state, installation, source.read, recent), StopSender()
        partner = source.bind(profiles, {language: address[1] for language, address in cfg["tutors"].items()}, owner,
                              choices.lookup, stops=stops,
                              service_network=cfg["tutors"]["german"][0] != "127.0.0.1")
        connected = Connected(PartnerAccess(seat, partner, choices, turn(owner_ids(owner))), stops)
        step = "source route"
        app.register_blueprint(source_blueprint(source, tutors, owner_id=owner))
        _log.info("tutor access for %s is on", seat)
        return connected
    except Exception as error:
        _log.warning("tutor access for %s stays off: %s is missing or wrong", seat,
                     error.args[0] if isinstance(error, SettingRefused) else step)
        return None
