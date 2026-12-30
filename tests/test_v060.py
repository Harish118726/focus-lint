from __future__ import annotations

import csv
import json
import re
from datetime import date, timedelta
from pathlib import Path

import pytest

from focus_lint import build_dashboard_html, detect_anomalies
from focus_lint.cli import main

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


def test_dashboard_flagship_markers_size_and_airgap(tmp_path: Path) -> None:
    out_html = tmp_path / "focus-dashboard.html"
    rc = main(
        [
            "dashboard",
            str(EXAMPLES / "sample_enterprise_45d.csv"),
            "--policy",
            str(EXAMPLES / "sample_policy.json"),
            "--budget-usd",
            "25000",
            "--required-tags",
            "env,team",
            "--output",
            str(out_html),
        ]
    )
    assert rc == 0
    html = out_html.read_text(encoding="utf-8")
    size_bytes = len(html.encode("utf-8"))
    assert size_bytes < 95 * 1024, f"Dashboard exceeded 95 KB: {size_bytes} bytes"

    # Strict CSP and zero external URLs
    assert "default-src 'none'" in html
    assert "img-src data:" in html
    assert not re.search(r"https?://", html)

    for marker in (
        "heroCard",
        "subKpis",
        "budgetGaugeCard",
        "tagGaugeCard",
        "hygieneGaugeCard",
        "impactCard",
        "trendChart",
        "donutChart",
        "heatmap",
        "waterfallChart",
        "paretoChart",
        "scatterChart",
        "simBudget",
        "simDisc",
        "dropzone",
        "viewExec",
        "viewEng",
        "themeBtn",
        "dlCsvBtn",
        "cpMdBtn",
        "cpJsonBtn",
        "@media print",
        "Drivers &amp; Variance",
        "Anomaly Triage",
        "Hygiene &amp; Governance",
    ):
        assert marker in html, f"Missing marker: {marker}"

    raw_match = re.search(
        r'<script id="rawData" type="application/json">(.*?)</script>',
        html,
        re.DOTALL,
    )
    assert raw_match is not None
    data = json.loads(raw_match.group(1))
    from focus_lint import __version__

    assert data["version"] == __version__
    assert data["suppressed_count"] == 1
    assert data["budget_usd"] == 25000.0
    # Cube rows store [date_i, prov_i, svc_i, is_usage, eff, billed]
    assert len(data["cube"][0]) == 6
    usage_eff = sum(r[4] for r in data["cube"] if r[3] == 1)
    usage_billed = sum(r[5] for r in data["cube"] if r[3] == 1)
    assert abs(usage_eff - usage_billed) < 0.01


def test_dashboard_edge_cases_and_1mb_truncation(tmp_path: Path) -> None:
    hdr = (
        "BillingAccountId,BillingCurrency,BillingPeriodStart,BillingPeriodEnd,"
        "ChargePeriodStart,ChargePeriodEnd,ChargeCategory,BilledCost,EffectiveCost,"
        "ProviderName,ServiceName,ResourceId\n"
    )
    # 0-row CSV
    empty = tmp_path / "empty.csv"
    empty.write_text(hdr, encoding="utf-8")
    assert len(build_dashboard_html(empty).encode("utf-8")) < 95 * 1024

    # 1-row CSV without Tags or ConsumedQuantity + formula payload
    one = tmp_path / "one.csv"
    one.write_text(
        hdr + "a1,USD,2026-11-01T00:00:00Z,2026-12-01T00:00:00Z,"
        '2026-11-01T00:00:00Z,2026-11-01T23:59:59Z,Usage,50.00,50.00,AWS,=HYPERLINK("x"),r1\n',
        encoding="utf-8",
    )
    assert len(build_dashboard_html(one).encode("utf-8")) < 95 * 1024

    # Giant 1 MB ResourceId cell must be truncated so HTML stays < 95 KB
    csv.field_size_limit(2 * 1024 * 1024)
    big = tmp_path / "big.csv"
    with big.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(hdr.strip().split(","))
        w.writerow(
            [
                "a1",
                "USD",
                "2026-11-01T00:00:00Z",
                "2026-12-01T00:00:00Z",
                "2026-11-01T00:00:00Z",
                "2026-11-01T23:59:59Z",
                "Usage",
                "100.00",
                "100.00",
                "AWS",
                "S3",
                "X" * (1024 * 1024),
            ]
        )
    big_html = build_dashboard_html(big)
    assert len(big_html.encode("utf-8")) < 95 * 1024

    # High-cardinality 365 days x 500 services must stay strictly < 95 KB
    hc = tmp_path / "high_card.csv"
    start = date(2026, 1, 1)
    with hc.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(hdr.strip().split(","))
        for i in range(10000):
            d = start + timedelta(days=i % 365)
            svc_i = (i // 365) % 500
            w.writerow(
                [
                    "a1",
                    "USD",
                    "2026-01-01T00:00:00Z",
                    "2026-12-31T23:59:59Z",
                    f"{d.isoformat()}T00:00:00Z",
                    f"{d.isoformat()}T23:59:59Z",
                    "Usage",
                    "10.00",
                    "10.00",
                    f"Cloud-{svc_i % 3}",
                    f"Service-{svc_i:03d}",
                    f"res-{svc_i:03d}",
                ]
            )
    hc_html = build_dashboard_html(hc)
    assert len(hc_html.encode("utf-8")) < 95 * 1024


def test_infinity_policy_rejected(tmp_path: Path) -> None:
    pol = tmp_path / "inf.json"
    pol.write_text('{"threshold": Infinity}', encoding="utf-8")
    with pytest.raises(ValueError, match="finite"):
        detect_anomalies(EXAMPLES / "sample_enterprise_45d.csv", policy_path=pol)


def test_zero_arg_cli_outputs_dashboard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    rc = main([])
    assert rc == 0
    out = tmp_path / "focus-dashboard.html"
    assert out.is_file()
    assert out.stat().st_size < 95 * 1024
    stdout = capsys.readouterr().out
    assert "DASHBOARD | wrote" in stdout
    assert "focus-dashboard.html" in stdout
