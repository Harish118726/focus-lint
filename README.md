# focus-lint

[![CI](https://github.com/Harish118726/focus-lint/actions/workflows/ci.yml/badge.svg)](https://github.com/Harish118726/focus-lint/actions/workflows/ci.yml)
[![PyPI version](https://img.shields.io/pypi/v/focus-lint.svg)](https://pypi.org/project/focus-lint/)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-3776AB.svg)](pyproject.toml)
[![Dependencies: zero](https://img.shields.io/badge/runtime%20deps-0-success.svg)](pyproject.toml)

Zero-dependency, offline-first CLI suite for **FinOps FOCUS** billing exports (CSV, JSON, and NDJSON/JSONL): schema validation, multi-cloud normalization, multi-currency FX conversion, governance (config, forecasting, diffing, tag coverage), enterprise anomaly detection, SARIF/webhook integrations, and an air-gapped single-file HTML FinOps Command Center (`< 95 KB`).

<p align="center">
  <img src="assets/dashboard-dark.png" alt="focus-lint v0.4.0 FinOps Ledger (Dark Mode)" width="100%">
</p>
<details>
  <summary>View Light Mode screenshot</summary>
  <p align="center">
    <img src="assets/dashboard-light.png" alt="focus-lint v0.4.0 FinOps Ledger (Light Mode)" width="100%">
  </p>
</details>

## Capabilities (`v0.4.0`)

- **One-command dashboard output:** Running `focus-lint`, `python -m focus_lint`, or `focus-lint run [file] [--open]` executes validation + anomaly detection and outputs `focus-dashboard.html` directly.
- **Zero runtime dependencies:** Python 3.9+ standard library only, published on [PyPI](https://pypi.org/project/focus-lint/) via OIDC Trusted Publishing and verified green across Python `3.9`–`3.13` in GitHub Actions CI (`3.9` on `ubuntu-24.04`, `3.10–3.13` on `ubuntu-latest`).
- **Live & offline multi-currency FX (`fx`, `--fx-live`, `--fx-rates`, `--base-currency`):** Convert mixed-currency billing exports across 160+ ISO-4217 currencies using exact `Decimal` cross-rates from keyless `open.er-api.com` (fallback: `frankfurter.app`, 12-hour local TTL cache) or offline JSON snapshots. Generated dashboards include an offline **Display Currency** switcher powered by `Intl.NumberFormat` (zero network calls inside HTML).
- **Bounded O(1) validation & streaming (`--max-issues`):** Row-by-row `iter_rows()` plus a default `--max-issues 500` cap keeps peak memory at **`0.17 MB`** even on 100,000-row broken CSVs (down from `46.90 MB`) and **`0.85 MB`** on 10k-row SARIF output (down from `41.81 MB`), while still reporting exact total error/warning counts and a truncation summary (`--max-issues 0` for unlimited).
- **Multi-cloud normalizer (`normalize`):** Auto-detects raw **GCP** (BigQuery Billing Export), **AWS** (CUR), and **Azure** (Cost Management) CSVs and writes canonical FOCUS v1.0 CSVs with formula-injection neutralization (`sanitize_cell()`).
- **Governance (`init`, `forecast`, `diff`, `tags`):** `.focus-lint.json` tier presets (`individual`, `smb`, `enterprise`) with automatic discovery, 30-day run-rate forecasting vs budget, baseline/current deltas, and row/spend tag coverage.
- **Enterprise anomaly detection (`anomalies`):** Day-of-week Median + MAD Modified Z-Score, non-usage isolation, materiality gate, finite-number policy guards, price-vs-volume attribution, cold-start detection, JSON policy suppressions (including date windows), and FX conversion warnings.
- **CI, Security & Alerting:** `--format github`, `--format sarif` (SARIF v2.1.0 for GitHub Code Scanning), `--format slack` (Block Kit), `--format discord` (Embeds), `--format markdown`, reusable `action.yml`, `.pre-commit-hooks.yaml`, scheduled workflow templates, and OIDC PyPI Trusted Publishing (`.github/workflows/publish.yml`).
- **Air-gapped FinOps Ledger (`dashboard`):** **Single-pass** streaming HTML generator (`~64–67 KB`, strictly `< 95 KB` even on 365d × 500svc exports or hostile 1 MB cells; **`1.17s`** for 50k rows, **2.6× faster** than v0.3.1's 2-pass `3.05s`) with strict CSP, `_safe_json()` XSS escaping, zero external assets, editorial graphite dark/light themes, asymmetric hero KPI layout, 3 SVG gauges, 6 interactive pure-SVG charts, what-if budget simulator, live FX currency switcher, Executive/Engineer toggle, client-side CSV dropzone, formula-safe CSV export, URL-hash tab persistence, and `@media print` support.

## Quickstart

```bash
pip install focus-lint

# Run the full pipeline and generate focus-dashboard.html (zero arguments)
focus-lint
python -m focus_lint
focus-lint run path/to/billing.csv --open

# Multi-currency FX conversion (live keyless fetch or offline snapshot)
focus-lint fx --base USD --output fx_rates.json
focus-lint inspect billing.csv --base-currency INR --fx-live
focus-lint anomalies billing.csv --base-currency EUR --fx-rates examples/sample_fx_rates.json
focus-lint dashboard examples/sample_enterprise_45d.csv \
  --policy examples/sample_policy.json \
  --fx-rates examples/sample_fx_rates.json \
  --base-currency USD \
  --output focus-dashboard.html

# Schema validation (bounded O(1) memory), SARIF & PR annotations
focus-lint validate examples/sample_valid_focus.csv
focus-lint validate noisy.csv --max-issues 500
focus-lint validate noisy.csv --max-issues 0            # unlimited
focus-lint validate examples/sample_invalid_focus.csv --format github
focus-lint validate examples/sample_valid_focus.csv --format sarif > focus.sarif

# Inspect & multi-cloud normalization
focus-lint inspect examples/sample_valid_focus.csv
focus-lint normalize examples/raw_gcp.csv --provider auto --output /tmp/gcp_focus.csv
focus-lint normalize examples/raw_aws.csv --provider auto --output /tmp/aws_focus.csv
focus-lint normalize examples/raw_azure.csv --provider auto --output /tmp/azure_focus.csv

# Governance & planning
focus-lint init --tier smb
focus-lint forecast examples/sample_enterprise_45d.csv --budget-usd 25000
focus-lint diff examples/sample_valid_focus.csv examples/sample_valid_focus.csv --min-delta-usd 5
focus-lint tags examples/sample_valid_focus.csv --required env,team --min-coverage-pct 80

# Anomaly detection & alerting
focus-lint anomalies examples/sample_enterprise_45d.csv
focus-lint anomalies examples/sample_enterprise_45d.csv --policy examples/sample_policy.json --format markdown
focus-lint anomalies examples/sample_enterprise_45d.csv --format slack
focus-lint anomalies examples/sample_enterprise_45d.csv --format discord
focus-lint anomalies examples/sample_enterprise_45d.csv --format sarif
focus-lint anomalies examples/sample_enterprise_45d.csv --fail-on high
```

*Note:* `examples/sample_fx_rates.json` contains **synthetic sample rates** strictly for offline tests and demos (not live market rates). Pass `--fx-live` to fetch live ISO-4217 rates.

Exit codes:
- `0`: Passed / below failure threshold.
- `1`: Validation failed, budget exceeded, tag coverage below threshold, or anomaly met `--fail-on`.
- `2`: Missing file, unsupported format, malformed CSV/JSON/policy/FX file, unknown provider, live FX network failure, or invalid CLI option.

## Live Measured Improvements (`v0.3.1` → `v0.4.0`)

Measured live on Linux (Python 3.12.3, `time.perf_counter()` and `tracemalloc`):

| Area | Scenario | `v0.3.1` | `v0.4.0` | Delta |
| --- | --- | ---: | ---: | --- |
| **FL-01** | `validate` 100k noisy rows (peak RAM) | `46.90 MB` (unbounded) | **`0.17 MB`** (`--max-issues 500`) | **275× lower** |
| **FL-01** | `validate --format sarif` 10k noisy rows | `41.81 MB` / `4,942.5 KB` | **`0.85 MB` / `129.6 KB`** | **49× lower RAM** |
| **FL-05** | `dashboard` 50k rows (wall, no tracemalloc) | `3.05s` (2-pass) | **`1.17s`** (1-pass + tag cache) | **2.6× faster (-61.6%)** |
| **FL-05** | `dashboard` 50k rows (peak RAM / size) | `0.30 MB` / `61.4 KB` | **`0.26 MB` / `63.5 KB`** | `< 95 KB` budget |

*Note:* `FL-01` `v0.3.1` baselines are from the external `v0.3.1` QA report (`Python 3.11.2`); `v0.4.0` `FL-01` metrics and both `v0.3.1`/`v0.4.0` `FL-05` wall times were measured locally on `Python 3.12.3` (`time.perf_counter()` + `tracemalloc`).

Reproduce baseline scaling with:

```bash
python3 scripts/benchmark.py --sizes 1000,10000,100000
```

## Security Properties

- Generated dashboards enforce `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'; script-src 'unsafe-inline';">`.
- Zero `fetch()` or network requests inside `focus-dashboard.html`; FX rates are fetched in Python only when `--fx-live` is explicitly passed and embedded safely via `_safe_json()`.
- Embedded JSON is escaped via `_safe_json()` (`<` -> `\u003c`, `>` -> `\u003e`, `&` -> `\u0026`, U+2028/U+2029) to prevent `</script>` breakout XSS.
- Zero external `http(s)` assets, web fonts, CDNs, or telemetry calls inside `focus-dashboard.html`.
- CSV normalization and dashboard CSV exports neutralize formula-injection prefixes (`=`, `+`, `-`, `@`, `\t`, `\r`).

## PyPI Publishing & Verified CI

- **PyPI package:** Live at [pypi.org/project/focus-lint](https://pypi.org/project/focus-lint/) (`pip install focus-lint`), published automatically on GitHub Release via [.github/workflows/publish.yml](.github/workflows/publish.yml) using OIDC Trusted Publishing (`pypa/gh-action-pypi-publish@release/v1`, zero stored API tokens; `v0.4.0` run [`52852614931`](https://github.com/Harish118726/focus-lint/actions/runs/52852614931) succeeded).
- **CI matrix:** Verified `5/5` green on `main` (run [`53191857621`](https://github.com/Harish118726/focus-lint/actions/runs/53191857621)): Python `3.9` (`ubuntu-24.04`) and `3.10`, `3.11`, `3.12`, `3.13` (`ubuntu-latest`) — covering `compileall`, `ruff check`, `ruff format --check`, `pytest` (55 tests), CLI smoke tests, `scripts/benchmark.py --sizes 1000`, and wheel build verification.

## GitHub Action & Pre-commit

```yaml
- uses: Harish118726/focus-lint@v0.4.0
  with:
    command: validate
    args: billing/export.csv --format sarif --strict --max-issues 500
```

See reusable templates:
- [action.yml](action.yml)
- [.pre-commit-hooks.yaml](.pre-commit-hooks.yaml)
- [.github/workflows/publish.yml](.github/workflows/publish.yml)
- [.github/workflows/example-weekly-finops.yml](.github/workflows/example-weekly-finops.yml)
- [.github/workflows/example-dashboard-pages.yml](.github/workflows/example-dashboard-pages.yml)

## Development & Tests

```bash
pip install -e ".[dev]"
python3 -m compileall -q src tests scripts benchmarks
ruff check src tests scripts benchmarks
ruff format --check src tests scripts benchmarks
pytest -v
python3 scripts/benchmark.py --sizes 1000,10000,100000
```

See [CONTRIBUTING.md](CONTRIBUTING.md), [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md), [SECURITY.md](SECURITY.md), and [CHANGELOG.md](CHANGELOG.md).

## License

MIT © 2026 Harish Rettangi
