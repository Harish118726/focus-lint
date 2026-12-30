# focus-lint

[![CI](https://github.com/Harish118726/focus-lint/actions/workflows/ci.yml/badge.svg)](https://github.com/Harish118726/focus-lint/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-3776AB.svg)](pyproject.toml)
[![Dependencies: zero](https://img.shields.io/badge/runtime%20deps-0-success.svg)](pyproject.toml)

Zero-dependency, offline-first CLI suite for **FinOps FOCUS** billing exports (CSV, JSON, and NDJSON/JSONL): schema validation, multi-cloud normalization, governance (config, forecasting, diffing, tag coverage), enterprise anomaly detection, SARIF/webhook integrations, and an air-gapped single-file HTML FinOps Command Center (`< 95 KB`).

## Capabilities (`v0.3.1`)

- **One-command dashboard output:** Running `focus-lint`, `python -m focus_lint`, or `focus-lint run [file] [--open]` executes validation + anomaly detection and outputs `focus-dashboard.html` directly.
- **Zero runtime dependencies:** Python 3.9+ standard library only.
- **Constant-memory streaming (`validate`, `inspect`, `normalize`, `forecast`, `diff`, `tags`):** Row-by-row `iter_rows()` generator keeps peak memory at `0.05–0.18 MB` even at 100,000 rows (`normalize` runs at `8,078 rows/s` on 100k GCP rows via precomputed column indices).
- **Multi-cloud normalizer (`normalize`):** Auto-detects raw **GCP** (BigQuery Billing Export), **AWS** (CUR), and **Azure** (Cost Management) CSVs and writes canonical FOCUS v1.0 CSVs with formula-injection neutralization (`sanitize_cell()`).
- **Governance (`init`, `forecast`, `diff`, `tags`):** `.focus-lint.json` tier presets (`individual`, `smb`, `enterprise`) with automatic discovery, 30-day run-rate forecasting vs budget, baseline/current deltas, and row/spend tag coverage.
- **Enterprise anomaly detection (`anomalies`):** Day-of-week Median + MAD Modified Z-Score, non-usage isolation, materiality gate, finite-number policy guards, price-vs-volume attribution, cold-start detection, JSON policy suppressions (including date windows), and mixed-currency warnings.
- **CI, Security & Alerting:** `--format github`, `--format sarif` (SARIF v2.1.0 for GitHub Code Scanning), `--format slack` (Block Kit), `--format discord` (Embeds), `--format markdown`, reusable `action.yml`, `.pre-commit-hooks.yaml`, and scheduled workflow templates.
- **Air-gapped FinOps Ledger (`dashboard`):** 2-pass streaming HTML generator (`~64 KB`, strictly `< 95 KB` even on 365d × 500svc exports or hostile 1 MB cells) with strict CSP, `_safe_json()` XSS escaping, zero external assets, editorial graphite dark/light themes, asymmetric hero KPI layout, 3 SVG gauges, 6 interactive pure-SVG charts, what-if budget simulator, Executive/Engineer toggle, client-side CSV dropzone, formula-safe CSV export, URL-hash tab persistence, and `@media print` support.

## Quickstart

```bash
pip install -e .

# Run the full pipeline and generate focus-dashboard.html (zero arguments)
focus-lint
python -m focus_lint
focus-lint run path/to/billing.csv --open

# Schema validation, SARIF & PR annotations
focus-lint validate examples/sample_valid_focus.csv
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

# Air-gapped HTML FinOps Command Center
focus-lint dashboard examples/sample_enterprise_45d.csv \
  --policy examples/sample_policy.json \
  --budget-usd 25000 \
  --required-tags env,team \
  --output focus-dashboard.html
```

Exit codes:
- `0`: Passed / below failure threshold.
- `1`: Validation failed, budget exceeded, tag coverage below threshold, or anomaly met `--fail-on`.
- `2`: Missing file, unsupported format, malformed CSV/JSON/policy, unknown provider, or invalid CLI option.

## Live Measured Benchmarks (`v0.3.0`)

Reproduce with:

```bash
python3 scripts/benchmark.py --sizes 1000,10000,100000
```

Measured live on Linux (Python 3.12.3, `time.perf_counter()` + `tracemalloc` active; synthetic multi-cloud CSVs generated by `scripts/benchmark.py`; `tracemalloc` adds overhead to wall-clock time):

| Rows | Command | Runtime (ms) | Rows/s | Peak Memory (MB) | Output |
| ---: | --- | ---: | ---: | ---: | --- |
| 1,000 | `validate` | 151.4 | 6,605 | 0.08 | errors=0 |
| 1,000 | `validate --format sarif` | 146.5 | 6,826 | 0.05 | SARIF 2.1.0 |
| 1,000 | `inspect` | 58.2 | 17,182 | 0.05 | summary |
| 1,000 | `anomalies` | 150.2 | 6,658 | 0.82 | found=1 |
| 1,000 | `normalize` | 1,066.0 | 938 | 0.38 | GCP->FOCUS |
| 1,000 | `dashboard` | 475.0 | 2,105 | 0.86 | 63.8 KB HTML |
| 10,000 | `validate` | 1,594.6 | 6,271 | 0.05 | errors=0 |
| 10,000 | `validate --format sarif` | 1,573.0 | 6,357 | 0.05 | SARIF 2.1.0 |
| 10,000 | `inspect` | 630.2 | 15,868 | 0.05 | summary |
| 10,000 | `anomalies` | 1,407.8 | 7,103 | 7.14 | found=1 |
| 10,000 | `normalize` | 9,217.8 | 1,085 | 0.19 | GCP->FOCUS |
| 10,000 | `dashboard` | 4,068.5 | 2,458 | 7.19 | 64.2 KB HTML |
| 100,000 | `validate` | 14,488.5 | 6,902 | 0.05 | errors=0 |
| 100,000 | `validate --format sarif` | 14,526.1 | 6,884 | 0.05 | SARIF 2.1.0 |
| 100,000 | `inspect` | 5,791.0 | 17,268 | 0.05 | summary |
| 100,000 | `anomalies` | 14,521.4 | 6,886 | 71.31 | found=1 |
| 100,000 | `normalize` | 89,895.3 | 1,112 | 0.19 | GCP->FOCUS |
| 100,000 | `dashboard` | 41,188.0 | 2,428 | 71.35 | 64.4 KB HTML |

*Note on `anomalies`/`dashboard` memory at 100k rows:* the synthetic benchmark generates 2,225 unique `(account, service)` series across 45 days (100k distinct `(series, date)` points). Real-world exports with lower series cardinality use proportionally less memory, while `validate`, `inspect`, `sarif`, and `normalize` stay flat at `0.05–0.19 MB`.

## Security Properties

- Generated dashboards enforce `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'; script-src 'unsafe-inline';">`.
- Embedded JSON is escaped via `_safe_json()` (`<` -> `\u003c`, `>` -> `\u003e`, `&` -> `\u0026`, U+2028/U+2029) to prevent `</script>` breakout XSS.
- Zero external `http(s)` assets, web fonts, CDNs, or telemetry calls inside `focus-dashboard.html`.
- CSV normalization and dashboard CSV exports neutralize formula-injection prefixes (`=`, `+`, `-`, `@`, `\t`, `\r`).

## GitHub Action & Pre-commit

```yaml
- uses: Harish118726/focus-lint@v0.3.0
  with:
    command: validate
    args: billing/export.csv --format sarif --strict
```

See reusable templates:
- [action.yml](action.yml)
- [.pre-commit-hooks.yaml](.pre-commit-hooks.yaml)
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
