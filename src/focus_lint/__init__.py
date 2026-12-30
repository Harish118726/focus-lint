"""FinOps FOCUS billing validator, normalizer, governance, anomaly detector, and dashboard."""

from __future__ import annotations

from focus_lint.anomalies import (
    DEFAULT_GROUP_BY,
    SEVERITY_ORDER,
    Anomaly,
    AnomalyReport,
    detect_anomalies,
    detect_anomalies_from_rows,
    format_markdown,
)
from focus_lint.dashboard import build_dashboard_html, write_dashboard
from focus_lint.governance import (
    TIER_PRESETS,
    check_tag_coverage,
    diff_exports,
    find_config,
    forecast_spend,
    init_config,
    load_config,
    parse_tags_dict,
)
from focus_lint.normalizer import (
    FOCUS_COLUMNS,
    SUPPORTED_PROVIDERS,
    detect_provider,
    normalize_file,
)
from focus_lint.sarif import anomaly_report_to_sarif, validation_report_to_sarif
from focus_lint.validator import (
    RECOMMENDED_COLUMNS,
    REQUIRED_COLUMNS,
    VALID_CHARGE_CATEGORIES,
    Issue,
    ValidationReport,
    inspect_file,
    iter_rows,
    load_rows,
    sanitize_cell,
    validate_file,
    validate_rows,
)
from focus_lint.webhooks import format_discord_payload, format_slack_payload

__version__ = "0.3.0"

__all__ = [
    "DEFAULT_GROUP_BY",
    "FOCUS_COLUMNS",
    "RECOMMENDED_COLUMNS",
    "REQUIRED_COLUMNS",
    "SEVERITY_ORDER",
    "SUPPORTED_PROVIDERS",
    "TIER_PRESETS",
    "VALID_CHARGE_CATEGORIES",
    "Anomaly",
    "AnomalyReport",
    "Issue",
    "ValidationReport",
    "__version__",
    "anomaly_report_to_sarif",
    "build_dashboard_html",
    "check_tag_coverage",
    "detect_anomalies",
    "detect_anomalies_from_rows",
    "detect_provider",
    "diff_exports",
    "find_config",
    "forecast_spend",
    "format_discord_payload",
    "format_markdown",
    "format_slack_payload",
    "init_config",
    "inspect_file",
    "iter_rows",
    "load_config",
    "load_rows",
    "normalize_file",
    "parse_tags_dict",
    "sanitize_cell",
    "validate_file",
    "validate_rows",
    "validation_report_to_sarif",
    "write_dashboard",
]
