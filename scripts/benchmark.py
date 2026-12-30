"""Live benchmark measuring runtime and peak memory (tracemalloc) for focus-lint v0.3.0.

Usage:
    python3 scripts/benchmark.py
    python3 scripts/benchmark.py --sizes 1000,10000,100000
"""

from __future__ import annotations

import argparse
import csv
import json
import tempfile
import time
import tracemalloc
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from focus_lint import __version__
from focus_lint.anomalies import detect_anomalies
from focus_lint.dashboard import build_dashboard_html
from focus_lint.normalizer import normalize_file
from focus_lint.sarif import validation_report_to_sarif
from focus_lint.validator import inspect_file, validate_file

FOCUS_HEADER = [
    "BillingAccountId",
    "BillingCurrency",
    "BillingPeriodStart",
    "BillingPeriodEnd",
    "ChargePeriodStart",
    "ChargePeriodEnd",
    "ChargeCategory",
    "BilledCost",
    "EffectiveCost",
    "ProviderName",
    "ServiceName",
    "ServiceCategory",
    "RegionId",
    "ResourceId",
    "SubAccountId",
    "PricingCategory",
    "ConsumedQuantity",
    "ConsumedUnit",
    "Tags",
]

GCP_HEADER = [
    "billing_account_id",
    "invoice.month",
    "usage_start_time",
    "usage_end_time",
    "service.description",
    "service.category",
    "project.id",
    "location.region",
    "resource.name",
    "cost_type",
    "currency",
    "cost",
    "credits.amount",
    "usage.amount",
    "usage.unit",
    "labels",
]


def _write_focus_csv(path: Path, row_count: int) -> None:
    start = date(2026, 11, 1)
    services = [
        ("Google Cloud", "BigQuery", "Analytics", "us-central1", "TB", 100.0, 20.0),
        ("Google Cloud", "Compute Engine", "Compute", "asia-south1", "vCPU-Hours", 200.0, 100.0),
        ("AWS", "Amazon S3", "Storage", "us-east-1", "GB-Month", 85.0, 4000.0),
        ("AWS", "Amazon RDS", "Database", "eu-west-1", "Hours", 140.0, 24.0),
        ("Microsoft Azure", "AKS", "Compute", "eastus", "vCPU-Hours", 160.0, 80.0),
    ]
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(FOCUS_HEADER)
        for i in range(row_count):
            day = i % 45
            svc_i = (i // 45) % len(services)
            acct = i // (45 * len(services))
            prov, svc, cat, reg, unit, cost, qty = services[svc_i]
            d = start + timedelta(days=day)
            if day == 44 and svc_i == 0 and acct == 0:
                cost *= 4.5
                qty *= 4.5
            w.writerow(
                [
                    f"acct-{acct:04d}",
                    "USD",
                    "2026-11-01T00:00:00Z",
                    "2026-12-31T23:59:59Z",
                    f"{d.isoformat()}T00:00:00Z",
                    f"{d.isoformat()}T23:59:59Z",
                    "Usage",
                    f"{cost:.2f}",
                    f"{cost:.2f}",
                    prov,
                    svc,
                    cat,
                    reg,
                    f"res-{acct:04d}-{svc_i}",
                    f"sub-{acct:04d}",
                    "On-Demand",
                    f"{qty:.2f}",
                    unit,
                    '{"env":"prod","team":"platform"}',
                ]
            )


def _write_gcp_csv(path: Path, row_count: int) -> None:
    start = date(2026, 11, 1)
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(GCP_HEADER)
        for i in range(row_count):
            d = start + timedelta(days=i % 45)
            w.writerow(
                [
                    "01234A-56789B-CDEF01",
                    "202611",
                    f"{d.isoformat()}T00:00:00Z",
                    f"{d.isoformat()}T01:00:00Z",
                    "BigQuery" if i % 2 == 0 else "Compute Engine",
                    "Analytics" if i % 2 == 0 else "Compute",
                    f"proj-{i % 5}",
                    "us-central1",
                    f"res-{i % 20}",
                    "regular",
                    "usd",
                    "12.50",
                    "-1.00",
                    "5.0",
                    "TB",
                    "env=prod,team=data",
                ]
            )


def _measure(fn: Callable[[], Any]) -> tuple[float, float, Any]:
    tracemalloc.start()
    t0 = time.perf_counter()
    result = fn()
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return round(elapsed_ms, 1), round(peak / (1024 * 1024), 2), result


def main() -> int:
    parser = argparse.ArgumentParser(description="Measure focus-lint latency and peak memory.")
    parser.add_argument("--sizes", default="1000,10000,100000")
    args = parser.parse_args()
    sizes = [int(s.strip()) for s in args.sizes.split(",") if s.strip()]

    print("| Rows | Command | Runtime (ms) | Rows/s | Peak Memory (MB) | Output |")
    print("| ---: | --- | ---: | ---: | ---: | --- |")

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        for size in sizes:
            focus_csv = tmp_dir / f"focus_{size}.csv"
            gcp_csv = tmp_dir / f"gcp_{size}.csv"
            norm_csv = tmp_dir / f"norm_{size}.csv"
            _write_focus_csv(focus_csv, size)
            _write_gcp_csv(gcp_csv, size)

            ms, mb, rep = _measure(lambda p=focus_csv: validate_file(p))
            print(
                f"| {size:,} | `validate` | {ms:.1f} | {round(size / (ms / 1000)):,} | "
                f"{mb:.2f} | errors={rep.error_count} |"
            )

            ms, mb, _ = _measure(
                lambda p=focus_csv: json.dumps(
                    validation_report_to_sarif(validate_file(p), __version__)
                )
            )
            print(
                f"| {size:,} | `validate --format sarif` | {ms:.1f} | "
                f"{round(size / (ms / 1000)):,} | {mb:.2f} | SARIF 2.1.0 |"
            )

            ms, mb, _ = _measure(lambda p=focus_csv: inspect_file(p))
            print(
                f"| {size:,} | `inspect` | {ms:.1f} | {round(size / (ms / 1000)):,} | "
                f"{mb:.2f} | summary |"
            )

            ms, mb, anom = _measure(lambda p=focus_csv: detect_anomalies(p))
            print(
                f"| {size:,} | `anomalies` | {ms:.1f} | {round(size / (ms / 1000)):,} | "
                f"{mb:.2f} | found={len(anom.anomalies)} |"
            )

            ms, mb, _ = _measure(
                lambda s=gcp_csv, d=norm_csv: normalize_file(s, d, provider="auto")
            )
            print(
                f"| {size:,} | `normalize` | {ms:.1f} | {round(size / (ms / 1000)):,} | "
                f"{mb:.2f} | GCP->FOCUS |"
            )

            ms, mb, html = _measure(lambda p=focus_csv: build_dashboard_html(p))
            html_kb = len(html.encode("utf-8")) / 1024.0
            print(
                f"| {size:,} | `dashboard` | {ms:.1f} | {round(size / (ms / 1000)):,} | "
                f"{mb:.2f} | {html_kb:.1f} KB HTML |"
            )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
