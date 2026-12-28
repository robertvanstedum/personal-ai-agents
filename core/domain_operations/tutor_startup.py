"""INIT-2026-0036. Attach the signed tutor routes only to an app whose host names them in private settings."""
from pathlib import Path

from core import names
from core.domain_api.admission import Admission, RightsStore
from core.domain_api.contract import SIGNED_REQUEST_ENVIRONMENTS, require
from core.domain_api.provision import load_receiver_profiles, require_key_root, rights_path
from core.domain_api.receiver import SignedReceiver
from .tutor_api import tutor_blueprint
from .tutor_sessions import TutorSessions


def install_tutor(app, *, language, root, read_word, settings, vocabulary_rows=None, word_list=None):
    """No fallback to page login, global data, another environment or an external review provider."""
    if not settings or "partner_tutor" in app.extensions:
        return False
    receiver = None
    try:
        env = settings["environment"]
        require(env in SIGNED_REQUEST_ENVIRONMENTS and settings["enabled"] is True, "not_enabled")
        installation = names.require_installation(settings["installation"])
        owner = settings["owner_id"]
        require(type(owner) is int and owner > 0, "invalid_owner")
        root = Path(root)
        require(root.is_absolute() and root.is_dir(), "invalid_root")
        keys = Path(settings["key_root"])
        require(keys.is_absolute(), "invalid_key_root")
        keys = require_key_root(keys)
        require(not keys.is_relative_to(root.resolve()), "invalid_key_root")
        sources = settings["ask_sources"]
        seats = {"cos", "mc"}
        require(set(sources) == seats and all(callable(f) for f in sources.values()), "missing_sources")
        callbacks = {key: settings[key] for key in ("router", "live_turn", "request_ok", "selection_ok",
                                                   "word_ok", "record_ok")}
        require(all(callable(f) for f in callbacks.values()), "missing_guards")
        scope = dict(domain=language, installation=installation, environment=env)
        directory = rights_path(keys, **scope)
        rights = RightsStore(directory)
        registry = load_receiver_profiles(keys, allowed_actors=seats, **scope)
        for seat in seats:
            key = f"{seat}-{language}-{env}"
            profile = registry.lookup(key)
            grant = rights.load(key)
            require(profile and profile.enabled and profile.numeric_user_id == owner
                    and profile.principal == names.principal() and grant.seat == seat
                    and grant.principal == profile.principal and grant.numeric_user_id == owner
                    and (grant.domain, grant.installation, grant.environment) == (language, installation, env),
                    "wrong_identity")
        receiver = SignedReceiver.open(folder=directory, lookup=registry.lookup, allowed_actors=seats, **scope)
        # Do not expose saves with a version of the shared door that cannot accept Stop.
        receiver.auth.routes.rule(f"/internal/domain-api/v1/{language}/tutor/stops")
        from .tutor_receipts import owner_receipts
        withdrawn = set()
        routes = tutor_blueprint(language=language, root=root, owner_id=owner, read_word=read_word,
                                 vocabulary_rows=vocabulary_rows, word_list=word_list,
                                 registry=registry, admission=Admission(rights), receiver=receiver,
                                 installation=installation, environment=env, model=settings["model"],
                                 withdrawn=withdrawn, ask_sources=dict(sources), same_live_turn=settings.get("same_live_turn"),
                                 confirmed_restart=settings.get("confirmed_restart"), **callbacks)
        # No other worker can be active under this receiver lock.
        store = TutorSessions(root, language, owner, installation, env, names.principal(),
                      lambda *_: False, None, settings["model"], registry.admission, word_list=word_list)
        store.close_interrupted_reviews()
        receipts = owner_receipts(store, withdrawn)
        app.register_blueprint(receipts)
        app.register_blueprint(routes)
        app.extensions["partner_tutor"] = receiver
        return True
    except Exception:
        if receiver is not None:
            receiver.close()
        app.logger.warning("Partner tutor unavailable. Check its settings and receiver ownership.")
        return False
