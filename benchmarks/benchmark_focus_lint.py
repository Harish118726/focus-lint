"""Reproducible zero-dependency benchmark for focus-lint (throughput + detection quality).

Usage:
    python benchmarks/benchmark_focus_lint.py
    python benchmarks/benchmark_focus_lint.py --sizes 10000,50000,100000
"""

from __future__ import annotations

import argparse
import csv
import tempfile
import time
from datetime import date, timedelta
from pathlib import Path

from focus_lint.anomalies import detect_anomalies, detect_anomalies_from_rows
from focus_lint.validator import inspect_file, validate_file

COLUMNS = [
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


def _generate_synthetic_csv(path: Path, row_count: int) -> None:
    """Write a deterministic synthetic multi-cloud FOCUS CSV export."""
    start = date(2026, 11, 1)
    num_days = 45
    services = [
        ("Google Cloud", "BigQuery", "Analytics", "us-central1", "TB", 100.0, 20.0),
        ("Google Cloud", "Compute Engine", "Compute", "asia-south1", "vCPU-Hours", 200.0, 100.0),
        ("AWS", "Amazon S3", "Storage", "us-east-1", "GB-Month", 85.0, 4000.0),
        ("AWS", "Amazon RDS", "Database", "eu-west-1", "Hours", 140.0, 24.0),
        ("Azure", "AKS", "Compute", "eastus", "vCPU-Hours", 160.0, 80.0),
    ]
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(COLUMNS)
        for i in range(row_count):
            day_idx = i % num_days
            svc_idx = (i // num_days) % len(services)
            acct_slot = i // (num_days * len(services))
            prov, svc, cat, region, unit, base_cost, base_qty = services[svc_idx]
            d = start + timedelta(days=day_idx)
            wave = 1.0 + (((day_idx % 7) - 3) * 0.015)
            cost = base_cost * wave
            qty = base_qty * wave
            if day_idx == num_days - 1 and svc_idx == 0 and acct_slot == 0:
                cost *= 4.5
                qty *= 4.5
            writer.writerow(
                [
                    f"acct-{acct_slot:04d}",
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
                    region,
                    f"res-{acct_slot:04d}-{svc_idx}",
                    f"sub-{acct_slot:04d}",
                    "On-Demand",
                    f"{qty:.2f}",
                    unit,
                    '{"env":"prod"}',
                ]
            )


def _run_throughput_benchmark(sizes: list[int]) -> list[dict[str, float | int]]:
    results: list[dict[str, float | int]] = []
    with tempfile.TemporaryDirectory() as tmp:
        for size in sizes:
            csv_path = Path(tmp) / f"focus_{size}.csv"
            _generate_synthetic_csv(csv_path, size)

            t0 = time.perf_counter()
            report = validate_file(csv_path)
            t_val = time.perf_counter() - t0
            assert report.error_count == 0

            t0 = time.perf_counter()
            summary = inspect_file(csv_path)
            t_insp = time.perf_counter() - t0
            assert summary["rows"] == size

            t0 = time.perf_counter()
            anom = detect_anomalies(csv_path)
            t_anom = time.perf_counter() - t0
            assert anom.rows_used == size

            results.append(
                {
                    "rows": size,
                    "validate_ms": round(t_val * 1000, 1),
                    "validate_rps": round(size / t_val),
                    "inspect_ms": round(t_insp * 1000, 1),
                    "inspect_rps": round(size / t_insp),
                    "anomalies_ms": round(t_anom * 1000, 1),
                    "anomalies_rps": round(size / t_anom),
                }
            )
    return results


def _build_detection_corpus() -> tuple[list[dict[str, str]], set[str]]:
    """Create a 45-day labeled corpus with spikes, poisoned history, and low-dollar noise."""
    start = date(2026, 11, 1)
    days = 45
    target_date = start + timedelta(days=days - 1)
    rows: list[dict[str, str]] = []
    expected_true_positives: set[str] = set()

    def add_row(
        d: date,
        provider: str,
        service: str,
        sub: str,
        region: str,
        cost: float,
        qty: float,
        unit: str = "Units",
        category: str = "Usage",
    ) -> None:
        rows.append(
            {
                "BillingAccountId": "acct-bench",
                "BillingCurrency": "USD",
                "BillingPeriodStart": "2026-11-01T00:00:00Z",
                "BillingPeriodEnd": "2026-12-31T23:59:59Z",
                "ChargePeriodStart": f"{d.isoformat()}T00:00:00Z",
                "ChargePeriodEnd": f"{d.isoformat()}T23:59:59Z",
                "ChargeCategory": category,
                "BilledCost": f"{cost:.2f}",
                "EffectiveCost": f"{cost:.2f}",
                "ProviderName": provider,
                "ServiceName": service,
                "ServiceCategory": "Compute",
                "RegionId": region,
                "ResourceId": f"{service.lower().replace(' ', '-')}-1",
                "SubAccountId": sub,
                "PricingCategory": "On-Demand",
                "ConsumedQuantity": f"{qty:.2f}",
                "ConsumedUnit": unit,
                "Tags": '{"bench":"true"}',
            }
        )

    for i in range(days):
        d = start + timedelta(days=i)
        dow_factor = 1.0 + ((i % 7) - 3) * 0.01

        # 1. Poisoned historical outage (day 16 & day 30) + true target volume spike (TP)
        bq_cost = 120.0 * dow_factor
        bq_qty = 24.0 * dow_factor
        if i in {16, 30}:
            bq_cost = 950.0
            bq_qty = 190.0
        if d == target_date:
            bq_cost = 600.0
            bq_qty = 120.0
        add_row(d, "Google Cloud", "BigQuery", "prod", "us-central1", bq_cost, bq_qty, "TB")

        # 2. Lost CUD / unit-price spike on target day (TP)
        gce_cost = 210.0 * dow_factor
        gce_qty = 100.0 * dow_factor
        if d == target_date:
            gce_cost = 430.0
        add_row(
            d, "Google Cloud", "Compute Engine", "prod", "asia-south1", gce_cost, gce_qty, "vCPU"
        )

        # 3. Normal steady service with tiny noise (TN)
        s3_cost = 300.0 * (1.0 + ((i % 5) - 2) * 0.01)
        add_row(d, "AWS", "Amazon S3", "data", "us-east-1", s3_cost, 1000.0, "GB-Month")

        # 4. Low-dollar percentage trap: $0.50 -> $6.00 (TN; immaterial)
        fn_cost = 6.0 if d == target_date else 0.50 * dow_factor
        add_row(d, "AWS", "Amazon Lambda", "dev", "us-east-1", fn_cost, 100.0, "GB-s")

        # 5. Normal growing service (+10% daily variation, TN)
        rds_cost = 180.0 + ((i % 4) * 5.0)
        add_row(d, "AWS", "Amazon RDS", "prod", "eu-west-1", rds_cost, 24.0, "Hours")

        # 6. Historical Tax line on target day (TN; excluded non-usage)
        if d == target_date:
            add_row(
                d,
                "AWS",
                "Tax",
                "corp",
                "global",
                450.0,
                1.0,
                "Invoice",
                category="Tax",
            )

    # 7. Cold-start new GPU launch on target day (TP)
    add_row(target_date, "AWS", "Amazon EC2 GPU", "ml", "eu-central-1", 220.0, 20.0, "GPU-Hours")

    # 8. Small new dev sandbox on target day (TN; below cold-start floor)
    add_row(target_date, "Azure", "Azure Functions", "dev", "eastus", 4.50, 10.0, "Exec")

    expected_true_positives = {"BigQuery", "Compute Engine", "Amazon EC2 GPU"}
    return rows, expected_true_positives


def _score_detector(predicted: set[str], truth: set[str]) -> dict[str, float | int]:
    tp = len(predicted & truth)
    fp = len(predicted - truth)
    fn = len(truth - predicted)
    precision = tp / (tp + fp) if (tp + fp) else 1.0
    recall = tp / (tp + fn) if (tp + fn) else 1.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": round(precision, 3),
        "recall": round(recall, 3),
        "f1": round(f1, 3),
    }


def _run_quality_benchmark() -> dict[str, dict[str, float | int]]:
    rows, truth = _build_detection_corpus()

    mad_report = detect_anomalies_from_rows(
        COLUMNS,
        rows,
        method="mad",
        threshold=3.5,
        min_delta_usd=50.0,
        min_pct_change=20.0,
        min_new_entity_usd=25.0,
        include_non_usage=False,
    )
    z_naive_report = detect_anomalies_from_rows(
        COLUMNS,
        rows,
        method="zscore",
        threshold=3.0,
        min_delta_usd=0.0,
        min_pct_change=0.0,
        min_new_entity_usd=0.0,
        include_non_usage=True,
    )
    return {
        "mad_materiality_guarded": _score_detector(
            {a.dimensions["ServiceName"] for a in mad_report.anomalies},
            truth,
        ),
        "naive_zscore_unguarded": _score_detector(
            {a.dimensions["ServiceName"] for a in z_naive_report.anomalies},
            truth,
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Benchmark focus-lint throughput and quality.")
    parser.add_argument(
        "--sizes",
        default="10000,50000",
        help="Comma-separated synthetic CSV row counts (default: 10000,50000).",
    )
    args = parser.parse_args()
    sizes = [int(s.strip()) for s in args.sizes.split(",") if s.strip()]

    print("=== Throughput Benchmark ===")
    print("| Rows | validate (ms / rows/s) | inspect (ms / rows/s) | anomalies (ms / rows/s) |")
    print("| ---: | ---: | ---: | ---: |")
    for r in _run_throughput_benchmark(sizes):
        print(
            f"| {r['rows']:,} | {r['validate_ms']} ms ({r['validate_rps']:,}/s) | "
            f"{r['inspect_ms']} ms ({r['inspect_rps']:,}/s) | "
            f"{r['anomalies_ms']} ms ({r['anomalies_rps']:,}/s) |"
        )

    print("\n=== Detection Quality Benchmark (Labeled 45-Day Synthetic Corpus) ===")
    print("| Configuration | TP | FP | FN | Precision | Recall | F1 |")
    print("| --- | ---: | ---: | ---: | ---: | ---: | ---: |")
    for name, m in _run_quality_benchmark().items():
        print(
            f"| `{name}` | {m['tp']} | {m['fp']} | {m['fn']} | "
            f"{m['precision']:.3f} | {m['recall']:.3f} | {m['f1']:.3f} |"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
