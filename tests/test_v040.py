from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from focus_lint import (
    __version__,
    anomaly_report_to_sarif,
    detect_anomalies,
    detect_provider,
    normalize_file,
    validate_file,
    validation_report_to_sarif,
)
from focus_lint.cli import main

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


@pytest.mark.parametrize(
    ("fixture", "expected_provider"),
    [
        ("raw_gcp.csv", "gcp"),
        ("raw_aws.csv", "aws"),
        ("raw_azure.csv", "azure"),
    ],
)
def test_raw_provider_fixtures_normalize_and_validate_zero_errors(
    tmp_path: Path,
    fixture: str,
    expected_provider: str,
) -> None:
    out_csv = tmp_path / f"norm_{expected_provider}.csv"
    res = normalize_file(EXAMPLES / fixture, out_csv, provider="auto")
    assert res["provider"] == expected_provider
    assert res["rows_written"] == 3

    rep = validate_file(out_csv)
    assert rep.error_count == 0, [i.to_dict() for i in rep.issues]
    assert rep.row_count == 3


def test_normalizer_edge_cases_unicode_formula_and_effective_fallback(tmp_path: Path) -> None:
    raw = tmp_path / "edge_gcp.csv"
    out = tmp_path / "out.csv"
    raw.write_text(
        "billing_account_id,invoice.month,usage_start_time,usage_end_time,"
        "service.description,project.id,location.region,resource.name,"
        "cost_type,currency,cost,usage.amount,usage.unit,labels\n"
        "=cmd|acct,202611,2026-11-10T00:00:00Z,2026-11-10T01:00:00Z,"
        'BigQuery,proj-日本語,us-central1,+res-1,regular,eur,42.50,10,TB,"env=prod,owner=東京"\n',
        encoding="utf-8",
    )
    normalize_file(raw, out, provider="auto")
    with out.open("r", encoding="utf-8", newline="") as fh:
        row = next(csv.DictReader(fh))
    assert row["BillingAccountId"].startswith("'=")
    assert row["ResourceId"].startswith("'+")
    assert row["BillingCurrency"] == "EUR"
    assert row["EffectiveCost"] == "42.5"
    assert "proj-日本語" in row["SubAccountId"]
    assert json.loads(row["Tags"])["owner"] == "東京"
    assert validate_file(out).error_count == 0


def test_normalizer_errors_exit_code_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    empty = tmp_path / "empty.csv"
    empty.write_text("", encoding="utf-8")
    assert main(["normalize", str(empty), "--output", str(tmp_path / "o1.csv")]) == 2
    assert "ERROR |" in capsys.readouterr().err

    unknown = tmp_path / "unknown.csv"
    unknown.write_text("foo,bar,baz\n1,2,3\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Unable to auto-detect"):
        detect_provider(["foo", "bar", "baz"])
    assert main(["normalize", str(unknown), "--output", str(tmp_path / "o2.csv")]) == 2
    assert "ERROR |" in capsys.readouterr().err


def test_sarif_v210_schema_for_validate_and_anomalies(capsys: pytest.CaptureFixture[str]) -> None:
    val_rep = validate_file(EXAMPLES / "sample_invalid_focus.csv")
    sarif_val = validation_report_to_sarif(val_rep, __version__)
    assert sarif_val["version"] == "2.1.0"
    assert "sarif-2.1.0.json" in sarif_val["$schema"]
    driver = sarif_val["runs"][0]["tool"]["driver"]
    rule_ids = {r["id"] for r in driver["rules"]}
    results = sarif_val["runs"][0]["results"]
    assert results
    for res in results:
        assert res["ruleId"] in rule_ids
        assert res["locations"][0]["physicalLocation"]["region"]["startLine"] >= 1
    assert any(
        r["locations"][0]["physicalLocation"]["region"]["startLine"] == 2
        for r in results
        if r["ruleId"] == "invalid_currency"
    )

    anom_rep = detect_anomalies(EXAMPLES / "sample_enterprise_45d.csv")
    sarif_anom = anomaly_report_to_sarif(anom_rep, __version__)
    assert sarif_anom["version"] == "2.1.0"
    anom_rule_ids = {r["id"] for r in sarif_anom["runs"][0]["tool"]["driver"]["rules"]}
    for res in sarif_anom["runs"][0]["results"]:
        assert res["ruleId"] in anom_rule_ids

    assert main(["validate", str(EXAMPLES / "sample_valid_focus.csv"), "--format", "sarif"]) == 0
    assert json.loads(capsys.readouterr().out)["version"] == "2.1.0"

    assert (
        main(["anomalies", str(EXAMPLES / "sample_enterprise_45d.csv"), "--format", "sarif"]) == 0
    )
    assert json.loads(capsys.readouterr().out)["version"] == "2.1.0"
