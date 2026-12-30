# Changelog

All notable changes to `focus-lint` are documented in this file.

## 0.2.0 (2026-12-30)

- Added `focus-lint anomalies` enterprise FinOps anomaly detection engine (zero runtime dependencies, Python 3.9+ stdlib only).
- Day-of-week seasonality-aware **Modified Z-Score (Median + MAD)** baseline (plus optional `--method zscore`, configurable `--min-history-samples`, and `flat_baseline_break` handling).
- Dual-threshold materiality gate (`--threshold`, `--min-delta-usd`, `--min-pct-change`) with severity bands (`LOW`, `MEDIUM`, `HIGH`, `CRITICAL`) and `--fail-on` CI gate.
- Automatic `Usage` isolation (excludes `Credit`, `Tax`, `Purchase`, `Adjustment` unless `--include-non-usage` is set).
- **Price vs. Volume** root-cause attribution (`volume`, `unit_price`, `mixed`, `unknown`) with mixed-unit safety and top-3 `ResourceId` drilldown.
- **Cold-start / new-entity** detector (`--min-new-entity-usd`) and validated JSON policy file support (`--policy`) for threshold overrides, exact-date suppressions, and `date_from`/`date_to`/`expires_on` suppression windows.
- `Decimal` daily cost/quantity accumulation, Python 3.9+ ISO-8601 timestamp reuse, mixed-currency warnings (`currencies` & `warnings` fields), and Markdown pipe escaping.
- Added `text`, `json`, `markdown`, and GitHub Actions (`--format github`) output formats for `anomalies`, synthetic 45-day enterprise CSV fixture, sample policy JSON, and unit tests.
- Added reproducible throughput and labeled detection-quality benchmark harness (`benchmarks/benchmark_focus_lint.py`).
- Exported anomaly detection public API (`detect_anomalies`, `detect_anomalies_from_rows`, `format_markdown`, `Anomaly`, `AnomalyReport`, `DEFAULT_GROUP_BY`, `SEVERITY_ORDER`).

## 0.1.0 (2026-12-30)

- Initial MIT release.
- Added `validate` and `inspect` CLI commands (`focus-lint` and `python -m focus_lint`) for CSV, JSON, and NDJSON/JSONL FOCUS billing exports.
- Added output formats: `text`, `json`, and GitHub Actions workflow annotations (`--format github`) on `validate`, plus `--strict` to fail CI on warnings.
- Validates required and recommended FOCUS v1.0 columns, non-empty required identifiers (`BillingAccountId`, `ProviderName`, `ServiceName`), ISO-4217 currency codes, mixed currencies, `ChargeCategory` enums, finite decimal cost and `ConsumedQuantity` values, positive `Credit` sign checks, `Tags` JSON object format, ISO-8601 period bounds (including Python 3.9 compatibility and mixed timezone awareness detection), and charge-outside-billing-period warnings.
- `inspect` reports row counts, currencies, `Total BilledCost`, `Total EffectiveCost`, breakdowns by provider and service, and row counts by `ChargeCategory`.
- Exported public Python API (`validate_file`, `validate_rows`, `inspect_file`, `load_rows`, `Issue`, `ValidationReport`) with PEP 561 `py.typed` marker.
- Zero runtime dependencies (Python 3.9+ stdlib only).
