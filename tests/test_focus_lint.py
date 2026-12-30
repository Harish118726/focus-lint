from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from focus_lint import (
    RECOMMENDED_COLUMNS,
    REQUIRED_COLUMNS,
    Issue,
    ValidationReport,
    __version__,
    inspect_file,
    validate_file,
    validate_rows,
)
from focus_lint.cli import main

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


def _base_row(**overrides: object) -> dict[str, object]:
    row: dict[str, object] = {
        "BillingAccountId": "a1",
        "BillingCurrency": "USD",
        "BillingPeriodStart": "2026-11-01T00:00:00Z",
        "BillingPeriodEnd": "2026-12-01T00:00:00Z",
        "ChargePeriodStart": "2026-11-01T00:00:00Z",
        "ChargePeriodEnd": "2026-11-01T01:00:00Z",
        "ChargeCategory": "Usage",
        "BilledCost": "1.00",
        "EffectiveCost": "1.00",
        "ProviderName": "AWS",
        "ServiceName": "S3",
        "ServiceCategory": "Storage",
        "RegionId": "us-east-1",
        "ResourceId": "bucket-1",
        "SubAccountId": "sub-1",
        "PricingCategory": "On-Demand",
        "ConsumedQuantity": "10",
        "ConsumedUnit": "GB",
        "Tags": '{"env":"dev"}',
    }
    row.update(overrides)
    return row


def test_valid_csv_passes() -> None:
    report = validate_file(EXAMPLES / "sample_valid_focus.csv")
    assert report.passed() is True
    assert report.error_count == 0
    assert report.warning_count == 0
    assert report.row_count == 3


def test_invalid_csv_reports_expected_issues() -> None:
    report = validate_file(EXAMPLES / "sample_invalid_focus.csv")
    assert report.passed() is False
    rules = {i.rule for i in report.issues}
    assert "missing_recommended_column" in rules
    assert "invalid_currency" in rules
    assert "invalid_charge_category" in rules
    assert "inverted_period" in rules
    assert "positive_credit_cost" in rules


def test_inspect_totals() -> None:
    summary = inspect_file(EXAMPLES / "sample_valid_focus.csv")
    assert summary["rows"] == 3
    assert summary["currencies"] == ["USD"]
    assert summary["total_billed_cost"] == 19.25
    assert summary["total_effective_cost"] == 16.75
    assert summary["effective_cost_by_provider"] == {"AWS": 8.75, "Google Cloud": 8.0}
    assert summary["effective_cost_by_service"] == {
        "Amazon S3": 8.75,
        "BigQuery": 10.0,
        "Compute Engine": -2.0,
    }


def test_strict_fails_on_warnings(tmp_path: Path) -> None:
    csv_file = tmp_path / "minimal.csv"
    csv_file.write_text(
        "BillingAccountId,BillingCurrency,BillingPeriodStart,BillingPeriodEnd,"
        "ChargePeriodStart,ChargePeriodEnd,ChargeCategory,BilledCost,EffectiveCost,"
        "ProviderName,ServiceName\n"
        "a1,USD,2026-11-01T00:00:00Z,2026-12-01T00:00:00Z,"
        "2026-11-01T00:00:00Z,2026-11-01T01:00:00Z,Usage,1.00,1.00,AWS,S3\n",
        encoding="utf-8",
    )
    assert main(["validate", str(csv_file)]) == 0
    assert main(["validate", str(csv_file), "--strict"]) == 1


def test_json_input_supported(tmp_path: Path) -> None:
    jf = tmp_path / "export.json"
    jf.write_text(
        json.dumps(
            [
                {
                    "BillingAccountId": "a1",
                    "BillingCurrency": "USD",
                    "BillingPeriodStart": "2026-11-01T00:00:00Z",
                    "BillingPeriodEnd": "2026-12-01T00:00:00Z",
                    "ChargePeriodStart": "2026-11-01T00:00:00Z",
                    "ChargePeriodEnd": "2026-11-01T01:00:00Z",
                    "ChargeCategory": "Usage",
                    "BilledCost": "3.50",
                    "EffectiveCost": "3.50",
                    "ProviderName": "Google Cloud",
                    "ServiceName": "Cloud Run",
                }
            ]
        ),
        encoding="utf-8",
    )
    report = validate_file(jf)
    assert report.passed() is True
    assert report.error_count == 0


def test_valid_ndjson_fixture_passes() -> None:
    report = validate_file(EXAMPLES / "sample_valid_focus.ndjson")
    assert report.passed() is True
    assert report.error_count == 0
    assert report.warning_count == 0
    assert report.row_count == 3


def test_ndjson_sparse_keys_and_blank_lines(tmp_path: Path) -> None:
    nf = tmp_path / "export.jsonl"
    row1 = {k: v for k, v in _base_row().items() if k != "Tags"}
    row2 = _base_row(Tags='{"team":"finops"}')
    nf.write_text(json.dumps(row1) + "\n\n" + json.dumps(row2) + "\n", encoding="utf-8")

    report = validate_file(nf)
    assert report.passed() is True
    assert "Tags" in report.columns
    assert report.warning_count == 0


def test_json_sparse_keys_across_rows(tmp_path: Path) -> None:
    jf = tmp_path / "sparse.json"
    row1 = {k: v for k, v in _base_row().items() if k != "RegionId"}
    row2 = _base_row(RegionId="us-central1")
    jf.write_text(json.dumps([row1, row2]), encoding="utf-8")

    report = validate_file(jf)
    assert report.passed() is True
    assert "RegionId" in report.columns
    assert report.warning_count == 0


def test_non_finite_and_invalid_decimals() -> None:
    rows = [
        _base_row(BilledCost="NaN", EffectiveCost="Infinity", ConsumedQuantity="abc"),
        _base_row(BilledCost="-Infinity", EffectiveCost=True),
    ]
    report = validate_rows(list(rows[0].keys()), rows)
    decimal_issues = [i for i in report.issues if i.rule == "invalid_decimal"]
    assert len(decimal_issues) == 5


def test_timestamp_parsing_and_mixed_timezone_awareness() -> None:
    rows = [
        _base_row(
            BillingPeriodStart="2026-11-01T00:00:00.123456789z",
            BillingPeriodEnd="2026-12-01T00:00:00+0000",
            ChargePeriodStart="2026-11-05T12:00:00.5Z",
            ChargePeriodEnd="2026-11-05T13:00:00+00:00",
        ),
        _base_row(
            ChargePeriodStart="2026-11-05T12:00:00Z",
            ChargePeriodEnd="2026-11-05T13:00:00",
        ),
        _base_row(
            BillingPeriodStart="not-a-date",
            BillingPeriodEnd="2026-12-01T00:00:00Z",
        ),
    ]
    report = validate_rows(list(rows[0].keys()), rows)
    rules_by_row = {(i.row, i.rule) for i in report.issues}
    assert not any(r == 1 for r, _ in rules_by_row)
    assert (2, "mixed_timezone_awareness") in rules_by_row
    assert (3, "invalid_timestamp") in rules_by_row


def test_charge_outside_billing_period_and_mixed_currencies_and_tags() -> None:
    rows = [
        _base_row(
            ChargePeriodStart="2026-10-31T23:00:00Z",
            ChargePeriodEnd="2026-11-01T01:00:00Z",
            Tags="not-json",
            BillingCurrency="USD",
        ),
        _base_row(
            Tags='["list","not","obj"]',
            BillingCurrency="EUR",
            ChargeCategory="Credit",
            BilledCost="0.00",
            EffectiveCost="1.50",
        ),
        _base_row(
            BillingAccountId="   ",
            ServiceName="",
        ),
    ]
    report = validate_rows(list(rows[0].keys()), rows)
    rules = {i.rule for i in report.issues}
    assert "charge_outside_billing_period" in rules
    assert "mixed_currencies" in rules
    assert "invalid_tags_json" in rules
    assert "positive_credit_cost" in rules
    assert "empty_required_value" in rules


def test_empty_csv_reports_missing_columns(tmp_path: Path) -> None:
    empty_csv = tmp_path / "empty.csv"
    empty_csv.write_text("", encoding="utf-8")
    report = validate_file(empty_csv)
    assert report.row_count == 0
    assert report.error_count == len(REQUIRED_COLUMNS)
    assert report.warning_count == len(RECOMMENDED_COLUMNS)


def test_utf8_bom_csv_supported(tmp_path: Path) -> None:
    bom_csv = tmp_path / "bom.csv"
    row = _base_row()
    header = ",".join(row.keys())
    values = ",".join(f'"{v}"' if "," in str(v) or '"' in str(v) else str(v) for v in row.values())
    bom_csv.write_text(
        "\ufeff" + header + "\n" + values.replace('{"env":"dev"}', '"{""env"":""dev""}"') + "\n",
        encoding="utf-8",
    )
    report = validate_file(bom_csv)
    assert report.passed() is True
    assert report.error_count == 0


def test_cli_json_and_github_formats_and_inspect(capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["validate", str(EXAMPLES / "sample_valid_focus.csv"), "--format", "json"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["row_count"] == 3
    assert payload["error_count"] == 0
    assert payload["warning_count"] == 0
    assert payload["issues"] == []

    code = main(["validate", str(EXAMPLES / "sample_invalid_focus.csv"), "--format", "github"])
    assert code == 1
    out = capsys.readouterr().out
    assert "::error " in out
    assert "::warning " in out
    assert "FAIL |" in out

    code = main(["inspect", str(EXAMPLES / "sample_valid_focus.csv"), "--format", "json"])
    assert code == 0
    insp = json.loads(capsys.readouterr().out)
    assert insp["currencies"] == ["USD"]
    assert insp["total_effective_cost"] == 16.75

    code = main(["inspect", str(EXAMPLES / "sample_valid_focus.csv")])
    assert code == 0
    text_out = capsys.readouterr().out
    assert "Currencies:          USD" in text_out
    assert "Total BilledCost:    19.2500" in text_out


def test_cli_handles_file_and_format_errors_gracefully(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["validate", str(tmp_path / "missing.csv")]) == 2
    assert "ERROR |" in capsys.readouterr().err

    bad_ext = tmp_path / "data.txt"
    bad_ext.write_text("hello", encoding="utf-8")
    assert main(["validate", str(bad_ext)]) == 2
    assert "Unsupported file format" in capsys.readouterr().err

    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not valid json", encoding="utf-8")
    assert main(["validate", str(bad_json)]) == 2
    assert "Invalid JSON" in capsys.readouterr().err

    non_array = tmp_path / "obj.json"
    non_array.write_text('{"a": 1}', encoding="utf-8")
    assert main(["validate", str(non_array)]) == 2
    assert "array of objects" in capsys.readouterr().err

    bad_ndjson = tmp_path / "bad.ndjson"
    bad_ndjson.write_text('{"a": 1}\n[1, 2, 3]\n', encoding="utf-8")
    assert main(["validate", str(bad_ndjson)]) == 2
    assert "line 2" in capsys.readouterr().err


def test_python_module_entrypoint_and_public_exports() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "focus_lint", "--version"],
        check=True,
        capture_output=True,
        text=True,
    )
    assert proc.stdout.strip() == f"focus-lint {__version__}"
    assert isinstance(
        ValidationReport(path="x", row_count=0, columns=[], issues=[Issue("WARN", "r", "m")]),
        ValidationReport,
    )
