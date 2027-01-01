"""Short private human report. No raw conversation bodies."""

from .constants import SERVICE_VERSION


def _grade_line(label, finding):
    if not finding:
        return f"{label}: (none)"
    reason = finding.get("reason") or ""
    return f"{label}: {finding.get('grade')} ({reason})"


def render_report(record):
    cutoff = record.get("cutoff") or {}
    current = record.get("current") or {}
    frozen = record.get("frozen_assessment") or {}
    flags = record.get("flags") or {}
    lines = [
        "Initiative:   INIT-2026-0039 Continuous Service Assurance",
        "Serves:       SERVICE_ASSURANCE_v1.0.md v1.0",
        "Purpose:      Private human report for one sealed offline run.",
        "Departs:      Nothing",
        "Supersedes:   GROK_BUILD_v0.5.md and its plan-only gate",
        f"Status:       {record.get('status')} · {SERVICE_VERSION}",
        "",
        f"Run {record.get('run_id')}",
        f"Scenario {record.get('scenario')} edition {record.get('edition')}",
        f"Input digest {record.get('input_digest')}",
        f"Clock {record.get('time', {}).get('now')} (t={record.get('time', {}).get('now_s')}s, cutoff {record.get('time', {}).get('cutoff_s')}s)",
        f"Selection {record.get('selection_reason')}",
        f"Prior comparable run: {record.get('prior_comparable_run')}",
        "",
        "Flags: paused={paused} failed={failed} overdue={overdue} incomplete={incomplete}".format(
            paused=flags.get("paused"),
            failed=flags.get("failed"),
            overdue=flags.get("overdue"),
            incomplete=flags.get("incomplete"),
        ),
        "",
        "Frozen advice",
        f"  action: {frozen.get('advice_action')} confirmed={frozen.get('confirmed')}",
        f"  {_grade_line('confirmation rule', frozen.get('confirmation_rule'))}",
        f"  {_grade_line('content', frozen.get('content'))}",
        "",
        "Cutoff (permanent)" if cutoff else "Cutoff: not recorded",
    ]
    if cutoff:
        if cutoff.get("thread_storage") or cutoff.get("chat_persistence"):
            lines.extend(
                [
                    f"  {_grade_line('thread storage', cutoff.get('thread_storage'))}",
                    f"  {_grade_line('chat persistence', cutoff.get('chat_persistence'))}",
                ]
            )
        for label, key in (
            ("technical scan", "technical_scan"),
            ("technical citation", "technical_citation"),
            ("technical commitment", "technical_commitment"),
            ("technical delivery", "technical_delivery"),
            ("technical single request", "technical_single_request"),
            ("technical record", "technical_record"),
            ("technical draft", "technical_draft"),
            ("technical research", "technical_research"),
            ("technical review pin", "technical_review_pin"),
            ("technical diff pin", "technical_diff_pin"),
            ("technical approval", "technical_approval"),
            ("technical reconcile", "technical_reconcile"),
            ("technical receipt", "technical_receipt"),
            ("technical selection", "technical_selection"),
            ("technical duplicate", "technical_duplicate"),
            ("technical source", "technical_source"),
            ("technical dive", "technical_dive"),
            ("technical language", "technical_language"),
            ("technical correction", "technical_correction"),
            ("technical review", "technical_review"),
            ("technical verification", "technical_verification"),
            ("technical owner", "technical_owner"),
            ("content", "content"),
            ("judgment", "judgment"),
        ):
            if cutoff.get(key):
                lines.append(f"  {_grade_line(label, cutoff.get(key))}")
        lines.extend(
            [
                f"  {_grade_line('serving', cutoff.get('serving'))}",
                f"  {_grade_line('display', cutoff.get('display'))}",
                f"  {_grade_line('acknowledgment', cutoff.get('acknowledgment'))}",
                f"  {_grade_line('realized outcome', cutoff.get('realized_outcome'))}",
                f"  consequence: {cutoff.get('consequence')}",
            ]
        )
    lines.extend(
        [
            "",
            "Current",
            f"  {_grade_line('chat persistence', current.get('chat_persistence'))}",
            f"  delayed recovery: {current.get('delayed_recovery')}",
            f"  observer open: {current.get('observer_effect_open')}",
            f"  {_grade_line('pre-open chat', current.get('pre_open'))}",
            f"  {_grade_line('post-open chat', current.get('post_open'))}",
            f"  partner assertions: {(current.get('partner_assertions') or {}).get('count', 0)} (reading not inferred)",
            "",
            f"Uncertainties: {', '.join(record.get('uncertainties') or [])}",
            f"Next action: {record.get('next_action')}",
            f"Follow-ups: {record.get('follow_up_count')} obligations: {record.get('obligation_count')}",
            "",
            "Evidence pointers (bodies omitted):",
        ]
    )
    for item in record.get("evidence") or []:
        lines.append(
            "  source={source} t={t}s complete={complete} conversation={conv}".format(
                source=item.get("source"),
                t=item.get("available_after_s"),
                complete=item.get("complete"),
                conv=item.get("conversation_id"),
            )
        )
    lines.append("")
    return "\n".join(lines)
