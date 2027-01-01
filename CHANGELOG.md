# Changelog

All notable changes to `focus-lint` are documented in this file.

## Unreleased

### CI & Packaging
- **PR #10 (`ci.yml`):** Pinned Python `3.9` to `ubuntu-24.04` (Ubuntu 26.04 dropped prebuilt Python 3.9 in `setup-python@v5`), aligned the `tags` smoke check threshold with `examples/sample_valid_focus.csv`'s `53.3%` spend coverage (`--min-coverage-pct 50`), and removed `--no-build-isolation` from wheel verification for Python `3.12`/`3.13`. Verified green `5/5` on `main` (run `53191857621`).
- **PyPI (`v0.4.0`):** Confirmed automated OIDC Trusted Publishing succeeded via `.github/workflows/publish.yml` (run `52852614931`); `focus-lint` is installable via `pip install focus-lint`.
- **PR #9 (`.github/workflows/example-weekly-finops.yml`):** Bumped `github/codeql-action/upload-sarif` from `v3` to `v4`.
- **Docs (`README.md`):** Added PyPI version badge, switched Quickstart install to `pip install focus-lint`, and updated PyPI/CI status sections.

## 0.4.0 (2026-12-30)

### Multi-Currency FX Conversion (Stdlib Only)
- Added `src/focus_lint/fx.py` supporting 160+ ISO-4217 currencies with exact `Decimal` cross-rate conversion, keyless live fetch (`open.er-api.com` with `frankfurter.app` fallback), 12-hour local TTL cache (`~/.cache/focus-lint/`), offline snapshot loading/saving (`--fx-rates`), and zero-decimal currency awareness (`JPY`, `KRW`, `CLP`, `VND`, etc.).
- Added `focus-lint fx [--base USD] [--output fx_rates.json] [--no-cache] [--format text|json]` and wired `--base-currency`, `--fx-live`, and `--fx-rates` across `inspect`, `anomalies`, `forecast`, `diff`, `tags`, `dashboard`, `run`, and zero-arg `focus-lint`.
- Added offline **Display Currency** switcher (`#currSel`) inside `focus-dashboard.html` powered by `Intl.NumberFormat` (zero network calls inside HTML, preserving strict `default-src 'none'` CSP), widening left axis padding on trend/scatter SVGs and adding currency-aware CSV/brief exports.
- Added clearly labeled synthetic fixture `examples/sample_fx_rates.json` for offline tests and demos.

### Stress-Test Fixes, Performance & Distribution (`FL-01`–`FL-05`)
- **FL-01 (`validator.py`, `sarif.py`, `cli.py`):** Added bounded `_IssueCollector` with `--max-issues` (default `500`, `0` = unlimited) preserving exact total `error_count` / `warning_count` and emitting an `issues_truncated` summary notice in text, GitHub annotations, and SARIF v2.1.0. Cuts 100k noisy CSV peak RAM from `46.90 MB` to **`0.17 MB`** (275× lower) and 10k SARIF peak RAM from `41.81 MB` to **`0.85 MB`** (49× lower).
- **FL-02 (`assets/`, `README.md`):** Embedded static dark and light `v0.4.0` dashboard screenshots at the top of `README.md`.
- **FL-03 (`.github/workflows/publish.yml`):** Added OIDC Trusted Publishing GitHub Actions workflow (`pypa/gh-action-pypi-publish@release/v1`) for secret-free PyPI releases.
- **FL-05 (`anomalies.py`, `dashboard.py`):** Extracted `score_anomalies_from_aggregates()` and fused dashboard summary + anomaly aggregation into a **single streaming pass** with bounded tag/date caches. Cuts 50k-row dashboard wall time from `3.05s` to **`1.17s`** (**2.6× faster, -61.6%**) at `0.26 MB` peak RAM (`63.5 KB` HTML).
- Verified `_parse_decimal()` rejects `sNaN`, `-sNaN`, `NaN`, `Infinity`, `-Infinity`, and booleans with dedicated unit tests (`tests/test_fx_and_qa.py`).

## 0.3.1 (2026-12-30)

### Audit, Performance & Security Fixes
- Fixed `anomalies.py` `_as_non_negative_float()` to reject `Infinity` / `-Infinity` via `math.isfinite()` (previously only rejected negative and `NaN`).
- Fixed `dashboard.py` `Effective Discount` / `Savings` calculation by storing `[date_i, prov_i, svc_i, is_usage, eff, billed]` in the rollup cube so both KPIs filter identically (`Usage` vs `All charges`).
- Rewrote `normalizer.py` with a precomputed column-index fast path and bounded timestamp/tag caches: 100k-row GCP normalization sped up from `92.06s` to `12.38s` (**7.4× faster**) and peak memory dropped from `0.51 MB` to `0.18 MB`.
- Added `_trunc()` string bounds in `dashboard.py` so hostile 1 MB cells shrink from `2,105.05 KB` to `59.41 KB` HTML, and dropped `daily_billed` + capped cube to 900 tuples so 365-day × 500-service exports stay strictly `< 95 KB` (`90.50 KB`).

### Unslopped Editorial Dashboard & Zero-Arg Integration
- Redesigned `focus-dashboard.html` in an institutional warm-charcoal dark mode and editorial paper light mode with asymmetric hero spend card, restrained cobalt/slate/sage/ochre/crimson palette, tabular numerals, single border level, direct `Budget`/`Forecast` label collision avoidance, fixed simulator label headers, unclipped Pareto labels, padded scatter axes, wrapped Anomaly Triage table fitting `1440px`, symmetric `15`-column calendar heatmap, URL-hash tab persistence, and zero horizontal overflow on `375px` mobile.
- Integrated the dashboard as the default output: running `focus-lint` or `python -m focus_lint` (with no arguments) or `focus-lint run [file] [--open]` executes validation + anomaly detection and writes `focus-dashboard.html`.

## 0.3.0 (2026-12-30)

### Streaming Scale, Governance & Zero-Cost Automation
- Added constant-memory row-by-row generator `iter_rows()` for large CSV and NDJSON/JSONL exports and streamed `validate_file()`, `inspect_file()`, `detect_anomalies()`, `forecast_spend()`, `diff_exports()`, and `check_tag_coverage()`.
- Added `sanitize_cell()` to neutralize CSV formula-injection prefixes (`=`, `+`, `-`, `@`, `\t`, `\r`).
- Explicitly tracked `invalid_cost_rows` in validation and inspection reports and returned clean exit code `2` on missing files, malformed inputs, or invalid CLI options.
- Added `focus-lint init --tier individual|smb|enterprise` (with `.focus-lint.json` auto-discovery), `focus-lint forecast --budget-usd`, `focus-lint diff`, and `focus-lint tags`.
- Added `--format github` PR annotation output (`::error`/`::warning`) for both `validate` and `anomalies`.
- Added reusable GitHub Action (`action.yml`), `.pre-commit-hooks.yaml`, `.github/workflows/example-weekly-finops.yml`, and `scripts/benchmark.py` (`time.perf_counter()` + `tracemalloc`).

### Multi-Cloud Normalizer & SARIF v2.1.0
- Added streaming `focus-lint normalize <raw.csv> --provider auto|gcp|aws|azure --output <focus.csv>` with header auto-detection, ISO-8601 timestamp and uppercase ISO-4217 currency normalization, `EffectiveCost` fallback, JSON/`k=v` tag conversion, and formula-injection sanitization.
- Added anonymized sample fixtures: `examples/raw_gcp.csv`, `examples/raw_aws.csv`, and `examples/raw_azure.csv`.
- Added `--format sarif` (**SARIF v2.1.0**) output for both `validate` and `anomalies`, compatible with `github/codeql-action/upload-sarif@v3`.

### Webhooks, GitHub Pages & Air-Gapped FinOps Command Center
- Added `--format slack` (Block Kit JSON) and `--format discord` (Embed JSON) webhook formatters for `focus-lint anomalies`.
- Added `.github/workflows/example-dashboard-pages.yml` weekly static GitHub Pages publish template.
- Added 2-pass streaming `focus-lint dashboard` generating an air-gapped, single-file HTML FinOps Command Center (`< 95 KB`) with strict CSP, `_safe_json()` XSS breakout escaping, zero external assets, graphite dark/light theme parity, sticky global filters, 4 tabs (`Overview`, `Drivers & Variance`, `Anomaly Triage`, `Hygiene & Governance`), 5 sparkline/bullet KPI cards, 3 pure-SVG gauges, anomaly impact bar, 6 interactive pure-SVG charts, what-if budget simulator, Executive/Engineer toggle, client-side CSV dropzone, formula-safe CSV export, copyable brief/JSON/CLI snippets, `@media print` layout, and keyboard shortcuts.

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
