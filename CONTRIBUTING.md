# Contributing to `focus-lint`

Contributions are welcome — especially new FOCUS schema rules, provider mapping presets (GCP, AWS, Azure, OCI), and anonymized edge-case test fixtures.

Please follow our [Code of Conduct](CODE_OF_CONDUCT.md) in all interactions.

## Local Setup

Requires Python 3.9+.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

## Verification Checks

Before opening a pull request, run:

```bash
python3 -m compileall -q src tests
ruff check src tests
ruff format --check src tests
pytest -v
```

## Design Principles

- **Zero runtime dependencies:** `src/focus_lint/` uses only the Python 3.9+ standard library.
- **Offline & safe by default:** Never make network calls, require cloud credentials, or execute untrusted data.
- **Anonymized fixtures only:** Never commit real cloud billing exports, account IDs, or resource secrets to `examples/` or `tests/`.

## Good First Contributions

- Add new FOCUS v1.x column and enum checks in `src/focus_lint/validator.py`.
- Add provider-specific normalization presets (GCP BigQuery export, AWS CUR, Azure Cost Management -> FOCUS).
- Add anonymized sample exports (including edge cases like Azure/OCI rows, Tax/Adjustment/Purchase rows) under `examples/`.
- Add SARIF output format (`--format sarif`) for GitHub Code Scanning.
