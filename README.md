# focus-lint

[![CI](https://github.com/Harish118726/focus-lint/actions/workflows/ci.yml/badge.svg)](https://github.com/Harish118726/focus-lint/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-3776AB.svg)](pyproject.toml)
[![Dependencies: zero](https://img.shields.io/badge/runtime%20deps-0-success.svg)](pyproject.toml)

Zero-dependency CLI validator and inspector for **FinOps FOCUS** billing exports (CSV, JSON, and NDJSON/JSONL).

Built for FinOps engineers, cloud billing analysts, and CI pipelines that want fast, offline schema and data-quality checks without cloud credentials or external runtime dependencies.

## Features

- **Zero runtime dependencies:** Runs on the Python 3.9+ standard library only.
- **Multi-format input:** Supports `.csv` (including UTF-8 BOM), `.json` (array of objects), and `.ndjson` / `.jsonl`.
- **CI-friendly outputs:** Plain text (`--format text`), structured JSON (`--format json`), and GitHub Actions annotations (`--format github`).
- **Strict gating:** `--strict` promotes warnings to exit code `1`.
- **Cost inspection:** Summarizes currencies, `BilledCost`, `EffectiveCost`, provider/service breakdowns, and `ChargeCategory` counts.
- **Python library API:** Typed public functions (`validate_file`, `validate_rows`, `inspect_file`, `load_rows`) with PEP 561 `py.typed` marker.

## Quickstart

```bash
pip install -e .
focus-lint validate examples/sample_valid_focus.csv
focus-lint inspect examples/sample_valid_focus.csv
```

You can also invoke it as a module:

```bash
python -m focus_lint --version
```

## CLI Usage

```text
focus-lint validate <file> [--format {text,json,github}] [--strict]
focus-lint inspect  <file> [--format {text,json}]
focus-lint --version
```

Exit codes:
- `0`: Validation passed (no errors; no warnings under `--strict`), or `inspect` succeeded.
- `1`: Validation failed (errors found, or warnings found under `--strict`).
- `2`: File not found, unsupported format, or malformed CSV/JSON/NDJSON input.

## Verified Output

```text
$ focus-lint validate examples/sample_valid_focus.csv
PASS | examples/sample_valid_focus.csv | rows=3 errors=0 warnings=0

$ focus-lint validate examples/sample_valid_focus.csv --format json
{
  "path": "examples/sample_valid_focus.csv",
  "row_count": 3,
  "error_count": 0,
  "warning_count": 0,
  "issues": []
}

$ focus-lint validate examples/sample_valid_focus.ndjson
PASS | examples/sample_valid_focus.ndjson | rows=3 errors=0 warnings=0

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

When run against `examples/sample_invalid_focus.csv`, `focus-lint` exits with code `1` and reports `3` errors and `10` warnings: missing recommended columns, invalid `ChargeCategory` (`Refund`), invalid ISO-4217 currency (`US`), inverted `ChargePeriod` timestamps, and positive `Credit` costs (`BilledCost` and `EffectiveCost`).

## Validation Rules (v0.1.0)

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

## GitHub Actions Integration

```yaml
- name: Validate FOCUS billing export
  run: focus-lint validate billing/export.csv --format github --strict
```

## Python API

```python
from focus_lint import inspect_file, validate_file

report = validate_file("examples/sample_valid_focus.csv")
assert report.passed(strict=True)

summary = inspect_file("examples/sample_valid_focus.csv")
print(summary["effective_cost_by_provider"])
```

## Limitations & Roadmap

- Currently validates core FOCUS v1.0 columns, formats, and data-quality invariants.
- Provider-specific raw-to-FOCUS normalization presets (GCP BigQuery export, AWS CUR, Azure Cost Management) are planned for v0.2.
- SARIF output (`--format sarif`) for GitHub Code Scanning is planned for a future release.

## Development & Tests

```bash
pip install -e ".[dev]"
python3 -m compileall -q src tests
ruff check src tests
ruff format --check src tests
pytest -v
```

See [CONTRIBUTING.md](CONTRIBUTING.md), [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md), [SECURITY.md](SECURITY.md), and [CHANGELOG.md](CHANGELOG.md).

## License

MIT © 2026 Harish Rettangi
