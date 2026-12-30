from __future__ import annotations

import json
from pathlib import Path

import pytest

from focus_lint import (
    check_tag_coverage,
    diff_exports,
    forecast_spend,
    init_config,
    iter_rows,
    load_config,
    sanitize_cell,
    validate_file,
)
from focus_lint.cli import main

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


def test_iter_rows_streams_csv_and_ndjson() -> None:
    csv_rows = list(iter_rows(EXAMPLES / "sample_valid_focus.csv"))
    ndjson_rows = list(iter_rows(EXAMPLES / "sample_valid_focus.ndjson"))
    assert len(csv_rows) == 3
    assert len(ndjson_rows) == 3
    assert csv_rows[0]["ServiceName"] == "BigQuery"


def test_sanitize_cell_neutralizes_formula_prefixes() -> None:
    for prefix in ("=", "+", "-", "@", "\t", "\r"):
        raw = f"{prefix}CMD|' /C calc'!A0"
        assert sanitize_cell(raw) == "'" + raw
    assert sanitize_cell("BigQuery") == "BigQuery"
    assert sanitize_cell(None) == ""


def test_invalid_cost_rows_tracked_explicitly(tmp_path: Path) -> None:
    bad = tmp_path / "bad_costs.csv"
    bad.write_text(
        "BillingAccountId,BillingCurrency,BillingPeriodStart,BillingPeriodEnd,"
        "ChargePeriodStart,ChargePeriodEnd,ChargeCategory,BilledCost,EffectiveCost,"
        "ProviderName,ServiceName\n"
        "a1,USD,2026-11-01T00:00:00Z,2026-12-01T00:00:00Z,"
        "2026-11-01T00:00:00Z,2026-11-01T01:00:00Z,Usage,NaN,10.00,AWS,S3\n"
        "a1,USD,2026-11-01T00:00:00Z,2026-12-01T00:00:00Z,"
        "2026-11-02T00:00:00Z,2026-11-02T01:00:00Z,Usage,5.00,oops,AWS,S3\n"
        "a1,USD,2026-11-01T00:00:00Z,2026-12-01T00:00:00Z,"
        "2026-11-03T00:00:00Z,2026-11-03T01:00:00Z,Usage,5.00,5.00,AWS,S3\n",
        encoding="utf-8",
    )
    rep = validate_file(bad)
    assert rep.invalid_cost_rows == 2
    assert rep.to_dict()["invalid_cost_rows"] == 2


def test_init_and_config_autodiscovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for tier in ("individual", "smb", "enterprise"):
        out = init_config(tier=tier, output_path=tmp_path / f"{tier}.json")
        data = json.loads(out.read_text(encoding="utf-8"))
        assert data["tier"] == tier

    cfg_path = tmp_path / ".focus-lint.json"
    init_config(tier="enterprise", output_path=cfg_path)
    sub = tmp_path / "nested" / "dir"
    sub.mkdir(parents=True)
    monkeypatch.chdir(sub)
    loaded = load_config()
    assert loaded["tier"] == "enterprise"
    assert loaded["strict"] is True

    with pytest.raises(FileExistsError):
        init_config(tier="smb", output_path=cfg_path)


def test_forecast_budget_pass_and_fail(capsys: pytest.CaptureFixture[str]) -> None:
    ok = forecast_spend(EXAMPLES / "sample_enterprise_45d.csv", budget_usd=50000.0)
    assert ok["passed"] is True
    assert ok["budget_status"] == "within_budget"
    assert ok["projected_30d"] > 0

    over = forecast_spend(EXAMPLES / "sample_enterprise_45d.csv", budget_usd=100.0)
    assert over["passed"] is False
    assert over["budget_status"] == "over_budget"

    rc = main(["forecast", str(EXAMPLES / "sample_enterprise_45d.csv"), "--budget-usd", "100"])
    assert rc == 1
    assert "FAIL | FORECAST |" in capsys.readouterr().out


def test_diff_exports_and_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base = tmp_path / "base.csv"
    curr = tmp_path / "curr.csv"
    hdr = (
        "BillingAccountId,BillingCurrency,BillingPeriodStart,BillingPeriodEnd,"
        "ChargePeriodStart,ChargePeriodEnd,ChargeCategory,BilledCost,EffectiveCost,"
        "ProviderName,ServiceName\n"
    )
    base.write_text(
        hdr + "a1,USD,2026-11-01T00:00:00Z,2026-12-01T00:00:00Z,"
        "2026-11-01T00:00:00Z,2026-11-01T01:00:00Z,Usage,100,100,AWS,Amazon S3\n",
        encoding="utf-8",
    )
    curr.write_text(
        hdr + "a1,USD,2026-11-01T00:00:00Z,2026-12-01T00:00:00Z,"
        "2026-11-01T00:00:00Z,2026-11-01T01:00:00Z,Usage,250,250,AWS,Amazon S3\n",
        encoding="utf-8",
    )
    res = diff_exports(base, curr, min_delta_usd=50.0)
    assert res["net_delta_usd"] == 150.0
    assert res["by_provider"][0]["provider"] == "AWS"

    assert main(["diff", str(base), str(curr), "--format", "json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["net_delta_usd"] == 150.0


def test_tag_coverage_and_exit_codes(capsys: pytest.CaptureFixture[str]) -> None:
    cov = check_tag_coverage(
        EXAMPLES / "sample_valid_focus.csv",
        required_tags=("env", "team"),
        min_coverage_pct=80.0,
    )
    assert cov["passed"] is False
    assert cov["per_tag"]["env"]["row_coverage_pct"] > 0

    rc = main(
        [
            "tags",
            str(EXAMPLES / "sample_valid_focus.csv"),
            "--required",
            "env,team",
            "--min-coverage-pct",
            "80",
        ]
    )
    assert rc == 1
    assert "FAIL | TAGS |" in capsys.readouterr().out


def test_github_annotations_and_clean_exit_code_2(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["validate", str(EXAMPLES / "sample_invalid_focus.csv"), "--format", "github"]) == 1
    assert "::error " in capsys.readouterr().out

    assert (
        main(["anomalies", str(EXAMPLES / "sample_enterprise_45d.csv"), "--format", "github"]) == 0
    )
    assert "::error " in capsys.readouterr().out

    assert main(["forecast", str(tmp_path / "missing.csv")]) == 2
    assert "ERROR |" in capsys.readouterr().err

    with pytest.raises(SystemExit) as exc:
        main(["init", "--tier", "invalid"])
    assert exc.value.code == 2
