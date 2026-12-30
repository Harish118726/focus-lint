from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import pytest

from focus_lint import (
    Anomaly,
    AnomalyReport,
    detect_anomalies,
    detect_anomalies_from_rows,
    format_markdown,
)
from focus_lint.cli import main

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


def _series_row(
    d: date,
    cost: str,
    qty: str = "10",
    *,
    provider: str = "Google Cloud",
    service: str = "BigQuery",
    sub: str = "sub-prod",
    region: str = "us-central1",
    currency: str = "USD",
    unit: str = "TB",
    category: str = "Usage",
    resource_id: str = "res-1",
) -> dict[str, object]:
    return {
        "BillingAccountId": "acct-1",
        "BillingCurrency": currency,
        "BillingPeriodStart": "2026-11-01T00:00:00Z",
        "BillingPeriodEnd": "2026-12-31T23:59:59Z",
        "ChargePeriodStart": f"{d.isoformat()}T00:00:00Z",
        "ChargePeriodEnd": f"{d.isoformat()}T23:59:59Z",
        "ChargeCategory": category,
        "BilledCost": cost,
        "EffectiveCost": cost,
        "ProviderName": provider,
        "ServiceName": service,
        "SubAccountId": sub,
        "RegionId": region,
        "ResourceId": resource_id,
        "ConsumedQuantity": qty,
        "ConsumedUnit": unit,
    }


def test_enterprise_45d_detects_volume_price_and_new_entity_without_noise() -> None:
    report = detect_anomalies(EXAMPLES / "sample_enterprise_45d.csv")
    assert report.rows_excluded_non_usage == 1
    assert report.target_dates == ["2026-12-15"]
    assert report.currencies == ["USD"]
    assert report.warnings == []

    by_service = {a.dimensions["ServiceName"]: a for a in report.anomalies}
    # True volume spike caught despite poisoned historical spike on day 15
    assert "BigQuery" in by_service
    assert by_service["BigQuery"].driver == "volume"
    assert by_service["BigQuery"].severity in {"HIGH", "CRITICAL"}
    assert by_service["BigQuery"].baseline_type == "day_of_week"

    # Unit-price jump caught (commitment expiry / lost discount)
    assert "Compute Engine" in by_service
    assert by_service["Compute Engine"].driver == "unit_price"

    # Cold-start new GPU launch caught
    assert "Amazon EC2 GPU" in by_service
    assert by_service["Amazon EC2 GPU"].rule == "new_entity"
    assert by_service["Amazon EC2 GPU"].baseline_type == "cold_start"

    # $0.50 -> $5.00 false-positive trap filtered out by materiality floor
    assert "Amazon Lambda" not in by_service


def test_policy_suppression_works() -> None:
    report = detect_anomalies(
        EXAMPLES / "sample_enterprise_45d.csv",
        policy_path=EXAMPLES / "sample_policy.json",
    )
    services = {a.dimensions["ServiceName"] for a in report.anomalies}
    assert "Amazon EC2 GPU" not in services
    assert report.suppressed_count == 1
    assert "BigQuery" in services
    assert "Compute Engine" in services


def test_markdown_and_json_outputs() -> None:
    report = detect_anomalies(EXAMPLES / "sample_enterprise_45d.csv")
    md = format_markdown(report)
    assert "## FinOps Anomaly Report" in md
    assert "BigQuery" in md
    payload = json.loads(json.dumps(report.to_dict()))
    assert payload["anomaly_count"] == 3
    assert payload["highest_severity"] in {"HIGH", "CRITICAL"}
    assert payload["currencies"] == ["USD"]
    assert payload["warnings"] == []


def test_cli_fail_on_gate() -> None:
    rc_fail = main(
        [
            "anomalies",
            str(EXAMPLES / "sample_enterprise_45d.csv"),
            "--fail-on",
            "high",
            "--format",
            "markdown",
        ]
    )
    assert rc_fail == 1

    rc_pass = main(
        [
            "anomalies",
            str(EXAMPLES / "sample_enterprise_45d.csv"),
            "--min-delta-usd",
            "99999",
            "--min-new-entity-usd",
            "99999",
            "--fail-on",
            "low",
        ]
    )
    assert rc_pass == 0


def test_flat_baseline_break_zscore_and_mixed_driver() -> None:
    start = date(2026, 11, 1)
    rows = [_series_row(start + timedelta(days=i), "100.00", "10.00") for i in range(6)]
    rows.append(_series_row(start + timedelta(days=6), "300.00", "15.00"))
    cols = list(rows[0].keys())

    mad_report = detect_anomalies_from_rows(cols, rows, method="mad")
    assert len(mad_report.anomalies) == 1
    assert mad_report.anomalies[0].rule == "flat_baseline_break"
    assert mad_report.anomalies[0].driver == "mixed"

    z_report = detect_anomalies_from_rows(cols, rows, method="zscore")
    assert len(z_report.anomalies) == 1
    assert z_report.anomalies[0].rule == "flat_baseline_break"


def test_mixed_currencies_and_mixed_units_safety() -> None:
    start = date(2026, 11, 1)
    rows = [
        _series_row(
            start + timedelta(days=i),
            "100.00",
            "10.00",
            currency="USD" if i % 2 == 0 else "EUR",
            unit="GB" if i == 0 else "TB",
        )
        for i in range(5)
    ]
    rows.append(_series_row(start + timedelta(days=5), "400.00", "40.00", unit="TB"))
    report = detect_anomalies_from_rows(list(rows[0].keys()), rows)
    assert report.currencies == ["EUR", "USD"]
    assert any("Multiple billing currencies" in w for w in report.warnings)
    assert len(report.anomalies) == 1
    assert report.anomalies[0].driver == "unknown"


def test_date_range_suppression_and_empty_rule_safety() -> None:
    start = date(2026, 11, 1)
    rows = [_series_row(start + timedelta(days=i), "100.00", "10.00") for i in range(5)]
    target = start + timedelta(days=5)
    rows.append(_series_row(target, "500.00", "50.00"))
    cols = list(rows[0].keys())

    empty_rule = detect_anomalies_from_rows(cols, rows, policy={"suppressions": [{}]})
    assert len(empty_rule.anomalies) == 1
    assert empty_rule.suppressed_count == 0

    window_rule = detect_anomalies_from_rows(
        cols,
        rows,
        policy={
            "suppressions": [
                {
                    "ServiceName": "bigquery",
                    "date_from": "2026-11-05",
                    "date_to": "2026-11-07",
                    "reason": "Scheduled backfill",
                }
            ]
        },
    )
    assert len(window_rule.anomalies) == 0
    assert window_rule.suppressed_count == 1


def test_cli_github_format_and_error_handling(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = main(
        [
            "anomalies",
            str(EXAMPLES / "sample_enterprise_45d.csv"),
            "--format",
            "github",
        ]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "::error " in out
    assert "::warning " in out
    assert "ANOMALIES |" in out

    bad_policy = tmp_path / "bad_policy.json"
    bad_policy.write_text('{"suppressions": "not-a-list"}', encoding="utf-8")
    assert (
        main(
            [
                "anomalies",
                str(EXAMPLES / "sample_enterprise_45d.csv"),
                "--policy",
                str(bad_policy),
            ]
        )
        == 2
    )
    assert "ERROR |" in capsys.readouterr().err

    assert (
        main(
            [
                "anomalies",
                str(EXAMPLES / "sample_enterprise_45d.csv"),
                "--threshold",
                "-1",
            ]
        )
        == 2
    )
    assert "non-negative" in capsys.readouterr().err

    assert main(["anomalies", str(tmp_path / "missing.csv")]) == 2
    assert "ERROR |" in capsys.readouterr().err


def test_markdown_escapes_pipe_characters() -> None:
    report = AnomalyReport(
        path="export.csv",
        metric="EffectiveCost",
        method="mad",
        rows_scanned=10,
        rows_used=10,
        rows_excluded_non_usage=0,
        target_dates=["2026-12-15"],
        suppressed_count=0,
        currencies=["USD"],
        anomalies=[
            Anomaly(
                date="2026-12-15",
                dimensions={"ProviderName": "AWS", "ServiceName": "Data|Pipeline"},
                rule="mad_spike",
                severity="HIGH",
                actual_cost=300.0,
                expected_baseline=100.0,
                delta_usd=200.0,
                pct_change=200.0,
                score=8.5,
                driver="volume",
                baseline_samples=6,
                baseline_type="day_of_week",
            )
        ],
    )
    md = format_markdown(report)
    assert "Data\\|Pipeline" in md


def test_python39_timestamp_and_ndjson_anomalies(tmp_path: Path) -> None:
    start = date(2026, 11, 1)
    nf = tmp_path / "stream.ndjson"
    lines = []
    for i in range(6):
        d = start + timedelta(days=i)
        row = _series_row(d, "100.00", "10.00")
        row["ChargePeriodStart"] = f"{d.isoformat()}T00:00:00.123456789z"
        lines.append(json.dumps(row))
    spike = _series_row(start + timedelta(days=6), "450.00", "45.00")
    spike["ChargePeriodStart"] = f"{(start + timedelta(days=6)).isoformat()}T00:00:00+0000"
    lines.append(json.dumps(spike))
    nf.write_text("\n".join(lines) + "\n", encoding="utf-8")

    report = detect_anomalies(nf)
    assert len(report.anomalies) == 1
    assert report.anomalies[0].driver == "volume"
