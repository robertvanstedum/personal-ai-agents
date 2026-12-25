"""Self-contained escaped HTML. Displayed values never include raw private fields."""

from __future__ import annotations

import html
import json

PRIVATE = ("title", "prompt", "body", "account_label", "secret", "api_key", "token")


def esc(value):
    if value is None:
        return "unknown"
    return html.escape(str(value), quote=True)


def _cell(value):
    if value is True:
        return "true"
    if value is False:
        return "false"
    if value is None:
        return "unknown"
    return esc(value)


def _table(headers, rows, table_id):
    head = "".join(f"<th><button type=button>{esc(name)}</button></th>" for name in headers)
    body = []
    for row in rows:
        cells = "".join(f"<td>{_cell(item)}</td>" for item in row)
        body.append(f"<tr>{cells}</tr>")
    return (
        f'<section class="scroll"><table data-table="{esc(table_id)}">'
        f"<thead><tr>{head}</tr></thead><tbody>{''.join(body)}</tbody></table></section>"
    )


def render_historical(report):
    routes = report.get("routes") or []
    headers = [
        "Recipient", "All asks", "Linked answers", "1 h", "4 h",
        "Chicago today", "Overnight", "By 06:00",
    ]
    rows = [
        [
            row["recipient"], row["all_asks"], row["linked_answers"], row["last_hour"],
            row["last_four_hours"], row["chicago_today"], row["overnight_asks"], row["answered_by_0600"],
        ]
        for row in routes
    ]
    outstanding = report.get("windows", {}).get("all_captured", {}).get("outstanding") or []
    open_rows = [
        [item["ask"], item["recipient"], item["recorded"], item["age_seconds"], item["opened_before_window"]]
        for item in outstanding
    ]
    timing_rows = [
        [
            row["ask"], row["recipient"], row["state"], row["delivery_s"], row["dispatch_s"],
            row["wait_delivery_to_dispatch_s"], row["receipt_s"], row["result_s"],
            row["attempts"], row["needs_you"],
        ]
        for row in report.get("timelines") or []
    ]
    host = report.get("host") or {}
    unknown = report.get("unknown") or {}
    missing = report.get("missing_sources") or []
    spend = report.get("spending") or {}
    return f"""<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>MiniMoi operational report</title>
<style>
body{{margin:0 auto;padding:1rem;max-width:1100px;background:#f7f4ef;color:#14261f;font:16px/1.45 system-ui,sans-serif}}
h1{{font-size:clamp(1.4rem,4vw,2rem);margin:.2em 0}}
h2{{font-size:1.1rem;margin:1.4em 0 .4em}}
small,.muted{{color:#4d655c}}
.scroll{{overflow:auto;-webkit-overflow-scrolling:touch;margin:0 0 1rem}}
table{{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums;min-width:36rem}}
th,td{{padding:.55rem .7rem;border-bottom:1px solid #c9d5ce;text-align:right;white-space:nowrap}}
th:first-child,td:first-child{{text-align:left}}
button{{font:inherit;border:0;background:none;color:inherit;padding:.35rem;min-height:2.5rem;cursor:pointer;text-decoration:underline}}
.banner{{background:#e7eee9;padding:.75rem 1rem;border-radius:8px}}
.unknown{{color:#8a3b16}}
@media (max-width:640px){{body{{padding:.75rem}}table{{font-size:.92rem}}}}
</style>
<p class="muted">provenance {esc(report.get("provenance"))} · as of {esc(report.get("as_of"))} · {esc(report.get("sample"))}</p>
<h1>Operational visibility</h1>
<p class="banner">Source time is the recorded message stamp. Pickup, execution and charges are not inferred from a reply. Continuous monitoring is not claimed.</p>
<h2>Counts by route and window</h2>
{_table(headers, rows, "routes")}
<h2>Unanswered</h2>
{_table(["Ask", "Recipient", "Recorded", "Age s", "Opened before window"], open_rows, "open")}
<h2>Ledger timings</h2>
<p class="muted">Dispatch None stays unknown. A receipt is not execution. Delivery is not pickup.</p>
{_table(["Ask", "Recipient", "State", "Delivery s", "Dispatch s", "Wait to dispatch s", "Receipt s", "Result s", "Attempts", "Needs you"], timing_rows, "timings")}
<h2>Worker, host and recovery</h2>
<table><tbody>
<tr><td>Last heartbeat</td><td class="unknown">{esc(report.get("last_heartbeat"))}</td></tr>
<tr><td>Recovery</td><td class="unknown">{esc(report.get("recovery_at"))}</td></tr>
<tr><td>Host captured</td><td>{esc(host.get("captured_at"))}</td></tr>
<tr><td>Host stale</td><td>{esc(host.get("stale"))}</td></tr>
<tr><td>Stale interval s</td><td>{esc(host.get("stale_interval_s"))}</td></tr>
<tr><td>CPU busy %</td><td>{esc(host.get("cpu_busy_pct"))}</td></tr>
<tr><td>Memory available %</td><td>{esc(host.get("memory_available_pct"))}</td></tr>
<tr><td>Disk available %</td><td>{esc(host.get("disk_available_pct"))}</td></tr>
<tr><td>Postgres connections</td><td>{esc(host.get("postgres_connections"))}</td></tr>
<tr><td>Spending</td><td class="unknown">{esc(spend.get("display"))}</td></tr>
<tr><td>Coverage</td><td class="unknown">{esc(spend.get("coverage"))}</td></tr>
</tbody></table>
<h2>Unknowns and missing sources</h2>
<ul>
{''.join(f"<li>{esc(name)}: {esc(value)}</li>" for name, value in unknown.items())}
{''.join(f"<li>missing: {esc(name)}</li>" for name in missing)}
</ul>
<script>
document.querySelectorAll("table").forEach(table => {{
  const body = table.tBodies[0];
  if (!body) return;
  table.querySelectorAll("th").forEach((h, i) => {{
    const btn = h.querySelector("button");
    if (!btn) return;
    btn.onclick = () => {{
      const desc = h.getAttribute("aria-sort") !== "descending";
      table.querySelectorAll("th").forEach(x => x.removeAttribute("aria-sort"));
      h.setAttribute("aria-sort", desc ? "descending" : "ascending");
      body.append(...Array.from(body.rows).sort((a, b) =>
        a.cells[i].textContent.localeCompare(b.cells[i].textContent, "en", {{numeric: true}}) * (desc ? -1 : 1)
      ));
    }};
  }});
}});
</script>
</html>
"""


def render_r2(report):
    rows = []
    for item in report.get("rows") or []:
        attr = item.get("attribution") or {}
        rows.append([
            item.get("instance"),
            item.get("work"),
            item.get("ask"),
            item.get("idle_start_over_10s"),
            item.get("tokens"),
            item.get("spend_micros"),
            item.get("coverage"),
            item.get("attempts"),
            " ".join(str(status) for status in item.get("http_status") or []),
            " ".join(str(value) for value in attr.get("unknown_attempts") or []),
            (attr.get("known_micros") or {}).get("text"),
        ])
    host = report.get("restart") or {}
    return f"""<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>MiniMoi R2 accounting report</title>
<style>
body{{margin:0 auto;padding:1rem;max-width:1100px;background:#f7f4ef;color:#14261f;font:16px/1.45 system-ui,sans-serif}}
h1{{font-size:clamp(1.4rem,4vw,2rem)}}
.scroll{{overflow:auto;-webkit-overflow-scrolling:touch}}
table{{width:100%;border-collapse:collapse;min-width:40rem;font-variant-numeric:tabular-nums}}
th,td{{padding:.55rem .7rem;border-bottom:1px solid #c9d5ce;text-align:right}}
th:first-child,td:first-child{{text-align:left}}
button{{font:inherit;border:0;background:none;text-decoration:underline;min-height:2.5rem}}
.unknown{{color:#8a3b16}}
@media (max-width:640px){{body{{padding:.75rem}}}}
</style>
<p>provenance {esc(report.get("provenance"))}</p>
<h1>Corrected R2 ask view</h1>
<p>A missing start is unknown. An API success with no HTTP status is unknown. A receipt is not execution. Missing cost is unpriced, not $0.0000.</p>
<div class="scroll">
{_table(["Instance", "Work", "Ask", "Idle start over 10s", "Tokens", "Spend micros", "Coverage", "Attempts", "HTTP", "Unknown retries", "Known micros"], rows, "asks")}
</div>
<ul>
<li>asks {esc(report.get("asks"))}</li>
<li>tokens {esc(report.get("tokens"))}</li>
<li>known micros {esc(report.get("spend_micros"))}</li>
<li>source rows {esc(report.get("source_rows"))}</li>
<li>unique events {esc(report.get("unique_events"))}</li>
<li>last heartbeat {esc(host.get("last_heartbeat", "unknown"))}</li>
<li>queue age s {esc((host.get("instances") or {}).get("i1", {}).get("queue_age_s", "unknown"))}</li>
</ul>
<script>
document.querySelectorAll("table").forEach(table => {{
  const body = table.tBodies[0];
  if (!body) return;
  table.querySelectorAll("th button").forEach((btn, i) => {{
    btn.onclick = () => {{
      const h = btn.parentElement;
      const desc = h.getAttribute("aria-sort") !== "descending";
      table.querySelectorAll("th").forEach(x => x.removeAttribute("aria-sort"));
      h.setAttribute("aria-sort", desc ? "descending" : "ascending");
      body.append(...Array.from(body.rows).sort((a, b) =>
        a.cells[i].textContent.localeCompare(b.cells[i].textContent, "en", {{numeric: true}}) * (desc ? -1 : 1)
      ));
    }};
  }});
}});
</script>
</html>
"""


def scrub(value):
    if isinstance(value, dict):
        return {key: scrub(item) for key, item in value.items() if key not in PRIVATE}
    if isinstance(value, list):
        return [scrub(item) for item in value]
    return value


def dumps(report):
    return json.dumps(scrub(report), indent=2, sort_keys=True) + "\n"
