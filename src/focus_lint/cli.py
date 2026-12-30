"""Command-line interface for focus-lint."""

from __future__ import annotations

import argparse
import json
import sys
import webbrowser
from pathlib import Path

from focus_lint import __version__
from focus_lint.anomalies import (
    DEFAULT_GROUP_BY,
    Anomaly,
    detect_anomalies,
    format_markdown,
)
from focus_lint.dashboard import write_dashboard
from focus_lint.fx import FxRates, fetch_live_rates, resolve_fx, save_fx_rates
from focus_lint.governance import (
    TIER_PRESETS,
    check_tag_coverage,
    diff_exports,
    forecast_spend,
    init_config,
    load_config,
)
from focus_lint.normalizer import SUPPORTED_PROVIDERS, normalize_file
from focus_lint.sarif import anomaly_report_to_sarif, validation_report_to_sarif
from focus_lint.validator import DEFAULT_MAX_ISSUES, Issue, inspect_file, validate_file
from focus_lint.webhooks import format_discord_payload, format_slack_payload


def _default_demo_paths() -> tuple[Path, Path | None]:
    repo_root = Path(__file__).resolve().parent.parent.parent
    sample = repo_root / "examples" / "sample_enterprise_45d.csv"
    policy = repo_root / "examples" / "sample_policy.json"
    if sample.is_file():
        return sample, (policy if policy.is_file() else None)
    cwd_sample = Path.cwd() / "examples" / "sample_enterprise_45d.csv"
    cwd_policy = Path.cwd() / "examples" / "sample_policy.json"
    if cwd_sample.is_file():
        return cwd_sample, (cwd_policy if cwd_policy.is_file() else None)
    raise FileNotFoundError(
        "No input file specified and examples/sample_enterprise_45d.csv was not found. "
        "Pass a file path: focus-lint run <file.csv>"
    )


def _add_fx_args(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--base-currency",
        default=None,
        help="Target ISO-4217 reporting currency (e.g. USD, INR, EUR, JPY).",
    )
    p.add_argument(
        "--fx-live",
        action="store_true",
        help="Fetch live exchange rates (keyless open.er-api.com with local 12h cache).",
    )
    p.add_argument(
        "--fx-rates",
        default=None,
        help="Path to offline FX snapshot JSON file.",
    )


def _run_pipeline(
    input_path: Path,
    output_path: str | Path,
    cfg: dict[str, object],
    metric: str | None = None,
    policy_path: str | Path | None = None,
    budget_usd: float | None = None,
    required_tags: tuple[str, ...] | None = None,
    open_browser: bool = False,
    base_currency: str | None = None,
    fx: FxRates | None = None,
) -> int:
    resolved_metric = str(metric or cfg.get("metric", "EffectiveCost"))
    cfg_budget = cfg.get("budget_usd")
    resolved_budget = (
        budget_usd
        if budget_usd is not None
        else (float(cfg_budget) if isinstance(cfg_budget, (int, float)) else None)
    )
    if required_tags is not None:
        resolved_tags = required_tags
    else:
        raw_tags = cfg.get("required_tags", ["env", "team"])
        resolved_tags = (
            tuple(str(t) for t in raw_tags) if isinstance(raw_tags, list) else ("env", "team")
        )

    val_rep = validate_file(input_path)
    anom_rep = detect_anomalies(
        input_path,
        metric=resolved_metric,
        policy_path=policy_path,
        base_currency=base_currency,
        fx=fx,
    )
    out = write_dashboard(
        input_path=input_path,
        output_path=output_path,
        metric=resolved_metric,
        policy_path=policy_path,
        budget_usd=resolved_budget,
        required_tags=resolved_tags,
        base_currency=base_currency,
        fx=fx,
    )
    size_kb = out.stat().st_size / 1024.0
    fx_tag = f" fx={fx.source}({base_currency or fx.base})" if fx is not None else ""
    print(
        f"RUN | {input_path} | rows={val_rep.row_count} "
        f"errors={val_rep.error_count} warnings={val_rep.warning_count} "
        f"anomalies={len(anom_rep.anomalies)} suppressed={anom_rep.suppressed_count}{fx_tag}"
    )
    print(f"DASHBOARD | wrote {out.resolve()} ({size_kb:.1f} KB)")
    if open_browser:
        webbrowser.open(out.resolve().as_uri())
    return 0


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
        description=(
            "Validate, normalize, govern, detect anomalies, and render offline dashboards "
            "for FinOps FOCUS billing exports. Running with no arguments executes the "
            "full pipeline on the sample export and outputs focus-dashboard.html."
        ),
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--output",
        default=None,
        help=(
            "Dashboard HTML output path when running with no subcommand "
            "(default: focus-dashboard.html)."
        ),
    )
    parser.add_argument(
        "--open",
        action="store_true",
        help="Open the generated dashboard in the default browser.",
    )
    _add_fx_args(parser)
    sub = parser.add_subparsers(dest="command", required=False)

    # run (explicit alias for end-to-end pipeline -> dashboard)
    run_p = sub.add_parser(
        "run",
        help="Run validation, anomaly detection, and render focus-dashboard.html.",
    )
    run_p.add_argument("file", nargs="?", default=None, help="FOCUS export path (optional).")
    run_p.add_argument("--output", default="focus-dashboard.html", help="Output HTML path.")
    run_p.add_argument("--metric", choices=("EffectiveCost", "BilledCost"), default=None)
    run_p.add_argument("--policy", default=None, help="Optional JSON policy file.")
    run_p.add_argument("--budget-usd", type=float, default=None, help="Monthly budget in USD.")
    run_p.add_argument("--required-tags", default=None, help="Comma-separated tag keys.")
    run_p.add_argument("--open", action="store_true", help="Open generated dashboard in browser.")
    _add_fx_args(run_p)

    # validate
    val_p = sub.add_parser("validate", help="Validate a FOCUS export against schema rules.")
    val_p.add_argument("file", help="Path to CSV, JSON, or NDJSON export file.")
    val_p.add_argument(
        "--format",
        choices=("text", "json", "github", "sarif"),
        default="text",
        help="Output format (default: text).",
    )
    val_p.add_argument(
        "--strict",
        action="store_true",
        default=None,
        help="Fail with exit code 1 on warnings as well as errors.",
    )
    val_p.add_argument(
        "--max-issues",
        type=int,
        default=DEFAULT_MAX_ISSUES,
        help=(
            f"Cap stored per-row issues to bound memory (default: {DEFAULT_MAX_ISSUES}; "
            "0 = unlimited)."
        ),
    )

    # inspect
    insp_p = sub.add_parser("inspect", help="Print cost, provider, and charge-category summary.")
    insp_p.add_argument("file", help="Path to CSV, JSON, or NDJSON export file.")
    insp_p.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        help="Output format (default: text).",
    )
    _add_fx_args(insp_p)

    # anomalies
    anom_p = sub.add_parser(
        "anomalies",
        help="Detect spend spikes, unit-price jumps, and new entities.",
    )
    anom_p.add_argument("file", help="Path to CSV, JSON, or NDJSON export file.")
    anom_p.add_argument("--metric", choices=("EffectiveCost", "BilledCost"), default=None)
    anom_p.add_argument(
        "--group-by",
        default=",".join(DEFAULT_GROUP_BY),
        help="Comma-separated FOCUS columns to segment by.",
    )
    anom_p.add_argument("--method", choices=("mad", "zscore"), default="mad")
    anom_p.add_argument("--threshold", type=float, default=None, help="Score threshold.")
    anom_p.add_argument("--min-delta-usd", type=float, default=None, help="Min dollar delta.")
    anom_p.add_argument("--min-pct-change", type=float, default=None, help="Min percent jump.")
    anom_p.add_argument(
        "--min-new-entity-usd", type=float, default=None, help="Cold-start spend floor."
    )
    anom_p.add_argument("--lookback-days", type=int, default=1, help="Latest dates to evaluate.")
    anom_p.add_argument("--min-history-samples", type=int, default=4, help="Min baseline samples.")
    anom_p.add_argument(
        "--include-non-usage", action="store_true", help="Include Credit/Tax/Purchase/Adjustment."
    )
    anom_p.add_argument("--policy", default=None, help="Optional JSON policy file.")
    anom_p.add_argument(
        "--format",
        choices=("text", "json", "markdown", "github", "sarif", "slack", "discord"),
        default="text",
        help="Output format (default: text).",
    )
    anom_p.add_argument(
        "--fail-on",
        choices=("low", "medium", "high", "critical"),
        default=None,
        help="Exit with code 1 if any anomaly meets or exceeds this severity.",
    )
    _add_fx_args(anom_p)

    # init
    init_p = sub.add_parser("init", help="Create a starter .focus-lint.json config file.")
    init_p.add_argument(
        "--tier",
        choices=tuple(TIER_PRESETS.keys()),
        default="smb",
        help="FinOps governance maturity tier (default: smb).",
    )
    init_p.add_argument("--output", default=".focus-lint.json", help="Config output path.")
    init_p.add_argument("--force", action="store_true", help="Overwrite existing config file.")

    # forecast
    fc_p = sub.add_parser("forecast", help="Project 30-day spend run rate vs budget.")
    fc_p.add_argument("file", help="Path to CSV, JSON, or NDJSON export file.")
    fc_p.add_argument("--budget-usd", type=float, default=None, help="Monthly budget in USD.")
    fc_p.add_argument("--metric", choices=("EffectiveCost", "BilledCost"), default=None)
    fc_p.add_argument("--include-non-usage", action="store_true")
    fc_p.add_argument("--format", choices=("text", "json"), default="text")
    _add_fx_args(fc_p)

    # diff
    diff_p = sub.add_parser("diff", help="Compare baseline vs current FOCUS exports.")
    diff_p.add_argument("baseline", help="Baseline FOCUS export file.")
    diff_p.add_argument("current", help="Current FOCUS export file.")
    diff_p.add_argument("--metric", choices=("EffectiveCost", "BilledCost"), default=None)
    diff_p.add_argument("--min-delta-usd", type=float, default=0.0)
    diff_p.add_argument("--format", choices=("text", "json"), default="text")
    _add_fx_args(diff_p)

    # tags
    tags_p = sub.add_parser("tags", help="Measure row and spend tag allocation coverage.")
    tags_p.add_argument("file", help="Path to CSV, JSON, or NDJSON export file.")
    tags_p.add_argument("--required", default=None, help="Comma-separated required tag keys.")
    tags_p.add_argument("--min-coverage-pct", type=float, default=None)
    tags_p.add_argument("--metric", choices=("EffectiveCost", "BilledCost"), default=None)
    tags_p.add_argument("--format", choices=("text", "json"), default="text")
    _add_fx_args(tags_p)

    # normalize
    norm_p = sub.add_parser("normalize", help="Normalize raw GCP/AWS/Azure CSV to FOCUS v1.0 CSV.")
    norm_p.add_argument("file", help="Raw provider CSV export file.")
    norm_p.add_argument(
        "--provider",
        choices=SUPPORTED_PROVIDERS,
        default="auto",
        help="Cloud billing provider (default: auto).",
    )
    norm_p.add_argument("--output", required=True, help="Output FOCUS CSV path.")
    norm_p.add_argument("--format", choices=("text", "json"), default="text")

    # dashboard
    dash_p = sub.add_parser("dashboard", help="Generate air-gapped HTML FinOps Command Center.")
    dash_p.add_argument("file", help="Path to CSV, JSON, or NDJSON FOCUS export.")
    dash_p.add_argument("--output", default="focus-dashboard.html", help="Output HTML path.")
    dash_p.add_argument("--metric", choices=("EffectiveCost", "BilledCost"), default=None)
    dash_p.add_argument("--policy", default=None, help="Optional JSON policy file.")
    dash_p.add_argument("--budget-usd", type=float, default=None, help="Monthly budget in USD.")
    dash_p.add_argument(
        "--required-tags",
        default=None,
        help="Comma-separated required tag keys (default: env,team).",
    )
    _add_fx_args(dash_p)

    # fx
    fx_p = sub.add_parser("fx", help="Fetch and optionally save live ISO-4217 FX rates.")
    fx_p.add_argument("--base", default="USD", help="Base ISO-4217 currency code (default: USD).")
    fx_p.add_argument("--output", default=None, help="Optional path to save JSON snapshot.")
    fx_p.add_argument("--no-cache", action="store_true", help="Bypass local 12h FX cache.")
    fx_p.add_argument("--format", choices=("text", "json"), default="text")
    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        args = _build_parser().parse_args(argv)
        cfg = {} if args.command == "init" else load_config()

        if args.command is None:
            sample, policy = _default_demo_paths()
            base_curr, fx = resolve_fx(
                base_currency=args.base_currency,
                fx_live=args.fx_live,
                fx_rates_path=args.fx_rates,
            )
            return _run_pipeline(
                input_path=sample,
                output_path=args.output or "focus-dashboard.html",
                cfg=cfg,
                policy_path=policy,
                open_browser=args.open,
                base_currency=base_curr,
                fx=fx,
            )

        if args.command == "run":
            if args.file:
                in_path = Path(args.file)
                pol_path = args.policy
            else:
                in_path, default_pol = _default_demo_paths()
                pol_path = args.policy or default_pol
            req_tags = (
                tuple(t.strip() for t in args.required_tags.split(",") if t.strip())
                if args.required_tags is not None
                else None
            )
            base_curr, fx = resolve_fx(
                base_currency=args.base_currency,
                fx_live=args.fx_live,
                fx_rates_path=args.fx_rates,
            )
            return _run_pipeline(
                input_path=in_path,
                output_path=args.output,
                cfg=cfg,
                metric=args.metric,
                policy_path=pol_path,
                budget_usd=args.budget_usd,
                required_tags=req_tags,
                open_browser=args.open,
                base_currency=base_curr,
                fx=fx,
            )

        if args.command == "fx":
            fx = fetch_live_rates(base=args.base, use_cache=not args.no_cache)
            saved = save_fx_rates(fx, args.output) if args.output else None
            if args.format == "json":
                print(json.dumps(fx.to_dict(), indent=2))
            else:
                extra = f" saved={saved}" if saved else ""
                print(
                    f"FX | base={fx.base} currencies={len(fx.rates)} "
                    f"source={fx.source} date={fx.date}{extra}"
                )
            return 0

        if args.command == "validate":
            strict = bool(cfg.get("strict", False)) if args.strict is None else args.strict
            if args.max_issues < 0:
                print("ERROR | --max-issues must be >= 0.", file=sys.stderr)
                return 2
            report = validate_file(args.file, max_issues=args.max_issues)
            if args.format == "json":
                print(json.dumps(report.to_dict(), indent=2))
            elif args.format == "sarif":
                print(json.dumps(validation_report_to_sarif(report, __version__), indent=2))
            elif args.format == "github":
                for issue in report.issues:
                    print(_format_github_issue(report.path, issue))
                if report.truncated_issues > 0:
                    print(
                        f"::warning file={_escape_gh_prop(report.path)},"
                        f"title=focus-lint%3A%20issues_truncated::"
                        f"{report.truncated_issues} additional issue(s) omitted "
                        f"(--max-issues {args.max_issues})."
                    )
                status = "PASS" if report.passed(strict=strict) else "FAIL"
                print(
                    f"{status} | {report.path} | rows={report.row_count} "
                    f"errors={report.error_count} warnings={report.warning_count}"
                )
            else:
                status = "PASS" if report.passed(strict=strict) else "FAIL"
                print(
                    f"{status} | {report.path} | rows={report.row_count} "
                    f"errors={report.error_count} warnings={report.warning_count}"
                )
                for issue in report.issues:
                    loc = f"row {issue.row}" if issue.row is not None else "schema"
                    col = f" [{issue.column}]" if issue.column else ""
                    print(f"  {issue.severity:5s} ({loc}{col}) {issue.rule}: {issue.message}")
                if report.truncated_issues > 0:
                    print(
                        f"  WARN  (summary) issues_truncated: "
                        f"{report.truncated_issues} additional issue(s) omitted "
                        f"(--max-issues {args.max_issues}; pass --max-issues 0 for all)."
                    )
            return 0 if report.passed(strict=strict) else 1

        if args.command == "inspect":
            base_curr, fx = resolve_fx(
                base_currency=args.base_currency,
                fx_live=args.fx_live,
                fx_rates_path=args.fx_rates,
            )
            summary = inspect_file(args.file, base_currency=base_curr, fx=fx)
            if args.format == "json":
                print(json.dumps(summary, indent=2))
            else:
                print(f"Summary | {summary['path']} | rows={summary['rows']}")
                if summary["currencies"]:
                    print(f"  Currencies:          {', '.join(summary['currencies'])}")
                if summary.get("base_currency"):
                    fx_info = summary.get("fx")
                    fx_note = f" ({fx_info['source']} {fx_info['date']})" if fx_info else ""
                    print(f"  Reporting Currency:  {summary['base_currency']}{fx_note}")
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
            base_curr, fx = resolve_fx(
                base_currency=args.base_currency,
                fx_live=args.fx_live,
                fx_rates_path=args.fx_rates,
            )
            metric = args.metric or cfg.get("metric", "EffectiveCost")
            threshold = (
                args.threshold if args.threshold is not None else float(cfg.get("threshold", 3.5))
            )
            min_delta = (
                args.min_delta_usd
                if args.min_delta_usd is not None
                else float(cfg.get("min_delta_usd", 50.0))
            )
            min_pct = (
                args.min_pct_change
                if args.min_pct_change is not None
                else float(cfg.get("min_pct_change", 20.0))
            )
            min_new = (
                args.min_new_entity_usd
                if args.min_new_entity_usd is not None
                else float(cfg.get("min_new_entity_usd", 25.0))
            )
            fail_on = args.fail_on if args.fail_on is not None else cfg.get("fail_on")
            group_cols = tuple(c.strip() for c in args.group_by.split(",") if c.strip())
            report = detect_anomalies(
                path=args.file,
                metric=metric,
                group_by=group_cols,
                method=args.method,
                threshold=threshold,
                min_delta_usd=min_delta,
                min_pct_change=min_pct,
                min_new_entity_usd=min_new,
                include_non_usage=args.include_non_usage,
                lookback_days=args.lookback_days,
                policy_path=args.policy,
                min_history_samples=args.min_history_samples,
                base_currency=base_curr,
                fx=fx,
            )
            if args.format == "json":
                print(json.dumps(report.to_dict(), indent=2))
            elif args.format == "markdown":
                print(format_markdown(report))
            elif args.format == "sarif":
                print(json.dumps(anomaly_report_to_sarif(report, __version__), indent=2))
            elif args.format == "slack":
                print(json.dumps(format_slack_payload(report), indent=2))
            elif args.format == "discord":
                print(json.dumps(format_discord_payload(report), indent=2))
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
                sym = "$" if (report.base_currency in {None, "USD"}) else f"{report.base_currency} "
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
                            f"{r['resource_id']}={sym}{r['cost']:.2f}" for r in a.top_resource_ids
                        )
                        if a.top_resource_ids
                        else "n/a"
                    )
                    print(
                        f"  {a.severity:8s} [{a.date}] {entity} | "
                        f"rule={a.rule} driver={a.driver} | "
                        f"actual={sym}{a.actual_cost:.2f} base={sym}{a.expected_baseline:.2f} "
                        f"delta=+{sym}{a.delta_usd:.2f}{pct} score={a.score:.2f} "
                        f"({a.baseline_type}, n={a.baseline_samples}) | top={top}"
                    )
            return 1 if report.exceeds_threshold(fail_on) else 0

        if args.command == "init":
            out = init_config(tier=args.tier, output_path=args.output, force=args.force)
            print(f"INIT | created {out} (tier={args.tier})")
            return 0

        if args.command == "forecast":
            base_curr, fx = resolve_fx(
                base_currency=args.base_currency,
                fx_live=args.fx_live,
                fx_rates_path=args.fx_rates,
            )
            metric = args.metric or cfg.get("metric", "EffectiveCost")
            budget = args.budget_usd if args.budget_usd is not None else cfg.get("budget_usd")
            res = forecast_spend(
                args.file,
                budget_usd=budget,
                metric=metric,
                include_non_usage=args.include_non_usage,
                base_currency=base_curr,
                fx=fx,
            )
            if args.format == "json":
                print(json.dumps(res, indent=2))
            else:
                sym = (
                    "$"
                    if (res.get("base_currency") in {None, "USD"})
                    else f"{res['base_currency']} "
                )
                status = "PASS" if res["passed"] else "FAIL"
                print(
                    f"{status} | FORECAST | {res['path']} | days={res['days_observed']} "
                    f"daily_avg={sym}{res['daily_average']:.2f} "
                    f"projected_30d={sym}{res['projected_30d']:.2f} status={res['budget_status']}"
                )
                if res["budget_usd"] is not None:
                    print(
                        f"  Budget: {sym}{res['budget_usd']:.2f} | "
                        f"Utilization: {res['budget_utilization_pct']:.1f}% | "
                        f"Variance: {sym}{res['variance_usd']:+.2f}"
                    )
            return 0 if res["passed"] else 1

        if args.command == "diff":
            base_curr, fx = resolve_fx(
                base_currency=args.base_currency,
                fx_live=args.fx_live,
                fx_rates_path=args.fx_rates,
            )
            metric = args.metric or cfg.get("metric", "EffectiveCost")
            res = diff_exports(
                args.baseline,
                args.current,
                metric=metric,
                min_delta_usd=args.min_delta_usd,
                base_currency=base_curr,
                fx=fx,
            )
            if args.format == "json":
                print(json.dumps(res, indent=2))
            else:
                sym = (
                    "$"
                    if (res.get("base_currency") in {None, "USD"})
                    else f"{res['base_currency']} "
                )
                pct = (
                    f" ({res['net_pct_change']:+.1f}%)" if res["net_pct_change"] is not None else ""
                )
                print(
                    f"DIFF | {res['baseline_path']} -> {res['current_path']} | "
                    f"base={sym}{res['baseline_total']:.2f} curr={sym}{res['current_total']:.2f} "
                    f"delta={sym}{res['net_delta_usd']:+.2f}{pct}"
                )
                for p in res["by_provider"]:
                    print(f"  Provider {p['provider']}: {sym}{p['delta_usd']:+.2f}")
                for s in res["by_service"][:10]:
                    print(
                        f"  Service  {s['provider']} / {s['service']}: {sym}{s['delta_usd']:+.2f}"
                    )
            return 0

        if args.command == "tags":
            base_curr, fx = resolve_fx(
                base_currency=args.base_currency,
                fx_live=args.fx_live,
                fx_rates_path=args.fx_rates,
            )
            metric = args.metric or cfg.get("metric", "EffectiveCost")
            req_raw = args.required
            if req_raw is not None:
                req_tags = tuple(t.strip() for t in req_raw.split(",") if t.strip())
            else:
                req_tags = tuple(cfg.get("required_tags", ["env", "team"]))
            min_cov = (
                args.min_coverage_pct
                if args.min_coverage_pct is not None
                else float(cfg.get("min_tag_coverage_pct", 0.0))
            )
            res = check_tag_coverage(
                args.file,
                required_tags=req_tags,
                min_coverage_pct=min_cov,
                metric=metric,
                base_currency=base_curr,
                fx=fx,
            )
            if args.format == "json":
                print(json.dumps(res, indent=2))
            else:
                sym = (
                    "$"
                    if (res.get("base_currency") in {None, "USD"})
                    else f"{res['base_currency']} "
                )
                status = "PASS" if res["passed"] else "FAIL"
                print(
                    f"{status} | TAGS | {res['path']} | required={','.join(res['required_tags'])} "
                    f"row_cov={res['row_coverage_pct']:.1f}% "
                    f"spend_cov={res['spend_coverage_pct']:.1f}% "
                    f"untagged={sym}{res['untagged_spend']:.2f}"
                )
                for k, v in res["per_tag"].items():
                    print(
                        f"  - {k}: rows={v['row_coverage_pct']:.1f}% "
                        f"spend={v['spend_coverage_pct']:.1f}%"
                    )
            return 0 if res["passed"] else 1

        if args.command == "normalize":
            res = normalize_file(args.file, args.output, provider=args.provider)
            if args.format == "json":
                print(json.dumps(res, indent=2))
            else:
                print(
                    f"NORMALIZED | {res['input_path']} -> {res['output_path']} | "
                    f"provider={res['provider']} rows={res['rows_written']}"
                )
            return 0

        if args.command == "dashboard":
            base_curr, fx = resolve_fx(
                base_currency=args.base_currency,
                fx_live=args.fx_live,
                fx_rates_path=args.fx_rates,
            )
            metric = args.metric or cfg.get("metric", "EffectiveCost")
            budget = args.budget_usd if args.budget_usd is not None else cfg.get("budget_usd")
            if args.required_tags is not None:
                req_tags = tuple(t.strip() for t in args.required_tags.split(",") if t.strip())
            else:
                req_tags = tuple(cfg.get("required_tags", ["env", "team"]))
            out = write_dashboard(
                input_path=args.file,
                output_path=args.output,
                metric=metric,
                policy_path=args.policy,
                budget_usd=budget,
                required_tags=req_tags,
                base_currency=base_curr,
                fx=fx,
            )
            size_kb = out.stat().st_size / 1024.0
            print(f"DASHBOARD | wrote {out} ({size_kb:.1f} KB)")
            return 0
    except (FileExistsError, FileNotFoundError, ValueError, TypeError, OSError) as exc:
        print(f"ERROR | {exc}", file=sys.stderr)
        return 2

    return 2


if __name__ == "__main__":
    sys.exit(main())
