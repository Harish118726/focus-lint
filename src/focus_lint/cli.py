"""Command-line interface for focus-lint."""

from __future__ import annotations

import argparse
import json
import sys

from focus_lint import __version__
from focus_lint.anomalies import (
    DEFAULT_GROUP_BY,
    Anomaly,
    detect_anomalies,
    format_markdown,
)
from focus_lint.validator import Issue, inspect_file, validate_file


def _escape_gh(value: str) -> str:
    return value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _escape_gh_prop(value: str) -> str:
    return _escape_gh(value).replace(":", "%3A").replace(",", "%2C")


def _format_github_issue(path: str, issue: Issue) -> str:
    level = "error" if issue.severity == "ERROR" else "warning"
    props = [
        f"file={_escape_gh_prop(path)}",
        f"title={_escape_gh_prop(f'focus-lint: {issue.rule}')}",
    ]
    loc = f"row {issue.row}" if issue.row is not None else "schema"
    col = f" [{issue.column}]" if issue.column else ""
    msg = _escape_gh(f"({loc}{col}) {issue.message}")
    return f"::{level} {','.join(props)}::{msg}"


def _format_github_anomaly(path: str, anomaly: Anomaly) -> str:
    level = "error" if anomaly.severity in {"HIGH", "CRITICAL"} else "warning"
    props = [
        f"file={_escape_gh_prop(path)}",
        f"title={_escape_gh_prop(f'focus-lint: {anomaly.rule} ({anomaly.severity})')}",
    ]
    entity = " / ".join(v for v in anomaly.dimensions.values() if v)
    pct = f" ({anomaly.pct_change:+.1f}%)" if anomaly.pct_change is not None else ""
    msg = _escape_gh(
        f"[{anomaly.date}] {entity} | driver={anomaly.driver} "
        f"actual=${anomaly.actual_cost:.2f} base=${anomaly.expected_baseline:.2f} "
        f"delta=+${anomaly.delta_usd:.2f}{pct} score={anomaly.score:.2f}"
    )
    return f"::{level} {','.join(props)}::{msg}"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="focus-lint",
        description="Validate, inspect, and detect cost anomalies in FinOps FOCUS billing exports.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    val_p = sub.add_parser(
        "validate",
        help="Validate a FOCUS export against schema and data-quality rules.",
    )
    val_p.add_argument("file", help="Path to CSV, JSON, or NDJSON export file.")
    val_p.add_argument(
        "--format",
        choices=("text", "json", "github"),
        default="text",
        help="Output format (default: text).",
    )
    val_p.add_argument(
        "--strict",
        action="store_true",
        help="Fail with exit code 1 on warnings as well as errors.",
    )

    insp_p = sub.add_parser("inspect", help="Print cost, provider, and charge-category summary.")
    insp_p.add_argument("file", help="Path to CSV, JSON, or NDJSON export file.")
    insp_p.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        help="Output format (default: text).",
    )

    anom_p = sub.add_parser(
        "anomalies",
        help="Detect spend spikes, unit-price jumps, and new entities.",
    )
    anom_p.add_argument("file", help="Path to CSV, JSON, or NDJSON export file.")
    anom_p.add_argument(
        "--metric", choices=("EffectiveCost", "BilledCost"), default="EffectiveCost"
    )
    anom_p.add_argument(
        "--group-by",
        default=",".join(DEFAULT_GROUP_BY),
        help="Comma-separated FOCUS columns to segment by.",
    )
    anom_p.add_argument("--method", choices=("mad", "zscore"), default="mad")
    anom_p.add_argument(
        "--threshold",
        type=float,
        default=3.5,
        help="Score threshold (MAD or Z-score).",
    )
    anom_p.add_argument(
        "--min-delta-usd",
        type=float,
        default=50.0,
        help="Minimum dollar delta to alert.",
    )
    anom_p.add_argument(
        "--min-pct-change",
        type=float,
        default=20.0,
        help="Minimum percent jump to alert.",
    )
    anom_p.add_argument(
        "--min-new-entity-usd",
        type=float,
        default=25.0,
        help="Cold-start entity spend floor.",
    )
    anom_p.add_argument(
        "--lookback-days",
        type=int,
        default=1,
        help="Number of latest dates to evaluate.",
    )
    anom_p.add_argument(
        "--min-history-samples",
        type=int,
        default=4,
        help="Minimum historical observations required before statistical scoring.",
    )
    anom_p.add_argument(
        "--include-non-usage",
        action="store_true",
        help="Include Credit/Tax/Purchase/Adjustment rows.",
    )
    anom_p.add_argument(
        "--policy",
        default=None,
        help="Optional JSON policy file for thresholds/suppressions.",
    )
    anom_p.add_argument(
        "--format",
        choices=("text", "json", "markdown", "github"),
        default="text",
        help="Output format (default: text).",
    )
    anom_p.add_argument(
        "--fail-on",
        choices=("low", "medium", "high", "critical"),
        default=None,
        help="Exit with code 1 if any anomaly meets or exceeds this severity.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)

    try:
        if args.command == "validate":
            report = validate_file(args.file)
            if args.format == "json":
                print(json.dumps(report.to_dict(), indent=2))
            elif args.format == "github":
                for issue in report.issues:
                    print(_format_github_issue(report.path, issue))
                status = "PASS" if report.passed(strict=args.strict) else "FAIL"
                print(
                    f"{status} | {report.path} | rows={report.row_count} "
                    f"errors={report.error_count} warnings={report.warning_count}"
                )
            else:
                status = "PASS" if report.passed(strict=args.strict) else "FAIL"
                print(
                    f"{status} | {report.path} | rows={report.row_count} "
                    f"errors={report.error_count} warnings={report.warning_count}"
                )
                for issue in report.issues:
                    loc = f"row {issue.row}" if issue.row is not None else "schema"
                    col = f" [{issue.column}]" if issue.column else ""
                    print(f"  {issue.severity:5s} ({loc}{col}) {issue.rule}: {issue.message}")
            return 0 if report.passed(strict=args.strict) else 1

        if args.command == "inspect":
            summary = inspect_file(args.file)
            if args.format == "json":
                print(json.dumps(summary, indent=2))
            else:
                print(f"Summary | {summary['path']} | rows={summary['rows']}")
                if summary["currencies"]:
                    print(f"  Currencies:          {', '.join(summary['currencies'])}")
                print(f"  Total BilledCost:    {summary['total_billed_cost']:.4f}")
                print(f"  Total EffectiveCost: {summary['total_effective_cost']:.4f}")
                print("  EffectiveCost by Provider:")
                for prov, val in summary["effective_cost_by_provider"].items():
                    print(f"    - {prov}: {val:.4f}")
                print("  Rows by ChargeCategory:")
                for cat, cnt in summary["rows_by_charge_category"].items():
                    print(f"    - {cat}: {cnt}")
            return 0

        if args.command == "anomalies":
            group_cols = tuple(c.strip() for c in args.group_by.split(",") if c.strip())
            report = detect_anomalies(
                path=args.file,
                metric=args.metric,
                group_by=group_cols,
                method=args.method,
                threshold=args.threshold,
                min_delta_usd=args.min_delta_usd,
                min_pct_change=args.min_pct_change,
                min_new_entity_usd=args.min_new_entity_usd,
                include_non_usage=args.include_non_usage,
                lookback_days=args.lookback_days,
                policy_path=args.policy,
                min_history_samples=args.min_history_samples,
            )
            if args.format == "json":
                print(json.dumps(report.to_dict(), indent=2))
            elif args.format == "markdown":
                print(format_markdown(report))
            elif args.format == "github":
                for warning in report.warnings:
                    print(
                        f"::warning file={_escape_gh_prop(report.path)},"
                        f"title=focus-lint%3A%20mixed_currencies::{_escape_gh(warning)}"
                    )
                for anomaly in report.anomalies:
                    print(_format_github_anomaly(report.path, anomaly))
                print(
                    f"ANOMALIES | {report.path} | dates={','.join(report.target_dates)} "
                    f"found={len(report.anomalies)} suppressed={report.suppressed_count} "
                    f"excluded_non_usage={report.rows_excluded_non_usage}"
                )
            else:
                print(
                    f"ANOMALIES | {report.path} | dates={','.join(report.target_dates)} "
                    f"found={len(report.anomalies)} suppressed={report.suppressed_count} "
                    f"excluded_non_usage={report.rows_excluded_non_usage}"
                )
                for warning in report.warnings:
                    print(f"  WARN     {warning}")
                for a in report.anomalies:
                    entity = " / ".join(v for v in a.dimensions.values() if v)
                    pct = f" ({a.pct_change:+.1f}%)" if a.pct_change is not None else ""
                    top = (
                        ", ".join(
                            f"{r['resource_id']}=${r['cost']:.2f}" for r in a.top_resource_ids
                        )
                        if a.top_resource_ids
                        else "n/a"
                    )
                    print(
                        f"  {a.severity:8s} [{a.date}] {entity} | "
                        f"rule={a.rule} driver={a.driver} | "
                        f"actual=${a.actual_cost:.2f} base=${a.expected_baseline:.2f} "
                        f"delta=+${a.delta_usd:.2f}{pct} score={a.score:.2f} "
                        f"({a.baseline_type}, n={a.baseline_samples}) | top={top}"
                    )
            return 1 if report.exceeds_threshold(args.fail_on) else 0
    except (FileNotFoundError, ValueError, TypeError, OSError) as exc:
        print(f"ERROR | {exc}", file=sys.stderr)
        return 2

    return 2


if __name__ == "__main__":
    sys.exit(main())
