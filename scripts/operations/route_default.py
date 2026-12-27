#!/usr/bin/env python3
"""Which model route MC's and CoS's tasks read in a host's own route catalogue (specs/mm13-path2.md section 22).

    python3 route_default.py show CATALOGUE
    python3 route_default.py set CATALOGUE --route ROUTE_ID [--role NAME ...] [--voice openai|xai ...] [--dry-run]
    python3 route_default.py restore CATALOGUE BACKUP

The catalogue is host configuration (MINIMOI_MODEL_ROUTES_FILE), read fresh on each turn, so a change needs no restart.
Turns that name no route do not read it: those follow the runtime's default (MINIMOI_MC_PRIMARY_ROUTE,
MINIMOI_COS_PRIMARY_ROUTE).

The owner's own chat turns run on the model of his chosen Voice (core/model_routes/picker.py), not on the conversation role's
route, wherever the catalogue offers that Voice's model. So moving the role alone does not move his chats: --voice also names the
route as that Voice's model, for the conversation roles in the call. Without it, `set` says so.

Every write is checked first, as the services check it, then backed up beside the file and put in place atomically with the
file's owner and mode. A refusal writes nothing. Output is ids, models and billing only. Standard library only.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

AVAILABLE = "available"
VOICES = ("openai", "xai")
REPO = Path(__file__).resolve().parents[2] if len(Path(__file__).resolve().parents) > 2 else None
# The four below repeat core/model_routes, for a host that has this file and not the repository. A test holds them together.
TASK_ROLES = {"mc-conversation": "mc", "mc-private": "mc", "mc-rooms": "mc", "cos-conversation": "cos"}
DEFAULT_VOICE_ROUTES = {"openai": "plan-openai-strong", "xai": "api-xai-strong"}
API_MODEL = re.compile(r"minimoi-(openai|anthropic)-(?:strong|mid|low)")
XAI_MODEL = re.compile(r"minimoi-xai-(?:strong|mid|low)(?:-light)?")


class Refused(Exception):
    """Nothing was written. The message is safe to show."""


def route_of(catalogue, route_id):
    return next((r for r in catalogue["routes"] if r["route_id"] == route_id), None)


def _available(catalogue, route_id, agent):
    route = route_of(catalogue, route_id)
    if route is None or route["offered"].get(agent) != AVAILABLE:
        raise ValueError("route %s is not offered as available to %s" % (route_id, agent))
    return route


def _check_failover(catalogue, route):
    if "failover" not in route:
        return
    target = route_of(catalogue, route["failover"])
    family = API_MODEL.fullmatch(target["model"]) if target else None
    plan = family and route["billing_mode"] == "subscription" and family.group(1) == route["provider"]
    grok = family and route["billing_mode"] == "metered_api" and XAI_MODEL.fullmatch(route["model"]) and family.group(1) == "anthropic"
    if (not (plan or grok) or target["billing_mode"] != "metered_api" or "failover" in target
            or target.get("runtime") != "openclaw" or not target.get("runtime_override", True)):
        raise ValueError("route %s has a failover that is not allowed" % route["route_id"])


def _check_depth(catalogue, name, role):
    policy = role.get("depth_routes")
    if policy is None:
        return
    if (name not in ("mc-conversation", "cos-conversation") or not role.get("selectable") or not isinstance(policy, dict)
            or not {"quick", "deep"} <= set(policy) <= {"quick", "deep", "light", "phrase_only"}
            or not isinstance(policy.get("phrase_only", False), bool)):
        raise ValueError("role %s has invalid depth routes" % name)
    kinds = sorted(set(policy) - {"phrase_only"})
    if not all(isinstance(policy[kind], str) for kind in kinds):
        raise ValueError("role %s has invalid depth routes" % name)
    routes = [_available(catalogue, policy[kind], role["agent"]) for kind in kinds]
    if (any(r.get("runtime") != "openclaw" or not r.get("runtime_override", True) for r in routes)
            or len({(r["provider"], r["model"]) for r in routes}) != len(kinds)):
        raise ValueError("role %s has depth routes the runtime cannot tell apart" % name)
    if role["route"] not in (policy["quick"], policy["deep"]):
        raise ValueError("role %s must read one of its own depth routes" % name)


def builtin_check(catalogue):
    """core.model_routes.load_catalogue's checks, without the repository. A ValueError when the services would refuse it."""
    try:
        ids = [r["route_id"] for r in catalogue["routes"]]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate route_id in the catalogue")
        for name, agent in TASK_ROLES.items():
            if catalogue["roles"].get(name, {}).get("agent") != agent:
                raise ValueError("the catalogue has no role %s for %s" % (name, agent))
        for role in catalogue["roles"].values():
            _available(catalogue, role["route"], role["agent"])
        for route in catalogue["routes"]:
            _check_failover(catalogue, route)
        for name, role in catalogue["roles"].items():
            _check_depth(catalogue, name, role)
        for name, role in catalogue["roles"].items():       # what a turn reads of its route
            route = route_of(catalogue, role["route"])
            for key in ("tier", "provider", "model", "reasoning_effort", "billing_mode", "runtime"):
                route[key]
        catalogue["revision"]
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("the route catalogue has the wrong shape") from exc


def _repository_check(raw):
    """The repository's own loader and one snapshot per role."""
    from core.model_routes import RouteRefused, load_catalogue, snapshot
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "catalogue.json"
        path.write_bytes(raw)
        catalogue = load_catalogue(path)
    try:
        for name in catalogue["roles"]:
            snapshot(catalogue, name)
    except (RouteRefused, KeyError) as exc:
        raise ValueError("a task could not read its route") from exc


def validate(raw):
    """Refused unless the services would accept these bytes. The repository's own check when this file runs inside it."""
    try:
        catalogue = json.loads(raw.decode("utf-8"))
        if REPO is not None and (REPO / "core/model_routes/__init__.py").is_file():
            if str(REPO) not in sys.path:
                sys.path.insert(0, str(REPO))
            _repository_check(raw)
        else:
            builtin_check(catalogue)
    except ValueError as exc:                               # json and unicode errors are ValueErrors too
        raise Refused("not a valid route catalogue: %s. Nothing was written." % exc) from exc
    return catalogue


def _read(path):
    try:
        return Path(path).read_bytes()
    except OSError as exc:
        raise Refused("cannot read %s (%s). Nothing was written." % (path, type(exc).__name__)) from exc


def _backup(path, raw, stat):
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    for attempt in range(100):                              # two writes in one second keep two backups
        backup = "%s.before-%s%s" % (path, stamp, "-%d" % attempt if attempt else "")
        try:
            fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            continue
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        _own(backup, stat)
        return backup
    raise Refused("no free backup name beside %s. Nothing was written." % path)


def _own(path, stat):
    if (stat.st_uid, stat.st_gid) != (os.stat(path).st_uid, os.stat(path).st_gid):
        os.chown(path, stat.st_uid, stat.st_gid)
    os.chmod(path, stat.st_mode & 0o7777)


def write(path, old, new):
    """Put ``new`` in place of ``old``; returns the backup's path. Refuses when the file is no longer ``old``, or its owner
    cannot be kept: a catalogue the services cannot read stops every turn."""
    path = os.path.realpath(path)
    stat = os.stat(path)
    if os.geteuid() not in (0, stat.st_uid):
        raise Refused("cannot keep the file's owner: run as its owner or with sudo. Nothing was written.")
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".catalogue-")
        with os.fdopen(fd, "wb") as handle:
            handle.write(new)
            handle.flush()
            os.fsync(handle.fileno())
        _own(tmp, stat)
        if _read(path) != old:
            raise Refused("%s changed while this ran. Nothing was written." % path)
        backup = _backup(path, old, stat)
        os.replace(tmp, path)
        tmp = None
        return backup
    except OSError as exc:
        raise Refused("could not write beside %s (%s); the catalogue is as it was." % (path, type(exc).__name__)) from exc
    finally:
        if tmp is not None and os.path.exists(tmp):
            os.unlink(tmp)


def voice_lines(catalogue, agent):
    """What the owner's chat turns run on, per Voice."""
    named = (catalogue.get("voice_routes") or {}).get(agent) or {}
    lines = []
    for voice in VOICES:
        route = route_of(catalogue, named.get(voice) or DEFAULT_VOICE_ROUTES[voice])
        shown = ("%s  %s  %s" % (route["route_id"], route["model"], route["billing_mode"])
                 if route is not None and route["offered"].get(agent) == AVAILABLE else "not offered here")
        lines.append("%s chats, Voice %s: %s" % (agent, voice, shown))
    return lines


def show(catalogue):
    lines = []
    for name, role in catalogue["roles"].items():
        route = route_of(catalogue, role["route"])
        lines.append("%s: %s  %s  %s  depth routes: %s" % (name, route["route_id"], route["model"], route["billing_mode"],
                                                          "yes" if role.get("depth_routes") else "no"))
    for agent in sorted({role["agent"] for name, role in catalogue["roles"].items() if role.get("selectable")}):
        lines += voice_lines(catalogue, agent)
    return lines


def change(catalogue, route_id, roles=None, voices=()):
    """(new catalogue, lines that say what changed). Refused unless the route is available to every chosen role's agent."""
    new, lines = copy.deepcopy(catalogue), []
    names = list(dict.fromkeys(roles or new["roles"]))
    for name in names:
        if name not in new["roles"]:
            raise Refused("there is no role %s. Nothing was written." % name)
        try:
            _available(new, route_id, new["roles"][name]["agent"])
        except ValueError as exc:
            raise Refused("%s: %s. Nothing was written." % (name, exc)) from exc
    for name in names:
        role = new["roles"][name]
        if role["route"] != route_id:
            lines.append("%s: %s -> %s" % (name, role["route"], route_id))
            role["route"] = route_id
        pair = role.get("depth_routes")
        if pair is not None and route_id not in (pair.get("quick"), pair.get("deep")):
            del role["depth_routes"]
            lines.append("%s: depth_routes removed, the new route is not one of its quick and deep routes" % name)
    agents = [new["roles"][n]["agent"] for n in names if n == new["roles"][n]["agent"] + "-conversation"]
    if voices and not agents:
        raise Refused("--voice needs a conversation role. Nothing was written.")
    for agent in agents:
        for voice in dict.fromkeys(voices):
            before = ((new.get("voice_routes") or {}).get(agent) or {}).get(voice) or DEFAULT_VOICE_ROUTES[voice]
            if before != route_id:
                new.setdefault("voice_routes", {}).setdefault(agent, {})[voice] = route_id
                lines.append("%s chats, Voice %s: %s -> %s" % (agent, voice, before, route_id))
    return new, lines


def main(argv=None):
    parser = argparse.ArgumentParser(description="Show or change which route each task reads in a host's route catalogue.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("show", help="each role's route, and each Voice's model").add_argument("catalogue")
    setter = sub.add_parser("set", help="move roles to one route")
    setter.add_argument("catalogue")
    setter.add_argument("--route", required=True)
    setter.add_argument("--role", nargs="+", action="extend", help="default: every role in the file")
    setter.add_argument("--voice", nargs="+", action="extend", choices=VOICES, default=[],
                        help="also make the route this Voice's model, which is what the owner's chats run on")
    setter.add_argument("--dry-run", action="store_true", help="check and print; write nothing")
    back = sub.add_parser("restore", help="put a backup back")
    back.add_argument("catalogue")
    back.add_argument("backup")
    args = parser.parse_args(argv)
    try:
        old = _read(args.catalogue)
        if args.command == "restore":                       # the current file may be the broken one: only the backup is checked
            new = _read(args.backup)
            validate(new)
            if new == old:
                print("no change: the catalogue already holds this backup")
                return 0
            print("backup of the replaced file: %s" % write(args.catalogue, old, new))
            print("restored")
            return 0
        catalogue = validate(old)
        if args.command == "show":
            print("\n".join(show(catalogue)))
            return 0
        wanted, lines = change(catalogue, args.route, args.role, args.voice)
        if lines:
            new = (json.dumps(wanted, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
            validate(new)
            print("\n".join(lines))
            if args.dry_run:
                print("dry run: nothing was written")
            else:
                print("backup: %s" % write(args.catalogue, old, new))
        else:
            print("no change: every chosen role already reads %s" % args.route)
        for agent in sorted({wanted["roles"][n]["agent"] for n in args.role or wanted["roles"] if wanted["roles"][n].get("selectable")}):
            print("\n".join(voice_lines(wanted, agent)))
            if not args.voice:
                print("  The owner's chats with %s follow these, not the role. Use --voice to change them." % agent)
        return 0
    except Refused as exc:
        print("REFUSED: %s" % exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
