"""Tests for v0.4.0 FX conversion, --max-issues cap (FL-01), and single-pass dashboard (FL-05)."""

from __future__ import annotations

import io
import json
import re
import tracemalloc
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest

from focus_lint import (
    DEFAULT_MAX_ISSUES,
    FxRates,
    __version__,
    build_dashboard_html,
    check_tag_coverage,
    convert_amount,
    detect_anomalies,
    diff_exports,
    fetch_live_rates,
    forecast_spend,
    inspect_file,
    load_fx_rates,
    resolve_fx,
    save_fx_rates,
    validate_file,
    validation_report_to_sarif,
)
from focus_lint.cli import main
from focus_lint.validator import _parse_decimal

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = REPO_ROOT / "examples"
SAMPLE_FX = EXAMPLES / "sample_fx_rates.json"

FOCUS_HEADER = (
    "BillingAccountId,BillingCurrency,BillingPeriodStart,BillingPeriodEnd,"
    "ChargePeriodStart,ChargePeriodEnd,ChargeCategory,BilledCost,EffectiveCost,"
    "ProviderName,ServiceName,ServiceCategory,RegionId,ResourceId,SubAccountId,"
    "PricingCategory,ConsumedQuantity,ConsumedUnit,Tags\n"
)


def _write_mixed_currency_csv(path: Path) -> Path:
    rows = [
        # 100 USD + 92 EUR (= 100 USD in sample_fx_rates.json) + 8450 INR (= 100 USD)
        'acct-1,USD,2026-12-01T00:00:00Z,2026-12-31T23:59:59Z,2026-12-01T00:00:00Z,2026-12-01T23:59:59Z,Usage,120.00,100.00,GCP,Compute,Compute,us-central1,vm-1,p1,On-Demand,10,Hours,"{""env"":""prod"",""team"":""core""}"',
        'acct-1,EUR,2026-12-01T00:00:00Z,2026-12-31T23:59:59Z,2026-12-02T00:00:00Z,2026-12-02T23:59:59Z,Usage,92.00,92.00,AWS,EC2,Compute,eu-west-1,i-1,a1,On-Demand,5,Hours,"{""env"":""prod""}"',
        'acct-1,INR,2026-12-01T00:00:00Z,2026-12-31T23:59:59Z,2026-12-03T00:00:00Z,2026-12-03T23:59:59Z,Usage,8450.00,8450.00,Azure,VMs,Compute,centralindia,vm-az,s1,On-Demand,8,Hours,"{""env"":""prod"",""team"":""ml""}"',
    ]
    path.write_text(FOCUS_HEADER + "\n".join(rows) + "\n", encoding="utf-8")
    return path


class _FakeResp(io.BytesIO):
    def __enter__(self) -> _FakeResp:
        return self

    def __exit__(self, *args: object) -> bool:
        self.close()
        return False


def test_version_is_040() -> None:
    assert __version__ == "0.4.0"


def test_decimal_rejects_snan_nan_inf_and_bool() -> None:
    for bad in ("NaN", "sNaN", "-sNaN", "Infinity", "-Infinity", "inf", True, False, ""):
        assert _parse_decimal(bad) is None
    assert _parse_decimal("42.50") == Decimal("42.50")


def test_fx_cross_rate_decimal_precision() -> None:
    fx = load_fx_rates(SAMPLE_FX)
    amt_usd, ok = fx.convert(Decimal(92), "EUR", "USD")
    assert ok and amt_usd == Decimal(100)

    amt_inr, ok = fx.convert(Decimal(92), "EUR", "INR")
    assert ok and amt_inr == Decimal(8450)

    amt_jpy, ok = fx.convert(Decimal(100), "USD", "JPY")
    assert ok and amt_jpy == Decimal(15200)

    raw, ok = convert_amount(Decimal(50), "XYZ", "USD", fx)
    assert not ok and raw == Decimal(50)


def test_fx_rejects_invalid_rates() -> None:
    with pytest.raises(ValueError):
        FxRates(base="USD", rates={"EUR": "NaN"}, date="2026-12-30")
    with pytest.raises(ValueError):
        FxRates(base="USD", rates={"EUR": -1}, date="2026-12-30")
    with pytest.raises(ValueError):
        FxRates(base="US", rates={"EUR": 0.9}, date="2026-12-30")
    with pytest.raises(ValueError):
        resolve_fx(base_currency="USD", fx_live=True, fx_rates_path=SAMPLE_FX)


def test_fx_live_fetch_fallback_and_cache(tmp_path: Path) -> None:
    primary_payload = json.dumps(
        {
            "result": "success",
            "time_last_update_utc": "Wed, 30 Dec 2026 00:00:00 +0000",
            "rates": {"USD": 1, "INR": 85.0, "EUR": 0.91},
        }
    ).encode("utf-8")

    with patch("urllib.request.urlopen", return_value=_FakeResp(primary_payload)) as m_open:
        fx = fetch_live_rates(base="USD", cache_dir=tmp_path)
        assert fx.source == "live"
        assert fx.provider == "open.er-api.com"
        assert fx.rates["INR"] == Decimal("85.0")
        assert fx.date == "2026-12-30"
        assert m_open.call_count == 1

    # Second call hits TTL cache without touching network
    with patch("urllib.request.urlopen", side_effect=AssertionError("should use cache")):
        cached = fetch_live_rates(base="USD", cache_dir=tmp_path)
        assert cached.source == "cache"
        assert cached.rates["EUR"] == Decimal("0.91")

    # Fallback to frankfurter.app when primary fails
    fallback_payload = json.dumps(
        {"base": "EUR", "date": "2026-12-30", "rates": {"USD": 1.1, "INR": 93.5}}
    ).encode("utf-8")

    def _side_effect(req, timeout=10):
        if "open.er-api.com" in req.full_url:
            raise OSError("primary down")
        return _FakeResp(fallback_payload)

    with patch("urllib.request.urlopen", side_effect=_side_effect):
        fb = fetch_live_rates(base="EUR", use_cache=False, cache_dir=tmp_path)
        assert fb.source == "live"
        assert fb.provider == "frankfurter.app"
        assert fb.rates["INR"] == Decimal("93.5")

    saved = save_fx_rates(fb, tmp_path / "saved_fx.json")
    loaded = load_fx_rates(saved)
    assert loaded.base == "EUR"
    assert loaded.rates["USD"] == Decimal("1.1")


def test_mixed_currency_inspect_governance_and_anomalies(tmp_path: Path) -> None:
    mixed = _write_mixed_currency_csv(tmp_path / "mixed.csv")
    fx = load_fx_rates(SAMPLE_FX)

    insp = inspect_file(mixed, base_currency="USD", fx=fx)
    assert insp["base_currency"] == "USD"
    assert insp["total_effective_cost"] == pytest.approx(300.0, abs=0.01)
    assert insp["fx_unconverted_currencies"] == []

    fc = forecast_spend(mixed, budget_usd=3500.0, base_currency="USD", fx=fx)
    assert fc["base_currency"] == "USD"
    assert fc["total_spend"] == pytest.approx(300.0, abs=0.01)
    assert fc["daily_average"] == pytest.approx(100.0, abs=0.01)
    assert fc["projected_30d"] == pytest.approx(3000.0, abs=0.01)
    assert fc["passed"] is True

    df = diff_exports(mixed, mixed, base_currency="INR", fx=fx)
    assert df["base_currency"] == "INR"
    assert df["baseline_total"] == pytest.approx(25350.0, abs=0.1)
    assert df["net_delta_usd"] == pytest.approx(0.0, abs=0.01)

    tg = check_tag_coverage(
        mixed, required_tags=("env", "team"), min_coverage_pct=60.0, base_currency="USD", fx=fx
    )
    assert tg["base_currency"] == "USD"
    assert tg["total_spend"] == pytest.approx(300.0, abs=0.01)
    assert tg["tagged_spend"] == pytest.approx(200.0, abs=0.01)
    assert tg["spend_coverage_pct"] == pytest.approx(66.67, abs=0.05)
    assert tg["passed"] is True

    anom = detect_anomalies(mixed, base_currency="USD", fx=fx)
    assert anom.base_currency == "USD"
    assert not any("without FX conversion" in w for w in anom.warnings)
    # Azure new entity on 2026-12-03 converted from 8450 INR -> 100 USD
    assert len(anom.anomalies) == 1
    assert anom.anomalies[0].actual_cost == pytest.approx(100.0, abs=0.01)


def test_cli_fx_and_bad_fx_file_exit_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    bad_fx = tmp_path / "bad_fx.json"
    bad_fx.write_text("{not valid json", encoding="utf-8")
    assert (
        main(["inspect", str(EXAMPLES / "sample_valid_focus.csv"), "--fx-rates", str(bad_fx)]) == 2
    )
    assert "ERROR |" in capsys.readouterr().err

    mixed = _write_mixed_currency_csv(tmp_path / "mixed.csv")
    rc = main(
        [
            "inspect",
            str(mixed),
            "--base-currency",
            "INR",
            "--fx-rates",
            str(SAMPLE_FX),
            "--format",
            "json",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["base_currency"] == "INR"
    assert payload["total_effective_cost"] == pytest.approx(25350.0, abs=0.1)

    payload_bytes = json.dumps({"result": "success", "rates": {"USD": 1, "INR": 84.5}}).encode(
        "utf-8"
    )
    with patch("urllib.request.urlopen", return_value=_FakeResp(payload_bytes)):
        out_fx = tmp_path / "live_fx.json"
        rc_fx = main(["fx", "--base", "USD", "--no-cache", "--output", str(out_fx)])
        assert rc_fx == 0
        assert out_fx.is_file()
        assert "FX | base=USD" in capsys.readouterr().out


def test_fl01_max_issues_caps_memory_and_reports_totals(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    noisy = tmp_path / "noisy.csv"
    bad_row = (
        "acct-1,usd,2026-12-01T00:00:00Z,2026-12-31T23:59:59Z,"
        "2026-12-01T00:00:00Z,2026-12-01T23:59:59Z,Usage,10.00,10.00,"
        "GCP,Compute,Compute,us-central1,vm-1,p1,On-Demand,1,Hours,{}\n"
    )
    with noisy.open("w", encoding="utf-8") as fh:
        fh.write(FOCUS_HEADER)
        for _ in range(5000):
            fh.write(bad_row)

    tracemalloc.start()
    rep = validate_file(noisy, max_issues=DEFAULT_MAX_ISSUES)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    assert len(rep.issues) == DEFAULT_MAX_ISSUES
    assert rep.error_count == 5000
    assert rep.truncated_issues == 4500
    assert peak < 2 * 1024 * 1024  # < 2 MB peak RAM on 5k noisy rows

    sarif = validation_report_to_sarif(rep, __version__)
    rule_ids = {r["id"] for r in sarif["runs"][0]["tool"]["driver"]["rules"]}
    assert "issues_truncated" in rule_ids
    for res in sarif["runs"][0]["results"]:
        assert res["ruleId"] in rule_ids

    rc_full = main(["validate", str(noisy), "--max-issues", "0", "--format", "json"])
    assert rc_full == 1
    full_data = json.loads(capsys.readouterr().out)
    assert full_data["truncated_issues"] == 0
    assert len(full_data["issues"]) == 5000

    assert main(["validate", str(noisy), "--max-issues", "-1"]) == 2


def test_fl05_single_pass_dashboard_matches_anomalies_and_embeds_fx() -> None:
    fx = load_fx_rates(SAMPLE_FX)
    sample = EXAMPLES / "sample_enterprise_45d.csv"
    policy = EXAMPLES / "sample_policy.json"

    anom_direct = detect_anomalies(sample, policy_path=policy, base_currency="USD", fx=fx)
    html = build_dashboard_html(sample, policy_path=policy, base_currency="USD", fx=fx)

    assert len(html.encode("utf-8")) < 95 * 1024
    assert "default-src 'none'" in html
    assert 'id="currSel"' in html
    assert "Intl.NumberFormat" in html
    assert not re.search(r"https?://", html)

    m = re.search(r'<script id="rawData" type="application/json">(.*?)</script>', html)
    assert m is not None
    data = json.loads(m.group(1))
    assert data["version"] == "0.4.0"
    assert data["base_currency"] == "USD"
    assert data["fx"]["source"] == "synthetic-fixture"
    assert len(data["fx"]["rates"]) == len(fx.rates)
    assert data["suppressed_count"] == anom_direct.suppressed_count
    assert len(data["anomalies"]) == len(anom_direct.anomalies)
    assert [a["date"] for a in data["anomalies"]] == [a.date for a in anom_direct.anomalies]
    assert [a["delta_usd"] for a in data["anomalies"]] == [
        round(a.delta_usd, 4) for a in anom_direct.anomalies
    ]
