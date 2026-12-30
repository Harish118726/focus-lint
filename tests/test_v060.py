from __future__ import annotations

import json
import re
from pathlib import Path

from focus_lint import build_dashboard_html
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

    # All required sections, tabs, charts, simulator, exports, dropzone, and print CSS
    for marker in (
        "kpiGrid",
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
    assert data["version"] == "0.3.0"
    assert data["suppressed_count"] == 1
    assert data["budget_usd"] == 25000.0


def test_dashboard_edge_cases(tmp_path: Path) -> None:
    hdr = (
        "BillingAccountId,BillingCurrency,BillingPeriodStart,BillingPeriodEnd,"
        "ChargePeriodStart,ChargePeriodEnd,ChargeCategory,BilledCost,EffectiveCost,"
        "ProviderName,ServiceName\n"
    )
    # 0-row CSV
    empty = tmp_path / "empty.csv"
    empty.write_text(hdr, encoding="utf-8")
    assert len(build_dashboard_html(empty).encode("utf-8")) < 95 * 1024

    # 1-row CSV without Tags or ConsumedQuantity + formula payload
    one = tmp_path / "one.csv"
    one.write_text(
        hdr + "a1,USD,2026-11-01T00:00:00Z,2026-12-01T00:00:00Z,"
        '2026-11-01T00:00:00Z,2026-11-01T23:59:59Z,Usage,50.00,50.00,AWS,=HYPERLINK("x")\n',
        encoding="utf-8",
    )
    one_html = build_dashboard_html(one)
    assert len(one_html.encode("utf-8")) < 95 * 1024

    # All-credit negative day + extreme outlier spike
    neg = tmp_path / "neg.csv"
    neg.write_text(
        hdr + "a1,USD,2026-11-01T00:00:00Z,2026-12-01T00:00:00Z,"
        "2026-11-01T00:00:00Z,2026-11-01T23:59:59Z,Credit,-500.00,-500.00,AWS,EC2\n"
        "a1,USD,2026-11-01T00:00:00Z,2026-12-01T00:00:00Z,"
        "2026-11-02T00:00:00Z,2026-11-02T23:59:59Z,Usage,10.00,10.00,AWS,EC2\n"
        "a1,USD,2026-11-01T00:00:00Z,2026-12-01T00:00:00Z,"
        "2026-11-03T00:00:00Z,2026-11-03T23:59:59Z,Usage,10.00,10.00,AWS,EC2\n"
        "a1,USD,2026-11-01T00:00:00Z,2026-12-01T00:00:00Z,"
        "2026-11-04T00:00:00Z,2026-11-04T23:59:59Z,Usage,10.00,10.00,AWS,EC2\n"
        "a1,USD,2026-11-01T00:00:00Z,2026-12-01T00:00:00Z,"
        "2026-11-05T00:00:00Z,2026-11-05T23:59:59Z,Usage,10.00,10.00,AWS,EC2\n"
        "a1,USD,2026-11-01T00:00:00Z,2026-12-01T00:00:00Z,"
        "2026-11-06T00:00:00Z,2026-11-06T23:59:59Z,Usage,99999.00,99999.00,AWS,EC2\n",
        encoding="utf-8",
    )
    neg_html = build_dashboard_html(neg)
    assert len(neg_html.encode("utf-8")) < 95 * 1024
    assert "99999" in neg_html
