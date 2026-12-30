# focus-lint

[![CI](https://github.com/Harish118726/focus-lint/actions/workflows/ci.yml/badge.svg)](https://github.com/Harish118726/focus-lint/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-3776AB.svg)](pyproject.toml)
[![Dependencies: zero](https://img.shields.io/badge/runtime%20deps-0-success.svg)](pyproject.toml)

Zero-dependency CLI validator, inspector, and **enterprise anomaly detector** for **FinOps FOCUS** billing exports (CSV, JSON, and NDJSON/JSONL).

Built for FinOps engineers, cloud billing analysts, and CI pipelines that need fast, offline billing hygiene checks and low-noise cost anomaly detection without cloud credentials or external runtime dependencies.

## Features

- **Zero runtime dependencies:** Runs on the Python 3.9+ standard library only.
- **Multi-format input:** Supports `.csv` (including UTF-8 BOM), `.json` (array of objects), and `.ndjson` / `.jsonl`.
- **Schema & data-quality validation (`validate`):** 13 rules covering FOCUS v1.0 columns, enums, ISO-4217 currencies, finite decimals, `Tags` JSON objects, and ISO-8601 period bounds.
- **Enterprise anomaly detection (`anomalies`):**
  1. **Non-usage isolation:** Excludes `Credit`, `Tax`, `Purchase`, and `Adjustment` rows by default (`--include-non-usage` to override).
  2. **Seasonality-aware robust baseline:** Day-of-week **Median + MAD** (Modified Z-Score) resists mean-poisoning from historical outages, with `--method zscore` and `flat_baseline_break` handling.
  3. **Dual-threshold materiality gate:** Requires statistical score, dollar delta (`--min-delta-usd`), and percent jump (`--min-pct-change`)—filtering out noisy `$0.50 -> $5.00` alerts.
  4. **Price vs. Volume attribution:** Splits spikes into `volume`, `unit_price`, `mixed`, or `unknown` (with mixed-unit safety) plus top-3 `ResourceId` contributors.
  5. **Cold-start & policy suppressions:** Flags newly launched services/regions above `--min-new-entity-usd`, tracks mixed-currency warnings, accumulates with `Decimal` precision, and supports validated JSON suppression policies (`--policy`) with exact-date or `date_from`/`date_to`/`expires_on` windows.
- **CI-friendly outputs:** `text`, `json`, `markdown` (PR/incident tables with pipe escaping), and `github` (GitHub Actions workflow annotations).
- **Typed Python API:** Public exports with PEP 561 `py.typed` marker.

## Quickstart

```bash
pip install -e .
focus-lint validate examples/sample_valid_focus.csv
focus-lint inspect examples/sample_valid_focus.csv
focus-lint anomalies examples/sample_enterprise_45d.csv
```

You can also invoke it as a module:

```bash
python -m focus_lint --version
```

## CLI Reference

```text
focus-lint validate  <file> [--format {text,json,github}] [--strict]
focus-lint inspect   <file> [--format {text,json}]
focus-lint anomalies <file> [--metric {EffectiveCost,BilledCost}]
                            [--group-by COL1,COL2,...]
                            [--method {mad,zscore}]
                            [--threshold FLOAT]
                            [--min-delta-usd FLOAT]
                            [--min-pct-change FLOAT]
                            [--min-new-entity-usd FLOAT]
                            [--lookback-days INT]
                            [--min-history-samples INT]
                            [--include-non-usage]
                            [--policy FILE]
                            [--format {text,json,markdown,github}]
                            [--fail-on {low,medium,high,critical}]
focus-lint --version
```

Exit codes:
- `0`: Validation passed, `inspect` succeeded, or `anomalies` stayed below `--fail-on`.
- `1`: Validation failed (errors, or warnings under `--strict`), or an anomaly met/exceeded `--fail-on`.
- `2`: File not found, unsupported format, malformed CSV/JSON/NDJSON/policy input, or invalid CLI option value.

## Verified Output (`v0.2.0`)

```text
$ focus-lint anomalies examples/sample_enterprise_45d.csv
ANOMALIES | examples/sample_enterprise_45d.csv | dates=2026-12-15 found=3 suppressed=0 excluded_non_usage=1
  CRITICAL [2026-12-15] Google Cloud / BigQuery / sub-analytics / us-central1 | rule=mad_spike driver=volume | actual=$550.00 base=$104.00 delta=+$446.00 (+428.8%) score=75.21 (day_of_week, n=6) | top=proj-data/dataset-prod=$550.00
  HIGH     [2026-12-15] Google Cloud / Compute Engine / sub-prod / asia-south1 | rule=mad_spike driver=unit_price | actual=$420.00 base=$202.00 delta=+$218.00 (+107.9%) score=73.52 (day_of_week, n=6) | top=gke-node-pool-a=$420.00
  MEDIUM   [2026-12-15] AWS / Amazon EC2 GPU / sub-ml / eu-central-1 | rule=new_entity driver=unknown | actual=$180.00 base=$0.00 delta=+$180.00 score=0.00 (cold_start, n=0) | top=i-0gpu999=$180.00
```

With `--policy examples/sample_policy.json --format markdown`:

```markdown
## FinOps Anomaly Report (`EffectiveCost`, `mad`)

- **Target dates:** 2026-12-15
- **Anomalies:** 2 (suppressed: 1)
- **Rows used:** 136 / 137 (excluded non-usage: 1)
- **Currencies:** USD

| Severity | Date | Entity | Rule | Actual | Baseline | Delta | Driver |
| --- | --- | --- | --- | ---: | ---: | ---: | --- |
| CRITICAL | 2026-12-15 | Google Cloud / BigQuery / sub-analytics / us-central1 | `mad_spike` | $550.00 | $104.00 | +$446.00 (+428.8%) | `volume` |
| HIGH | 2026-12-15 | Google Cloud / Compute Engine / sub-prod / asia-south1 | `mad_spike` | $420.00 | $202.00 | +$218.00 (+107.9%) | `unit_price` |
```

Passing `--fail-on high` exits with code `1` for CI alerting.

### Validation & Inspection (`validate` / `inspect`)

```text
$ focus-lint validate examples/sample_valid_focus.csv
PASS | examples/sample_valid_focus.csv | rows=3 errors=0 warnings=0

$ focus-lint inspect examples/sample_valid_focus.csv
Summary | examples/sample_valid_focus.csv | rows=3
  Currencies:          USD
  Total BilledCost:    19.2500
  Total EffectiveCost: 16.7500
  EffectiveCost by Provider:
    - AWS: 8.7500
    - Google Cloud: 8.0000
  Rows by ChargeCategory:
    - Credit: 1
    - Usage: 2
```

When run against `examples/sample_invalid_focus.csv`, `focus-lint` exits with code `1` and reports `3` errors and `10` warnings.

## Benchmarks (Measured, Reproducible)

Run locally with:

```bash
python3 benchmarks/benchmark_focus_lint.py --sizes 10000,50000,100000
```

Measured on Linux (Python 3.12.3, synthetic multi-cloud CSV exports generated by `benchmarks/benchmark_focus_lint.py`):

### Throughput

| Rows | `validate` (ms / rows/s) | `inspect` (ms / rows/s) | `anomalies` (ms / rows/s) |
| ---: | ---: | ---: | ---: |
| 10,000 | 274.8 ms (36,391/s) | 137.9 ms (72,542/s) | 230.3 ms (43,430/s) |
| 50,000 | 2,111.9 ms (23,675/s) | 694.7 ms (71,974/s) | 1,547.4 ms (32,312/s) |
| 100,000 | 3,114.2 ms (32,111/s) | 1,267.6 ms (78,889/s) | 2,753.7 ms (36,314/s) |

### Detection Quality (Labeled 45-Day Synthetic Corpus)

Includes poisoned historical outages, a lost-CUD unit-price jump, a cold-start GPU launch, a `$0.50 -> $6.00` percentage trap, a small dev sandbox, and a non-usage `Tax` invoice line:

| Configuration | TP | FP | FN | Precision | Recall | F1 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `mad_materiality_guarded` | 3 | 0 | 0 | 1.000 | 1.000 | 1.000 |
| `naive_zscore_unguarded` | 2 | 3 | 1 | 0.400 | 0.667 | 0.500 |

## Validation Rules

| Rule | Severity | Description |
| --- | --- | --- |
| `missing_required_column` | `ERROR` | One of the 11 core FOCUS v1.0 required columns is missing. |
| `missing_recommended_column` | `WARN` | One of the 8 recommended FOCUS columns is missing. |
| `empty_required_value` | `ERROR` | `BillingAccountId`, `ProviderName`, or `ServiceName` is blank. |
| `invalid_charge_category` | `ERROR` | `ChargeCategory` is not in `{Adjustment, Credit, Purchase, Tax, Usage}`. |
| `invalid_currency` | `ERROR` | `BillingCurrency` is not a 3-letter uppercase ISO-4217 code. |
| `mixed_currencies` | `WARN` | Multiple `BillingCurrency` values appear in the same export. |
| `invalid_decimal` | `ERROR` | `BilledCost`, `EffectiveCost`, or non-empty `ConsumedQuantity` is non-numeric or non-finite (`NaN`/`Infinity`). |
| `positive_credit_cost` | `WARN` | A `Credit` row has a positive `BilledCost` or `EffectiveCost`. |
| `invalid_tags_json` | `WARN` | Non-empty `Tags` value is not a valid JSON object. |
| `invalid_timestamp` | `ERROR` | Period timestamp is not valid ISO-8601. |
| `mixed_timezone_awareness` | `ERROR` | Paired start/end timestamps mix timezone-aware and naive values. |
| `inverted_period` | `ERROR` | `BillingPeriodStart > BillingPeriodEnd` or `ChargePeriodStart > ChargePeriodEnd`. |
| `charge_outside_billing_period` | `WARN` | `ChargePeriod` extends outside the row's `BillingPeriod`. |

## Policy File Schema (`--policy`)

```json
{
  "threshold": 3.5,
  "min_delta_usd": 50.0,
  "min_pct_change": 20.0,
  "min_new_entity_usd": 25.0,
  "suppressions": [
    {
      "ServiceName": "Amazon EC2 GPU",
      "RegionId": "eu-central-1",
      "date_from": "2026-12-14",
      "date_to": "2026-12-16",
      "reason": "Planned ML benchmark window"
    }
  ]
}
```

Suppression rules match case-insensitively on any dimension in `--group-by`, plus optional exact `date` or inclusive `date_from` / `date_to` (`expires_on`) bounds.

## GitHub Actions Integration

```yaml
- name: Validate FOCUS export
  run: focus-lint validate billing/export.csv --format github --strict

- name: Gate on high/critical cost anomalies
  run: focus-lint anomalies billing/export.csv --policy finops/policy.json --format github --fail-on high
```

## Python API

```python
from focus_lint import detect_anomalies, inspect_file, validate_file

val = validate_file("examples/sample_valid_focus.csv")
assert val.passed(strict=True)

summary = inspect_file("examples/sample_valid_focus.csv")
print(summary["effective_cost_by_provider"])

anom = detect_anomalies("examples/sample_enterprise_45d.csv", policy_path="examples/sample_policy.json")
print(anom.highest_severity(), len(anom.anomalies))
```

## Limitations & Roadmap

- Anomaly detection aggregates single-currency exports without FX conversion (multi-currency inputs emit a warning).
- Provider-specific raw-to-FOCUS normalization presets (GCP BigQuery export, AWS CUR, Azure Cost Management) and SARIF output (`--format sarif`) are planned for future releases.

## Development & Tests

```bash
pip install -e ".[dev]"
python3 -m compileall -q src tests benchmarks
ruff check src tests benchmarks
ruff format --check src tests benchmarks
pytest -v
python3 benchmarks/benchmark_focus_lint.py --sizes 10000
```

See [CONTRIBUTING.md](CONTRIBUTING.md), [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md), [SECURITY.md](SECURITY.md), and [CHANGELOG.md](CHANGELOG.md).

## License

MIT © 2026 Harish Rettangi
