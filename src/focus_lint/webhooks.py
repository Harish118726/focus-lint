"""Zero-cost Slack Block Kit and Discord Embed webhook payload formatters."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from focus_lint.anomalies import AnomalyReport

_DISCORD_COLORS = {
    "CRITICAL": 0xE11D48,  # rose
    "HIGH": 0xD97706,  # amber
    "MEDIUM": 0x0284C7,  # cyan
    "LOW": 0x64748B,  # slate
    None: 0x059669,  # emerald
}


def format_slack_payload(report: AnomalyReport, max_items: int = 10) -> dict[str, Any]:
    """Build a Slack Block Kit JSON payload for an AnomalyReport."""
    highest = report.highest_severity() or "NONE"
    header_text = f"focus-lint: {len(report.anomalies)} anomaly(s) ({highest})"
    blocks: list[dict[str, Any]] = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": header_text[:150]},
        },
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*Metric*\n`{report.metric}` (`{report.method}`)"},
                {"type": "mrkdwn", "text": f"*Dates*\n{', '.join(report.target_dates) or 'none'}"},
                {
                    "type": "mrkdwn",
                    "text": f"*Rows Used*\n{report.rows_used:,} / {report.rows_scanned:,}",
                },
                {"type": "mrkdwn", "text": f"*Suppressed*\n{report.suppressed_count}"},
            ],
        },
    ]

    if not report.anomalies:
        blocks.append(
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": "No anomalies exceeded configured thresholds."},
            }
        )
    else:
        blocks.append({"type": "divider"})
        for a in report.anomalies[:max_items]:
            entity = " / ".join(v for v in a.dimensions.values() if v)
            pct = f" ({a.pct_change:+.1f}%)" if a.pct_change is not None else ""
            text = (
                f"*{a.severity}* | `{a.date}` | {entity}\n"
                f"Rule: `{a.rule}` | Driver: `{a.driver}` | "
                f"Actual: `${a.actual_cost:,.2f}` | Base: `${a.expected_baseline:,.2f}` | "
                f"Delta: `+${a.delta_usd:,.2f}{pct}`"
            )
            blocks.append(
                {
                    "type": "section",
                    "text": {"type": "mrkdwn", "text": text[:3000]},
                }
            )
        remaining = len(report.anomalies) - max_items
        if remaining > 0:
            blocks.append(
                {
                    "type": "context",
                    "elements": [
                        {"type": "mrkdwn", "text": f"{remaining} additional anomaly(s) omitted."}
                    ],
                }
            )

    return {"text": header_text, "blocks": blocks}


def format_discord_payload(report: AnomalyReport, max_items: int = 10) -> dict[str, Any]:
    """Build a Discord Embed JSON payload for an AnomalyReport."""
    highest = report.highest_severity()
    color = _DISCORD_COLORS.get(highest, 0x64748B)
    title = f"focus-lint Anomalies: {len(report.anomalies)} found ({highest or 'NONE'})"
    description = (
        f"Metric: `{report.metric}` (`{report.method}`) | "
        f"Dates: {', '.join(report.target_dates) or 'none'} | "
        f"Suppressed: {report.suppressed_count}"
    )

    fields: list[dict[str, Any]] = []
    for a in report.anomalies[: min(max_items, 25)]:
        entity = " / ".join(v for v in a.dimensions.values() if v) or "Unknown"
        pct = f" ({a.pct_change:+.1f}%)" if a.pct_change is not None else ""
        fields.append(
            {
                "name": f"[{a.severity}] {entity}"[:256],
                "value": (
                    f"`{a.date}` • `{a.rule}` • driver `{a.driver}`\n"
                    f"Actual `${a.actual_cost:,.2f}` vs Base `${a.expected_baseline:,.2f}` "
                    f"(+${a.delta_usd:,.2f}{pct})"
                )[:1024],
                "inline": False,
            }
        )

    if not fields:
        description += "\nNo anomalies exceeded configured thresholds."

    return {
        "embeds": [
            {
                "title": title[:256],
                "description": description[:4096],
                "color": color,
                "fields": fields,
                "footer": {"text": "focus-lint (zero-dependency FinOps CLI)"},
                "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            }
        ]
    }
