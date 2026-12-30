# Contributing to `focus-lint`

Contributions are welcome — especially new FOCUS schema rules, provider mapping presets (GCP, AWS, Azure, OCI), anomaly detection improvements, dashboard enhancements, and anonymized edge-case test fixtures.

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
python3 -m compileall -q src tests scripts benchmarks
ruff check src tests scripts benchmarks
ruff format --check src tests scripts benchmarks
pytest -v
python3 scripts/benchmark.py --sizes 1000,10000
```

## Design Principles

- **Zero runtime dependencies:** `src/focus_lint/` uses only the Python 3.9+ standard library.
- **Air-gapped dashboards:** Zero external CDNs, fonts, JS/CSS libraries, or network calls. Target `< 95 KB`.
- **Offline & safe by default:** Neutralize CSV formula injection (`sanitize_cell`) and escape embedded JSON (`_safe_json`).
- **Anonymized fixtures only:** Never commit real cloud billing exports, account IDs, or resource secrets to `examples/` or `tests/`.
- **Measured benchmarks only:** Measure with `time.perf_counter()` and `tracemalloc`. Never fabricate metrics.
