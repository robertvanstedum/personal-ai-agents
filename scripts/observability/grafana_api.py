#!/usr/bin/env python3
"""Load the baseline into Grafana-managed alerting on the Grafana Cloud stack (WS3 Wave 2). Standard library only.

New Grafana Cloud stacks (since May 2026) use Grafana-managed alerting only: no hosted Mimir Alertmanager and no
data-source-managed rules. So everything goes through the Grafana instance's own HTTP API, with one service-account
token (``GRAFANA_TOKEN``) and the stack URL (``GRAFANA_URL``, ``https://<stack>.grafana.net``):

    grafana_api.py check        token works; finds the stack's Prometheus data source; says what exists (names only)
    grafana_api.py plan         what ``rules`` and ``routing`` would change, writing nothing
    grafana_api.py rules        rules/minimoi_baseline.json -> Grafana-managed rules in folder "minimoi-baseline",
                                through the documented Prometheus-rule import (/api/convert/prometheus/config/v1/rules),
                                one group at a time; groups of that folder no longer in the file are deleted, and no
                                other folder is ever touched
    grafana_api.py routing      template, contact points, mute timings and the notification policy tree from
                                grafana_notifications.json (provisioning API); needs OPS_TELEGRAM_BOT_TOKEN and
                                GRAFANA_DEADMAN_URL, checked for shape
    grafana_api.py dashboard    dashboards/platform_overview.json, overwritten by uid

Secrets arrive only in the environment (grafana_apply.sh reads them from SSM). Nothing here prints a token, a URL with
a secret in it, or a response body: errors name the step and the HTTP status. Provisioned resources are locked in the
UI (the repo is the source); the policy PUT replaces the stack's whole notification tree.
"""
from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable

REPO = Path(__file__).resolve().parents[2]
CONF = REPO / "config" / "observability"
NAMESPACE = "minimoi-baseline"
CONVERT = "/api/convert/prometheus/config/v1/rules"
PROV = "/api/v1/provisioning"
_BASE = re.compile(r"^https://[a-z0-9-]{1,63}\.grafana\.net$")
_DS_NAME = re.compile(r"^grafanacloud-[a-z0-9-]+-prom$")
_UID = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
_GROUP_LINE = re.compile(r"(?m)^\s*-\s+name:\s*['\"]?([A-Za-z0-9_.-]+)")
SHAPES = {
    "OPS_TELEGRAM_BOT_TOKEN": re.compile(r"^[0-9]{5,15}:[A-Za-z0-9_-]{30,64}$"),
    "GRAFANA_DEADMAN_URL": re.compile(r"^https://hc-ping\.com/[A-Za-z0-9_-]{1,64}(/[A-Za-z0-9_-]{1,64})?$"),
}
_PLACEHOLDER = re.compile(r"@@([A-Z_]+)@@")


class ApiError(RuntimeError):
    """A failure described by step and status only."""


Opener = Callable[[str, str, bytes | None, dict], tuple[int, bytes]]


def _urlopen(method: str, url: str, data: bytes | None, headers: dict) -> tuple[int, bytes]:
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:    # noqa: S310 - fixed https stack host
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except (urllib.error.URLError, OSError) as exc:
        raise ApiError(f"cannot reach the stack ({type(exc).__name__})") from None


class Client:
    def __init__(self, base: str, token: str, opener: Opener = _urlopen):
        base = (base or "").strip().rstrip("/")
        if not _BASE.match(base):
            raise ApiError("GRAFANA_URL must be https://<stack>.grafana.net")
        if not token:
            raise ApiError("GRAFANA_TOKEN is empty")
        self.base, self._token, self._open = base, token.strip(), opener

    def call(self, method: str, path: str, body=None, headers: dict | None = None) -> tuple[int, object]:
        data = None if body is None else json.dumps(body).encode("utf-8")
        h = {"Authorization": f"Bearer {self._token}", "Accept": "application/json"}
        if data is not None:
            h["Content-Type"] = "application/json"
        h.update(headers or {})
        status, raw = self._open(method, self.base + path, data, h)
        try:
            doc = json.loads(raw) if raw else None
        except ValueError:
            doc = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
        return status, doc

    def need(self, step: str, method: str, path: str, body=None, headers=None, ok=(200, 201, 202, 204)):
        status, doc = self.call(method, path, body, headers)
        if status not in ok:
            raise ApiError(f"{step}: HTTP {status}")
        return doc


def _q(text: str) -> str:
    return urllib.parse.quote(text, safe="")


# --- the data source the rules query ----------------------------------------------------------------------------

def datasource_uid(client: Client, env) -> str:
    override = (env.get("MINIMOI_GRAFANA_DS_UID") or "").strip()
    if override:
        if not _UID.match(override):
            raise ApiError("MINIMOI_GRAFANA_DS_UID is not a plain uid")
        return override
    found = [d for d in (client.need("datasources", "GET", "/api/datasources") or [])
             if isinstance(d, dict) and d.get("type") == "prometheus" and _DS_NAME.match(str(d.get("name", "")))]
    if len(found) != 1:
        raise ApiError(f"datasources: expected one grafanacloud-<stack>-prom data source, found {len(found)} "
                       "(set MINIMOI_GRAFANA_DS_UID)")
    uid = str(found[0].get("uid", ""))
    if not _UID.match(uid):
        raise ApiError("datasources: the Prometheus data source has an unexpected uid")
    return uid


# --- rules ------------------------------------------------------------------------------------------------------

def load_groups(path: Path = CONF / "rules" / "minimoi_baseline.json") -> list[dict]:
    groups = json.loads(path.read_text("utf-8"))["groups"]
    names = [g["name"] for g in groups]
    if len(set(names)) != len(names) or not all(n.startswith("minimoi-") for n in names):
        raise ApiError("rules: group names must be unique and start with minimoi-")
    return groups


def existing_groups(client: Client, ds: str) -> set[str]:
    status, doc = client.call("GET", f"{CONVERT}/{_q(NAMESPACE)}", headers={"X-Grafana-Alerting-Datasource-UID": ds})
    if status == 404:
        return set()
    if status != 200:
        raise ApiError(f"rules read: HTTP {status}")
    if isinstance(doc, dict):
        return {g.get("name") for g in doc.get(NAMESPACE, []) if isinstance(g, dict) and g.get("name")}
    return set(_GROUP_LINE.findall(doc or ""))                    # the import API answers YAML by default


def sync_rules(client: Client, ds: str, groups: list[dict], write: bool) -> dict:
    have = existing_groups(client, ds)
    want = [g["name"] for g in groups]
    plan = {"create": [n for n in want if n not in have], "update": [n for n in want if n in have],
            "delete": sorted(n for n in have if n not in want and n.startswith("minimoi-"))}
    if write:
        headers = {"X-Grafana-Alerting-Datasource-UID": ds}
        for group in groups:
            client.need(f"rules group {group['name']}", "POST", f"{CONVERT}/{_q(NAMESPACE)}", group, headers)
        for name in plan["delete"]:
            client.need(f"rules delete {name}", "DELETE", f"{CONVERT}/{_q(NAMESPACE)}/{_q(name)}", headers=headers)
    return plan


# --- routing ----------------------------------------------------------------------------------------------------

def render_spec(env, path: Path = CONF / "grafana_notifications.json") -> dict:
    """The routing spec with its placeholders filled. Each value is checked for shape first and inserted into the
    parsed structure (never into JSON text), so no value can change the document around it."""
    spec = json.loads(path.read_text("utf-8"))

    def fill(node):
        if isinstance(node, dict):
            return {k: fill(v) for k, v in node.items()}
        if isinstance(node, list):
            return [fill(v) for v in node]
        if isinstance(node, str):
            match = _PLACEHOLDER.fullmatch(node)
            if match:
                name = match.group(1)
                value = (env.get(name) or "").strip()
                if name not in SHAPES or not SHAPES[name].match(value):
                    raise ApiError(f"routing: {name} is missing or not the expected shape")
                return value
            if "@@" in node:
                raise ApiError("routing: a placeholder is embedded in other text")
        return node

    spec = fill(spec)
    for template in spec.get("templates", []):
        template["template"] = (path.parent / template.pop("file")).read_text("utf-8")
    return spec


def apply_routing(client: Client, spec: dict, write: bool) -> dict:
    current = client.need("contact points read", "GET", f"{PROV}/contact-points") or []
    have_cp = {c.get("uid") for c in current if isinstance(c, dict)}
    plan = {"templates": [t["name"] for t in spec["templates"]],
            "contact_points": {c["name"]: ("update" if c["uid"] in have_cp else "create") for c in spec["contact_points"]},
            "mute_timings": {}, "policies": "replace"}
    for mt in spec["mute_timings"]:
        status, _ = client.call("GET", f"{PROV}/mute-timings/{_q(mt['name'])}")
        if status not in (200, 404):
            raise ApiError(f"mute timing read {mt['name']}: HTTP {status}")
        plan["mute_timings"][mt["name"]] = "update" if status == 200 else "create"
    if not write:
        return plan
    for t in spec["templates"]:                                    # templates first: contact points refer to them
        client.need(f"template {t['name']}", "PUT", f"{PROV}/templates/{_q(t['name'])}", {"template": t["template"]})
    for cp in spec["contact_points"]:
        if plan["contact_points"][cp["name"]] == "update":
            client.need(f"contact point {cp['name']}", "PUT", f"{PROV}/contact-points/{_q(cp['uid'])}", cp)
        else:
            client.need(f"contact point {cp['name']}", "POST", f"{PROV}/contact-points", cp)
    for mt in spec["mute_timings"]:
        if plan["mute_timings"][mt["name"]] == "update":
            client.need(f"mute timing {mt['name']}", "PUT", f"{PROV}/mute-timings/{_q(mt['name'])}", mt)
        else:
            client.need(f"mute timing {mt['name']}", "POST", f"{PROV}/mute-timings", mt)
    client.need("notification policies", "PUT", f"{PROV}/policies", spec["policies"])
    return plan


# --- dashboard --------------------------------------------------------------------------------------------------

def apply_dashboard(client: Client, path: Path = CONF / "dashboards" / "platform_overview.json") -> str:
    dash = json.loads(path.read_text("utf-8"))
    dash.pop("id", None)
    client.need("dashboard", "POST", "/api/dashboards/db",
                {"dashboard": dash, "overwrite": True, "message": "WS3 baseline from the repo"})
    return dash["uid"]


# --- the command line -------------------------------------------------------------------------------------------

def main(argv=None, env=None, opener: Opener = _urlopen, out=sys.stdout, err=sys.stderr) -> int:
    argv = sys.argv[1:] if argv is None else argv
    env = os.environ if env is None else env
    if len(argv) != 1 or argv[0] not in ("check", "plan", "rules", "routing", "dashboard"):
        print("usage: grafana_api.py check|plan|rules|routing|dashboard", file=err)
        return 2
    mode = argv[0]
    try:
        client = Client(env.get("GRAFANA_URL", ""), env.get("GRAFANA_TOKEN", ""), opener)
        if mode == "dashboard":
            print(f"dashboard: {apply_dashboard(client)} loaded", file=out)
            return 0
        if mode in ("check", "plan", "rules"):
            ds = datasource_uid(client, env)
            print(f"datasource: {ds}", file=out)
        if mode == "check":
            print(f"rules folder {NAMESPACE}: {len(existing_groups(client, ds))} groups", file=out)
            cps = client.need("contact points read", "GET", f"{PROV}/contact-points") or []
            print("contact points: " + ", ".join(sorted(str(c.get("name")) for c in cps if isinstance(c, dict))), file=out)
            return 0
        if mode in ("plan", "rules"):
            plan = sync_rules(client, ds, load_groups(), write=(mode == "rules"))
            print("rules: " + json.dumps(plan, sort_keys=True), file=out)
        if mode == "plan":
            plan = apply_routing(client, render_spec(env), write=False) if env.get("OPS_TELEGRAM_BOT_TOKEN") else None
            print("routing: " + (json.dumps(plan, sort_keys=True) if plan else "not checked (no routing values)"), file=out)
        if mode == "routing":
            plan = apply_routing(client, render_spec(env), write=True)
            print("routing: " + json.dumps(plan, sort_keys=True), file=out)
    except ApiError as exc:
        print(f"grafana: {exc}", file=err)
        return 1
    except (OSError, ValueError, KeyError) as exc:
        print(f"grafana: {type(exc).__name__}", file=err)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
