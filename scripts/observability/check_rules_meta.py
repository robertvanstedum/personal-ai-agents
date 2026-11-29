#!/usr/bin/env python3
"""Rule hygiene for config/observability/rules (WS3 Wave 2; adapted from spec 161 / observability-o1).

Fails (exit 1) unless every rule:
  * has labels.severity in {critical, warning, none}, labels.route in {page, board, deadman} and labels.minimoi_alert_key;
  * pages only as critical or warning, and only the Watchdog uses the deadman route;
  * has annotations.summary and annotations.runbook_url naming a file that exists in the repo;
  * appears in the promtool tests with a firing case and (except the Watchdog) a quiet case;
  * uses only metric names that the agent lets off the host (the KEEP-NAMES list in config.alloy) and, for minimoi_*
    names, that the trap exporter actually publishes. So a rule can never wait on a series that cannot arrive.
Prints one line per problem; never prints rule values.
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
CONF = ROOT / "config" / "observability"
SEVERITIES, ROUTES = {"critical", "warning", "none"}, {"page", "board", "deadman"}
BUILTINS = {"ALERTS", "ALERTS_FOR_STATE"}
_METRIC = re.compile(r"\b(minimoi_[a-z_]+|node_[A-Za-z0-9_]+|up|scrape_[a-z_]+|ALERTS(?:_FOR_STATE)?)\b")


def alloy_keep_names(text: str | None = None) -> re.Pattern:
    text = text if text is not None else (CONF / "alloy" / "config.alloy").read_text("utf-8")
    after = text.split("// KEEP-NAMES", 1)[1]
    return re.compile(re.search(r'regex\s*=\s*"([^"]+)"', after).group(1))


def alloy_keep_labels(text: str | None = None) -> re.Pattern:
    text = text if text is not None else (CONF / "alloy" / "config.alloy").read_text("utf-8")
    after = text.split("// KEEP-LABELS", 1)[1]
    return re.compile(re.search(r'regex\s*=\s*"([^"]+)"', after).group(1))


def exporter_metrics() -> set[str]:
    """The metric names the exporter can publish: the keys of its HELP table (read without importing it)."""
    tree = ast.parse((ROOT / "scripts" / "jobs" / "exporter.py").read_text("utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "HELP" for t in node.targets):
            return {k.value for k in node.value.keys}
    raise RuntimeError("exporter HELP table not found")


def metric_problems(name: str, expr: str, keep: re.Pattern, published: set[str]) -> list[str]:
    out = []
    for metric in sorted(set(_METRIC.findall(expr))):
        if metric in BUILTINS:
            continue
        if not keep.fullmatch(metric):
            out.append(f"{name}: metric never leaves the host (not in config.alloy KEEP-NAMES): {metric}")
        elif metric.startswith("minimoi_") and metric not in published:
            out.append(f"{name}: metric the exporter does not publish: {metric}")
    return out


def load_rules() -> list[dict]:
    rules = []
    for f in sorted((CONF / "rules").glob("*.yaml")):
        for group in (yaml.safe_load(f.read_text()) or {}).get("groups", []):
            rules += group.get("rules", [])
    return rules


def main() -> int:
    keep, published = alloy_keep_names(), exporter_metrics()
    problems, rules = [], load_rules()
    tested_firing, tested_quiet = set(), set()
    for f in sorted((CONF / "rules" / "tests").glob("*.yaml")):
        for test in (yaml.safe_load(f.read_text()) or {}).get("tests", []):
            for case in test.get("alert_rule_test", []):
                (tested_firing if case.get("exp_alerts") else tested_quiet).add(case["alertname"])
    names = [r.get("alert", "<unnamed>") for r in rules]
    for dup in sorted({n for n in names if names.count(n) > 1}):
        problems.append(f"{dup}: defined more than once")
    for rule in rules:
        name = rule.get("alert", "<unnamed>")
        labels, ann = rule.get("labels", {}), rule.get("annotations", {})
        severity, route = labels.get("severity"), labels.get("route")
        if severity not in SEVERITIES:
            problems.append(f"{name}: severity missing or invalid")
        if route not in ROUTES:
            problems.append(f"{name}: route missing or invalid")
        if route == "page" and severity not in ("critical", "warning"):
            problems.append(f"{name}: a paging rule must be critical or warning")
        if (route == "deadman") != (name == "Watchdog"):
            problems.append(f"{name}: only the Watchdog uses the deadman route")
        if not labels.get("minimoi_alert_key"):
            problems.append(f"{name}: minimoi_alert_key missing")
        if not ann.get("summary"):
            problems.append(f"{name}: summary missing")
        runbook = ann.get("runbook_url", "")
        if not runbook or not (ROOT / runbook).is_file():
            problems.append(f"{name}: runbook_url missing or file not found")
        if name not in tested_firing:
            problems.append(f"{name}: no firing test")
        if name not in tested_quiet and name != "Watchdog":
            problems.append(f"{name}: no quiet test")
        problems += metric_problems(name, rule.get("expr", ""), keep, published)
    for p in problems:
        print(p)
    print(f"{len(rules)} rules checked, {len(problems)} problems")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
