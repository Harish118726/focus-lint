"""Enterprise-grade anomaly detection engine for FinOps FOCUS exports (stdlib only)."""

from __future__ import annotations

import json
import math
import statistics
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from focus_lint.fx import FxRates, convert_amount
from focus_lint.validator import _parse_decimal, _parse_iso, _read_csv_columns, iter_rows

SEVERITY_ORDER = {"LOW": 1, "MEDIUM": 2, "HIGH": 3, "CRITICAL": 4}
DEFAULT_GROUP_BY = ("ProviderName", "ServiceName", "SubAccountId", "RegionId")
_MAD_CONSISTENCY = 0.6745
_DRIVER_MOVE_THRESHOLD = 0.15


@dataclass
class Anomaly:
    date: str
    dimensions: dict[str, str]
    rule: str  # "mad_spike" | "zscore_spike" | "flat_baseline_break" | "new_entity"
    severity: str  # "LOW" | "MEDIUM" | "HIGH" | "CRITICAL"
    actual_cost: float
    expected_baseline: float
    delta_usd: float
    pct_change: float | None
    score: float
    driver: str  # "volume" | "unit_price" | "mixed" | "unknown"
    baseline_samples: int
    baseline_type: str  # "day_of_week" | "rolling" | "cold_start"
    top_resource_ids: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "date": self.date,
            "dimensions": self.dimensions,
            "rule": self.rule,
            "severity": self.severity,
            "actual_cost": round(self.actual_cost, 4),
            "expected_baseline": round(self.expected_baseline, 4),
            "delta_usd": round(self.delta_usd, 4),
            "pct_change": round(self.pct_change, 2) if self.pct_change is not None else None,
            "score": round(self.score, 2),
            "driver": self.driver,
            "baseline_samples": self.baseline_samples,
            "baseline_type": self.baseline_type,
            "top_resource_ids": self.top_resource_ids,
        }


@dataclass
class AnomalyReport:
    path: str
    metric: str
    method: str
    rows_scanned: int
    rows_used: int
    rows_excluded_non_usage: int
    target_dates: list[str]
    suppressed_count: int
    anomalies: list[Anomaly] = field(default_factory=list)
    currencies: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    base_currency: str | None = None
    fx: dict[str, Any] | None = None
    fx_unconverted_currencies: list[str] = field(default_factory=list)

    def highest_severity(self) -> str | None:
        if not self.anomalies:
            return None
        return max(self.anomalies, key=lambda a: SEVERITY_ORDER[a.severity]).severity

    def exceeds_threshold(self, fail_on: str | None) -> bool:
        if not fail_on or not self.anomalies:
            return False
        limit = SEVERITY_ORDER[fail_on.upper()]
        return any(SEVERITY_ORDER[a.severity] >= limit for a in self.anomalies)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "path": self.path,
            "metric": self.metric,
            "method": self.method,
            "currencies": self.currencies,
            "rows_scanned": self.rows_scanned,
            "rows_used": self.rows_used,
            "rows_excluded_non_usage": self.rows_excluded_non_usage,
            "target_dates": self.target_dates,
            "anomaly_count": len(self.anomalies),
            "suppressed_count": self.suppressed_count,
            "highest_severity": self.highest_severity(),
            "warnings": self.warnings,
            "anomalies": [a.to_dict() for a in self.anomalies],
        }
        if self.base_currency is not None:
            out["base_currency"] = self.base_currency
            out["fx_unconverted_currencies"] = self.fx_unconverted_currencies
            if self.fx is not None:
                out["fx"] = self.fx
        return out


def _extract_date(raw: Any) -> date | None:
    """Parse an ISO-8601 timestamp or YYYY-MM-DD string to a date (Python 3.9+ safe)."""
    text = str(raw if raw is not None else "").strip()
    if not text:
        return None
    dt = _parse_iso(text)
    if dt is not None:
        return dt.date()
    if len(text) >= 10:
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            return None
    return None


def _classify_severity(delta_usd: float, score: float, rule: str) -> str:
    if rule == "new_entity":
        if delta_usd >= 500:
            return "CRITICAL"
        if delta_usd >= 200:
            return "HIGH"
        if delta_usd >= 75:
            return "MEDIUM"
        return "LOW"
    if delta_usd >= 500 or (delta_usd >= 250 and score >= 6.0):
        return "CRITICAL"
    if delta_usd >= 200 or score >= 5.0:
        return "HIGH"
    if delta_usd >= 100:
        return "MEDIUM"
    return "LOW"


def _attribute_driver(
    actual_cost: float,
    actual_qty: float,
    base_costs: list[float],
    base_qtys: list[float],
    mixed_units: bool = False,
) -> str:
    if mixed_units or actual_qty <= 0 or not base_qtys or len(base_qtys) != len(base_costs):
        return "unknown"
    valid_pairs = [(c, q) for c, q in zip(base_costs, base_qtys) if q > 0 and c >= 0]
    if not valid_pairs:
        return "unknown"
    base_qty = statistics.median(q for _, q in valid_pairs)
    base_unit_price = statistics.median(c / q for c, q in valid_pairs)
    if base_qty <= 0 or base_unit_price <= 0:
        return "unknown"

    actual_unit_price = actual_cost / actual_qty
    vol_pct = (actual_qty - base_qty) / base_qty
    price_pct = (actual_unit_price - base_unit_price) / base_unit_price

    vol_moved = vol_pct >= _DRIVER_MOVE_THRESHOLD
    price_moved = price_pct >= _DRIVER_MOVE_THRESHOLD
    if vol_moved and price_moved:
        return "mixed"
    if vol_moved:
        return "volume"
    if price_moved:
        return "unit_price"
    return "unknown"


def _is_suppressed(
    target_date: str,
    dimensions: dict[str, str],
    suppressions: list[dict[str, Any]],
) -> bool:
    for rule in suppressions:
        match_keys = 0
        match = True
        for key, val in rule.items():
            if key == "reason":
                continue
            match_keys += 1
            if key == "date":
                if str(val) != target_date:
                    match = False
                    break
            elif key == "date_from":
                if target_date < str(val):
                    match = False
                    break
            elif key in {"date_to", "expires_on"}:
                if target_date > str(val):
                    match = False
                    break
            elif str(dimensions.get(key, "")).lower() != str(val).lower():
                match = False
                break
        if match_keys > 0 and match:
            return True
    return False


def _as_non_negative_float(name: str, value: Any) -> float:
    if isinstance(value, bool):
        raise TypeError(f"{name} must be a non-negative number.")
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a non-negative number.") from exc
    if not math.isfinite(num) or num < 0:
        raise ValueError(f"{name} must be a non-negative finite number.")
    return num


def _load_policy(policy_path: str | Path | None) -> dict[str, Any]:
    if not policy_path:
        return {}
    p = Path(policy_path)
    if not p.exists():
        raise FileNotFoundError(f"Policy file not found: {p}")
    with p.open("r", encoding="utf-8") as fh:
        try:
            data = json.load(fh)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON in policy file {p}: {exc}") from exc
    if not isinstance(data, dict):
        raise TypeError("Policy file must be a JSON object.")
    suppressions = data.get("suppressions", [])
    if not isinstance(suppressions, list) or any(not isinstance(r, dict) for r in suppressions):
        raise TypeError("Policy 'suppressions' must be a JSON array of objects.")
    return data


def score_anomalies_from_aggregates(
    *,
    path: str,
    metric: str,
    group_by: tuple[str, ...],
    method: str,
    threshold: float,
    min_delta_usd: float,
    min_pct_change: float,
    min_new_entity_usd: float,
    lookback_days: int,
    min_history_samples: int,
    suppressions: list[dict[str, Any]],
    daily_cost: dict[tuple[str, ...], dict[date, Decimal]],
    daily_qty: dict[tuple[str, ...], dict[date, Decimal]],
    group_units: dict[tuple[str, ...], set[str]],
    daily_resources: dict[tuple[str, ...], dict[date, dict[str, Decimal]]],
    all_dates: set[date],
    currencies: set[str],
    rows_scanned: int,
    rows_used: int,
    rows_excluded_non_usage: int,
    base_currency: str | None = None,
    fx: FxRates | None = None,
    unconverted_currencies: set[str] | None = None,
) -> AnomalyReport:
    """Score anomalies from pre-aggregated daily maps (shared with single-pass dashboard)."""
    zero = Decimal(0)
    sorted_currencies = sorted(currencies)
    unconv = sorted(unconverted_currencies or ())
    warnings: list[str] = []
    if unconv:
        warnings.append(
            f"FX rates missing for {', '.join(unconv)}; those rows were left unconverted."
        )
    elif len(sorted_currencies) > 1 and fx is None:
        warnings.append(
            f"Multiple billing currencies detected ({', '.join(sorted_currencies)}); "
            "costs are aggregated without FX conversion."
        )

    fx_meta = {"base": fx.base, "date": fx.date, "source": fx.source} if fx is not None else None
    target_curr = (base_currency or (fx.base if fx is not None else "")).upper() or None

    sorted_dates = sorted(all_dates)
    if not sorted_dates:
        return AnomalyReport(
            path=path,
            metric=metric,
            method=method,
            rows_scanned=rows_scanned,
            rows_used=rows_used,
            rows_excluded_non_usage=rows_excluded_non_usage,
            target_dates=[],
            suppressed_count=0,
            currencies=sorted_currencies,
            warnings=warnings,
            base_currency=target_curr if (fx is not None or base_currency) else None,
            fx=fx_meta,
            fx_unconverted_currencies=unconv,
        )

    target_date_objs = sorted_dates[-lookback_days:]
    report = AnomalyReport(
        path=path,
        metric=metric,
        method=method,
        rows_scanned=rows_scanned,
        rows_used=rows_used,
        rows_excluded_non_usage=rows_excluded_non_usage,
        target_dates=[d.isoformat() for d in target_date_objs],
        suppressed_count=0,
        currencies=sorted_currencies,
        warnings=warnings,
        base_currency=target_curr if (fx is not None or base_currency) else None,
        fx=fx_meta,
        fx_unconverted_currencies=unconv,
    )

    for key, series in sorted(daily_cost.items()):
        dimensions = dict(zip(group_by, key))
        qty_series = daily_qty.get(key, {})
        mixed_units = len(group_units.get(key, set())) > 1
        sorted_series_dates = sorted(series.keys())

        for t_dt in target_date_objs:
            if t_dt not in series:
                continue
            actual = float(series[t_dt])
            history_dates = [d for d in sorted_series_dates if d < t_dt]

            res_map = daily_resources.get(key, {}).get(t_dt, {})
            top_resources = [
                {"resource_id": r_id, "cost": round(float(r_cost), 4)}
                for r_id, r_cost in sorted(res_map.items(), key=lambda x: x[1], reverse=True)[:3]
            ]

            # Cold-start / new-entity detection
            if not history_dates:
                if actual >= min_new_entity_usd:
                    if _is_suppressed(t_dt.isoformat(), dimensions, suppressions):
                        report.suppressed_count += 1
                        continue
                    report.anomalies.append(
                        Anomaly(
                            date=t_dt.isoformat(),
                            dimensions=dimensions,
                            rule="new_entity",
                            severity=_classify_severity(actual, 0.0, "new_entity"),
                            actual_cost=actual,
                            expected_baseline=0.0,
                            delta_usd=actual,
                            pct_change=None,
                            score=0.0,
                            driver="unknown",
                            baseline_samples=0,
                            baseline_type="cold_start",
                            top_resource_ids=top_resources,
                        )
                    )
                continue

            if len(history_dates) < min_history_samples:
                continue

            # Prefer day-of-week matching when enough same-weekday points exist.
            same_dow = [d for d in history_dates if d.weekday() == t_dt.weekday()]
            if len(same_dow) >= min_history_samples:
                base_dates = same_dow
                baseline_type = "day_of_week"
            else:
                base_dates = history_dates[-28:]
                baseline_type = "rolling"

            base_costs = [float(series[d]) for d in base_dates]
            base_qtys = [float(qty_series.get(d, zero)) for d in base_dates]

            if method == "mad":
                rule_name = "mad_spike"
                baseline = statistics.median(base_costs)
                abs_devs = [abs(x - baseline) for x in base_costs]
                mad = statistics.median(abs_devs)
                delta = actual - baseline
                if delta <= 0:
                    continue
                if mad == 0:
                    score = 99.0
                    rule_name = "flat_baseline_break"
                else:
                    score = _MAD_CONSISTENCY * delta / mad
            else:
                rule_name = "zscore_spike"
                baseline = statistics.fmean(base_costs)
                sd = statistics.stdev(base_costs) if len(base_costs) >= 2 else 0.0
                delta = actual - baseline
                if delta <= 0:
                    continue
                if sd == 0:
                    score = 99.0
                    rule_name = "flat_baseline_break"
                else:
                    score = delta / sd

            pct_change = ((delta / baseline) * 100.0) if baseline > 0 else None
            pct_ok = True if pct_change is None else (pct_change >= min_pct_change)

            if score >= threshold and delta >= min_delta_usd and pct_ok:
                if _is_suppressed(t_dt.isoformat(), dimensions, suppressions):
                    report.suppressed_count += 1
                    continue
                driver = _attribute_driver(
                    actual_cost=actual,
                    actual_qty=float(qty_series.get(t_dt, zero)),
                    base_costs=base_costs,
                    base_qtys=base_qtys,
                    mixed_units=mixed_units,
                )
                report.anomalies.append(
                    Anomaly(
                        date=t_dt.isoformat(),
                        dimensions=dimensions,
                        rule=rule_name,
                        severity=_classify_severity(delta, score, rule_name),
                        actual_cost=actual,
                        expected_baseline=baseline,
                        delta_usd=delta,
                        pct_change=pct_change,
                        score=score,
                        driver=driver,
                        baseline_samples=len(base_costs),
                        baseline_type=baseline_type,
                        top_resource_ids=top_resources,
                    )
                )

    report.anomalies.sort(
        key=lambda a: (SEVERITY_ORDER[a.severity], a.delta_usd),
        reverse=True,
    )
    return report


def detect_anomalies_from_rows(
    columns: list[str],
    rows: Iterable[dict[str, Any]],
    path: str = "<memory>",
    metric: str = "EffectiveCost",
    group_by: tuple[str, ...] = DEFAULT_GROUP_BY,
    method: str = "mad",
    threshold: float = 3.5,
    min_delta_usd: float = 50.0,
    min_pct_change: float = 20.0,
    min_new_entity_usd: float = 25.0,
    include_non_usage: bool = False,
    lookback_days: int = 1,
    min_history_samples: int = 4,
    policy: dict[str, Any] | None = None,
    base_currency: str | None = None,
    fx: FxRates | None = None,
) -> AnomalyReport:
    """Detect spend spikes, unit-price jumps, and new-entity cold starts on pre-loaded rows."""
    if method not in {"mad", "zscore"}:
        raise ValueError("method must be 'mad' or 'zscore'.")
    if lookback_days < 1:
        raise ValueError("lookback_days must be >= 1.")
    if min_history_samples < 2:
        raise ValueError("min_history_samples must be >= 2.")
    if not group_by:
        raise ValueError("group_by must contain at least one column.")

    cfg = policy or {}
    threshold = _as_non_negative_float("threshold", cfg.get("threshold", threshold))
    min_delta_usd = _as_non_negative_float("min_delta_usd", cfg.get("min_delta_usd", min_delta_usd))
    min_pct_change = _as_non_negative_float(
        "min_pct_change", cfg.get("min_pct_change", min_pct_change)
    )
    min_new_entity_usd = _as_non_negative_float(
        "min_new_entity_usd", cfg.get("min_new_entity_usd", min_new_entity_usd)
    )
    suppressions = list(cfg.get("suppressions", []))

    if columns and metric not in columns:
        raise ValueError(f"Metric column '{metric}' not found in export.")

    # Aggregate daily spend and quantity with Decimal precision to avoid float drift.
    daily_cost: dict[tuple[str, ...], dict[date, Decimal]] = {}
    daily_qty: dict[tuple[str, ...], dict[date, Decimal]] = {}
    group_units: dict[tuple[str, ...], set[str]] = {}
    daily_resources: dict[tuple[str, ...], dict[date, dict[str, Decimal]]] = {}
    all_dates: set[date] = set()
    currencies: set[str] = set()
    unconverted: set[str] = set()
    rows_scanned = 0
    rows_used = 0
    rows_excluded_non_usage = 0
    zero = Decimal(0)
    target_curr = (base_currency or (fx.base if fx is not None else "")).upper() or None

    for row in rows:
        rows_scanned += 1
        if not columns and rows_scanned == 1 and metric not in row:
            raise ValueError(f"Metric column '{metric}' not found in export.")
        cat = str(
            row.get("ChargeCategory") if row.get("ChargeCategory") is not None else ""
        ).strip()
        if not include_non_usage and cat and cat != "Usage":
            rows_excluded_non_usage += 1
            continue
        dt = _extract_date(row.get("ChargePeriodStart"))
        cost_dec = _parse_decimal(row.get(metric))
        if dt is None or cost_dec is None:
            continue
        curr = str(
            row.get("BillingCurrency") if row.get("BillingCurrency") is not None else ""
        ).strip()
        if curr:
            currencies.add(curr)
        if target_curr and curr:
            cost_dec, ok = convert_amount(cost_dec, curr, target_curr, fx)
            if not ok:
                unconverted.add(curr)
        rows_used += 1
        all_dates.add(dt)

        qty_dec = _parse_decimal(row.get("ConsumedQuantity"))
        key = tuple(
            str(row.get(col) if row.get(col) is not None else "").strip() for col in group_by
        )

        cost_map = daily_cost.setdefault(key, {})
        cost_map[dt] = cost_map.get(dt, zero) + cost_dec

        if qty_dec is not None:
            qty_map = daily_qty.setdefault(key, {})
            qty_map[dt] = qty_map.get(dt, zero) + qty_dec
            unit = str(
                row.get("ConsumedUnit") if row.get("ConsumedUnit") is not None else ""
            ).strip()
            if unit:
                group_units.setdefault(key, set()).add(unit)

        res_id = str(row.get("ResourceId") if row.get("ResourceId") is not None else "").strip()
        if res_id:
            res_map = daily_resources.setdefault(key, {}).setdefault(dt, {})
            res_map[res_id] = res_map.get(res_id, zero) + cost_dec

    return score_anomalies_from_aggregates(
        path=path,
        metric=metric,
        group_by=group_by,
        method=method,
        threshold=threshold,
        min_delta_usd=min_delta_usd,
        min_pct_change=min_pct_change,
        min_new_entity_usd=min_new_entity_usd,
        lookback_days=lookback_days,
        min_history_samples=min_history_samples,
        suppressions=suppressions,
        daily_cost=daily_cost,
        daily_qty=daily_qty,
        group_units=group_units,
        daily_resources=daily_resources,
        all_dates=all_dates,
        currencies=currencies,
        rows_scanned=rows_scanned,
        rows_used=rows_used,
        rows_excluded_non_usage=rows_excluded_non_usage,
        base_currency=target_curr if (fx is not None or base_currency) else None,
        fx=fx,
        unconverted_currencies=unconverted,
    )


def detect_anomalies(
    path: str | Path,
    metric: str = "EffectiveCost",
    group_by: tuple[str, ...] = DEFAULT_GROUP_BY,
    method: str = "mad",
    threshold: float = 3.5,
    min_delta_usd: float = 50.0,
    min_pct_change: float = 20.0,
    min_new_entity_usd: float = 25.0,
    include_non_usage: bool = False,
    lookback_days: int = 1,
    policy_path: str | Path | None = None,
    min_history_samples: int = 4,
    base_currency: str | None = None,
    fx: FxRates | None = None,
) -> AnomalyReport:
    """Detect spend spikes, unit-price jumps, and new-entity cold starts on a FOCUS export."""
    policy = _load_policy(policy_path)
    file_path = Path(path)
    columns = _read_csv_columns(file_path) if file_path.suffix.lower() == ".csv" else []
    return detect_anomalies_from_rows(
        columns=columns,
        rows=iter_rows(file_path),
        path=str(file_path),
        metric=metric,
        group_by=group_by,
        method=method,
        threshold=threshold,
        min_delta_usd=min_delta_usd,
        min_pct_change=min_pct_change,
        min_new_entity_usd=min_new_entity_usd,
        include_non_usage=include_non_usage,
        lookback_days=lookback_days,
        min_history_samples=min_history_samples,
        policy=policy,
        base_currency=base_currency,
        fx=fx,
    )


def _escape_md_cell(value: str) -> str:
    return value.replace("|", "\\|").replace("\n", " ").replace("\r", " ")


def format_markdown(report: AnomalyReport) -> str:
    """Render an anomaly report as a concise Markdown table for PR comments or incident docs."""
    sym = "$" if (report.base_currency in {None, "USD"}) else f"{report.base_currency} "
    lines = [
        f"## FinOps Anomaly Report (`{report.metric}`, `{report.method}`)",
        "",
        f"- **Target dates:** {', '.join(report.target_dates) or 'none'}",
        f"- **Anomalies:** {len(report.anomalies)} (suppressed: {report.suppressed_count})",
        f"- **Rows used:** {report.rows_used} / {report.rows_scanned} "
        f"(excluded non-usage: {report.rows_excluded_non_usage})",
    ]
    if report.currencies:
        lines.append(f"- **Currencies:** {', '.join(report.currencies)}")
    if report.base_currency:
        fx_note = f" ({report.fx['source']} {report.fx['date']})" if report.fx else ""
        lines.append(f"- **Reporting currency:** {report.base_currency}{fx_note}")
    for warning in report.warnings:
        lines.append(f"- **Warning:** {warning}")
    lines.append("")

    if not report.anomalies:
        lines.append("No anomalies exceeded configured thresholds.")
        return "\n".join(lines)

    lines.extend(
        [
            "| Severity | Date | Entity | Rule | Actual | Baseline | Delta | Driver |",
            "| --- | --- | --- | --- | ---: | ---: | ---: | --- |",
        ]
    )
    for a in report.anomalies:
        entity = _escape_md_cell(" / ".join(v for v in a.dimensions.values() if v))
        pct = f" ({a.pct_change:+.1f}%)" if a.pct_change is not None else ""
        lines.append(
            f"| {a.severity} | {a.date} | {entity} | `{a.rule}` | "
            f"{sym}{a.actual_cost:.2f} | {sym}{a.expected_baseline:.2f} | "
            f"+{sym}{a.delta_usd:.2f}{pct} | `{a.driver}` |"
        )
    return "\n".join(lines)
