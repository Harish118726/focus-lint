from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from focus_lint import (
    build_dashboard_html,
    detect_anomalies,
    format_discord_payload,
    format_slack_payload,
    write_dashboard,
)
from focus_lint.cli import main
from focus_lint.dashboard import CSP_CONTENT, _safe_json

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


def test_slack_and_discord_webhook_payloads(capsys: pytest.CaptureFixture[str]) -> None:
    report = detect_anomalies(EXAMPLES / "sample_enterprise_45d.csv")
    slack = format_slack_payload(report)
    assert slack["blocks"][0]["type"] == "header"
    assert len(slack["blocks"]) <= 50
    assert "BigQuery" in json.dumps(slack)

    discord = format_discord_payload(report)
    embed = discord["embeds"][0]
    assert isinstance(embed["color"], int)
    assert len(embed["fields"]) == 3
    assert "timestamp" in embed

    assert (
        main(["anomalies", str(EXAMPLES / "sample_enterprise_45d.csv"), "--format", "slack"]) == 0
    )
    assert "blocks" in json.loads(capsys.readouterr().out)

    assert (
        main(["anomalies", str(EXAMPLES / "sample_enterprise_45d.csv"), "--format", "discord"]) == 0
    )
    assert "embeds" in json.loads(capsys.readouterr().out)


def test_dashboard_csp_airgap_and_xss_safety(tmp_path: Path) -> None:
    escaped = _safe_json({"evil": "</script><img src=x onerror=alert(1)>&test"})
    assert "</script>" not in escaped
    assert "\\u003c" in escaped
    assert "\\u003e" in escaped
    assert "\\u0026" in escaped

    evil_csv = tmp_path / "evil.csv"
    evil_csv.write_text(
        "BillingAccountId,BillingCurrency,BillingPeriodStart,BillingPeriodEnd,"
        "ChargePeriodStart,ChargePeriodEnd,ChargeCategory,BilledCost,EffectiveCost,"
        "ProviderName,ServiceName,ResourceId,Tags\n"
        "a1,USD,2026-11-01T00:00:00Z,2026-12-01T00:00:00Z,"
        "2026-11-01T00:00:00Z,2026-11-01T23:59:59Z,Usage,100.00,100.00,"
        'AWS,"</script><script>alert(1)</script>","<img src=x onerror=alert(1)>",""\n',
        encoding="utf-8",
    )
    html = build_dashboard_html(evil_csv)
    assert f'content="{CSP_CONTENT}"' in html
    assert not re.search(r"https?://", html)
    raw_block = re.search(
        r'<script id="rawData" type="application/json">(.*?)</script>',
        html,
        re.DOTALL,
    )
    assert raw_block is not None
    blob = raw_block.group(1)
    assert "</script>" not in blob
    assert "<img" not in blob

    out_path = write_dashboard(EXAMPLES / "sample_enterprise_45d.csv", tmp_path / "dash.html")
    assert out_path.exists()
