"""Command-line interface for focus-lint."""

from __future__ import annotations

import argparse
import json
import sys

from focus_lint import __version__
from focus_lint.validator import Issue, inspect_file, validate_file


def _escape_gh(value: str) -> str:
    return value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _escape_gh_prop(value: str) -> str:
    return _escape_gh(value).replace(":", "%3A").replace(",", "%2C")


def _format_github_annotation(path: str, issue: Issue) -> str:
    level = "error" if issue.severity == "ERROR" else "warning"
    props = [f"file={_escape_gh_prop(path)}"]
    if issue.row is not None:
        # Row 1 in data maps to line 2 in CSV files with a header row; keep exact row in message.
        props.append(f"title={_escape_gh_prop(f'focus-lint: {issue.rule}')}")
    else:
        props.append(f"title={_escape_gh_prop(f'focus-lint: {issue.rule}')}")
    loc = f"row {issue.row}" if issue.row is not None else "schema"
    col = f" [{issue.column}]" if issue.column else ""
    msg = _escape_gh(f"({loc}{col}) {issue.message}")
    return f"::{level} {','.join(props)}::{msg}"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="focus-lint",
        description="Validate and inspect FinOps FOCUS billing exports (CSV, JSON, NDJSON).",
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
                    print(_format_github_annotation(report.path, issue))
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
    except (FileNotFoundError, ValueError, TypeError, OSError) as exc:
        print(f"ERROR | {exc}", file=sys.stderr)
        return 2

    return 2


if __name__ == "__main__":
    sys.exit(main())
