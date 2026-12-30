# Changelog

All notable changes to `focus-lint` are documented in this file.

## 0.1.0 (2026-12-30)

- Initial MIT release.
- Added `validate` and `inspect` CLI commands (`focus-lint` and `python -m focus_lint`) for CSV, JSON, and NDJSON/JSONL FOCUS billing exports.
- Added output formats: `text`, `json`, and GitHub Actions workflow annotations (`--format github`) on `validate`, plus `--strict` to fail CI on warnings.
- Validates required and recommended FOCUS v1.0 columns, non-empty required identifiers (`BillingAccountId`, `ProviderName`, `ServiceName`), ISO-4217 currency codes, mixed currencies, `ChargeCategory` enums, finite decimal cost and `ConsumedQuantity` values, positive `Credit` sign checks, `Tags` JSON object format, ISO-8601 period bounds (including Python 3.9 compatibility and mixed timezone awareness detection), and charge-outside-billing-period warnings.
- `inspect` reports row counts, currencies, `Total BilledCost`, `Total EffectiveCost`, breakdowns by provider and service, and row counts by `ChargeCategory`.
- Exported public Python API (`validate_file`, `validate_rows`, `inspect_file`, `load_rows`, `Issue`, `ValidationReport`) with PEP 561 `py.typed` marker.
- Zero runtime dependencies (Python 3.9+ stdlib only).
