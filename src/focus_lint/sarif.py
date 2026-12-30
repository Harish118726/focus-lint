"""SARIF v2.1.0 formatters for GitHub Code Scanning integration."""

from __future__ import annotations

from typing import Any

from focus_lint.anomalies import AnomalyReport
from focus_lint.validator import ValidationReport

SARIF_SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"
INFORMATION_URI = "https://github.com/Harish118726/focus-lint"

_RULE_DESCRIPTIONS: dict[str, str] = {
    "missing_required_column": "Required FinOps FOCUS v1.0 column is missing.",
    "missing_recommended_column": "Recommended FinOps FOCUS column is missing.",
    "empty_required_value": "Required FOCUS identifier column is blank.",
    "invalid_charge_category": "ChargeCategory is not a valid FOCUS enum value.",
    "invalid_currency": "BillingCurrency is not a valid ISO-4217 3-letter uppercase code.",
    "mixed_currencies": "Export mixes multiple billing currencies in one file.",
    "invalid_decimal": "Cost or quantity column contains a non-numeric or non-finite value.",
    "positive_credit_cost": "Credit row has a positive cost instead of a negative credit.",
    "invalid_tags_json": "Tags column is not a valid JSON object.",
    "invalid_timestamp": "Period timestamp is not valid ISO-8601.",
    "mixed_timezone_awareness": "Start and end timestamps mix naive and timezone-aware values.",
    "inverted_period": "Period start timestamp is after period end timestamp.",
    "charge_outside_billing_period": "ChargePeriod extends outside BillingPeriod bounds.",
    "mad_spike": "Day-of-week Modified Z-Score (Median + MAD) cost spike detected.",
    "zscore_spike": "Z-Score cost spike detected.",
    "flat_baseline_break": "Cost rose sharply above a zero-variance historical baseline.",
    "new_entity": "Newly observed entity spend exceeded the cold-start threshold.",
    "issues_truncated": "Additional validation issues were omitted due to the --max-issues cap.",
}


def _rule_entry(rule_id: str, default_level: str) -> dict[str, Any]:
    desc = _RULE_DESCRIPTIONS.get(rule_id, f"focus-lint rule: {rule_id}")
    return {
        "id": rule_id,
        "name": rule_id,
        "shortDescription": {"text": desc},
        "defaultConfiguration": {"level": default_level},
        "helpUri": INFORMATION_URI,
    }


def _sarif_envelope(
    version: str,
    rules: list[dict[str, Any]],
    results: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "$schema": SARIF_SCHEMA,
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "focus-lint",
                        "version": version,
                        "informationUri": INFORMATION_URI,
                        "rules": rules,
                    }
                },
                "results": results,
            }
        ],
    }


def validation_report_to_sarif(report: ValidationReport, version: str) -> dict[str, Any]:
    """Convert a ValidationReport into a SARIF v2.1.0 dictionary."""
    rules_map: dict[str, dict[str, Any]] = {}
    results: list[dict[str, Any]] = []
    uri = report.path.replace("\\", "/")

    for issue in report.issues:
        level = "error" if issue.severity == "ERROR" else "warning"
        rules_map.setdefault(issue.rule, _rule_entry(issue.rule, level))
        # CSV row 1 maps to physical line 2 (line 1 is the header).
        start_line = (issue.row + 1) if issue.row is not None else 1
        results.append(
            {
                "ruleId": issue.rule,
                "level": level,
                "message": {
                    "text": (f"[{issue.column}] {issue.message}" if issue.column else issue.message)
                },
                "locations": [
                    {
                        "physicalLocation": {
                            "artifactLocation": {"uri": uri},
                            "region": {"startLine": start_line},
                        }
                    }
                ],
            }
        )

    if report.truncated_issues > 0:
        trunc_rule = "issues_truncated"
        rules_map.setdefault(trunc_rule, _rule_entry(trunc_rule, "warning"))
        results.append(
            {
                "ruleId": trunc_rule,
                "level": "warning",
                "message": {
                    "text": (
                        f"{report.truncated_issues} additional validation issue(s) omitted "
                        f"due to --max-issues cap (total errors={report.error_count}, "
                        f"warnings={report.warning_count})."
                    )
                },
                "locations": [
                    {
                        "physicalLocation": {
                            "artifactLocation": {"uri": uri},
                            "region": {"startLine": 1},
                        }
                    }
                ],
            }
        )

    return _sarif_envelope(version, list(rules_map.values()), results)


def anomaly_report_to_sarif(report: AnomalyReport, version: str) -> dict[str, Any]:
    """Convert an AnomalyReport into a SARIF v2.1.0 dictionary."""
    rules_map: dict[str, dict[str, Any]] = {}
    results: list[dict[str, Any]] = []
    uri = report.path.replace("\\", "/")

    for anomaly in report.anomalies:
        level = "error" if anomaly.severity in {"HIGH", "CRITICAL"} else "warning"
        rules_map.setdefault(anomaly.rule, _rule_entry(anomaly.rule, level))
        entity = " / ".join(v for v in anomaly.dimensions.values() if v)
        pct = f" ({anomaly.pct_change:+.1f}%)" if anomaly.pct_change is not None else ""
        results.append(
            {
                "ruleId": anomaly.rule,
                "level": level,
                "message": {
                    "text": (
                        f"{anomaly.severity} [{anomaly.date}] {entity} | driver={anomaly.driver} | "
                        f"actual=${anomaly.actual_cost:.2f} base=${anomaly.expected_baseline:.2f} "
                        f"delta=+${anomaly.delta_usd:.2f}{pct} score={anomaly.score:.2f}"
                    )
                },
                "locations": [
                    {
                        "physicalLocation": {
                            "artifactLocation": {"uri": uri},
                            "region": {"startLine": 1},
                        }
                    }
                ],
            }
        )

    return _sarif_envelope(version, list(rules_map.values()), results)
