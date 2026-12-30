"""FinOps governance, config discovery, budgeting, diffing, and tag-allocation checks."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from focus_lint.fx import FxRates, convert_amount
from focus_lint.validator import _parse_decimal, _parse_iso, iter_rows

CONFIG_FILENAME = ".focus-lint.json"

TIER_PRESETS: dict[str, dict[str, Any]] = {
    "individual": {
        "tier": "individual",
        "metric": "EffectiveCost",
        "strict": False,
        "fail_on": "high",
        "threshold": 3.5,
        "min_delta_usd": 25.0,
        "min_pct_change": 25.0,
        "min_new_entity_usd": 15.0,
        "budget_usd": 500.0,
        "required_tags": ["env"],
        "min_tag_coverage_pct": 60.0,
    },
    "smb": {
        "tier": "smb",
        "metric": "EffectiveCost",
        "strict": False,
        "fail_on": "high",
        "threshold": 3.5,
        "min_delta_usd": 50.0,
        "min_pct_change": 20.0,
        "min_new_entity_usd": 25.0,
        "budget_usd": 10000.0,
        "required_tags": ["env", "team"],
        "min_tag_coverage_pct": 80.0,
    },
    "enterprise": {
        "tier": "enterprise",
        "metric": "EffectiveCost",
        "strict": True,
        "fail_on": "medium",
        "threshold": 3.0,
        "min_delta_usd": 100.0,
        "min_pct_change": 15.0,
        "min_new_entity_usd": 50.0,
        "budget_usd": 100000.0,
        "required_tags": ["env", "team", "cost_center"],
        "min_tag_coverage_pct": 95.0,
    },
}


def find_config(start_dir: Path | None = None) -> Path | None:
    """Walk upward from start_dir looking for `.focus-lint.json`."""
    current = (start_dir or Path.cwd()).resolve()
    for directory in (current, *current.parents):
        candidate = directory / CONFIG_FILENAME
        if candidate.is_file():
            return candidate
    return None


def load_config(start_dir: Path | None = None) -> dict[str, Any]:
    """Load the nearest `.focus-lint.json` configuration file, or return `{}` if absent."""
    cfg_path = find_config(start_dir)
    if cfg_path is None:
        return {}
    with cfg_path.open("r", encoding="utf-8") as fh:
        try:
            data = json.load(fh)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON in config {cfg_path}: {exc}") from exc
    if not isinstance(data, dict):
        raise TypeError(f"Config file {cfg_path} must be a JSON object.")
    return data


def init_config(
    tier: str = "smb",
    output_path: str | Path = CONFIG_FILENAME,
    force: bool = False,
) -> Path:
    """Write a starter `.focus-lint.json` config for the selected FinOps maturity tier."""
    key = tier.lower().strip()
    if key not in TIER_PRESETS:
        raise ValueError(f"Unknown tier '{tier}'. Choose from {sorted(TIER_PRESETS)}.")
    target = Path(output_path)
    if target.exists() and not force:
        raise FileExistsError(f"Config already exists: {target}. Pass --force to overwrite.")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(TIER_PRESETS[key], indent=2) + "\n", encoding="utf-8")
    return target


def parse_tags_dict(raw: Any) -> dict[str, str]:
    """Parse a Tags cell (dict, JSON object string, or k=v comma/semicolon list)."""
    if isinstance(raw, dict):
        return {str(k).strip(): str(v).strip() for k, v in raw.items() if str(k).strip()}
    text = str(raw if raw is not None else "").strip()
    if not text:
        return {}
    if text.startswith("{"):
        try:
            obj = json.loads(text)
            if isinstance(obj, dict):
                return {str(k).strip(): str(v).strip() for k, v in obj.items() if str(k).strip()}
        except json.JSONDecodeError:
            return {}
    result: dict[str, str] = {}
    sep = ";" if ";" in text and "," not in text else ","
    for part in text.split(sep):
        item = part.strip()
        if not item:
            continue
        if "=" in item:
            k, v = item.split("=", 1)
        elif ":" in item:
            k, v = item.split(":", 1)
        else:
            continue
        k = k.strip()
        if k:
            result[k] = v.strip()
    return result


def _row_date(raw: Any) -> date | None:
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


def forecast_spend(
    path: str | Path,
    budget_usd: float | None = None,
    metric: str = "EffectiveCost",
    include_non_usage: bool = False,
    base_currency: str | None = None,
    fx: FxRates | None = None,
) -> dict[str, Any]:
    """Stream a FOCUS export and project a 30-day spend run rate against an optional budget."""
    if budget_usd is not None and budget_usd < 0:
        raise ValueError("budget_usd must be non-negative.")

    file_path = Path(path)
    zero = Decimal(0)
    total_spend = zero
    dates: set[date] = set()
    rows_used = 0
    rows_excluded = 0
    invalid_cost_rows = 0
    currencies: set[str] = set()
    unconverted: set[str] = set()
    target_curr = (base_currency or (fx.base if fx is not None else "")).upper() or None

    for row in iter_rows(file_path):
        cat = str(
            row.get("ChargeCategory") if row.get("ChargeCategory") is not None else ""
        ).strip()
        if not include_non_usage and cat and cat != "Usage":
            rows_excluded += 1
            continue
        cost_dec = _parse_decimal(row.get(metric))
        if cost_dec is None:
            invalid_cost_rows += 1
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
        dt = _row_date(row.get("ChargePeriodStart"))
        if dt is not None:
            dates.add(dt)
        total_spend += cost_dec
        rows_used += 1

    days_observed = len(dates)
    daily_avg = (total_spend / Decimal(days_observed)) if days_observed > 0 else zero
    projected_30d = daily_avg * Decimal(30)

    budget_utilization_pct: float | None = None
    variance_usd: float | None = None
    if budget_usd is None:
        budget_status = "no_budget"
        passed = True
    else:
        budget_dec = Decimal(str(budget_usd))
        variance_usd = float(round(projected_30d - budget_dec, 4))
        if budget_dec > 0:
            budget_utilization_pct = float(round((projected_30d / budget_dec) * Decimal(100), 2))
        else:
            budget_utilization_pct = 0.0 if projected_30d <= 0 else 999.99
        if projected_30d > budget_dec:
            budget_status = "over_budget"
            passed = False
        elif budget_utilization_pct >= 85.0:
            budget_status = "at_risk"
            passed = True
        else:
            budget_status = "within_budget"
            passed = True

    result: dict[str, Any] = {
        "path": str(file_path),
        "metric": metric,
        "currencies": sorted(currencies),
        "rows_used": rows_used,
        "rows_excluded_non_usage": rows_excluded,
        "invalid_cost_rows": invalid_cost_rows,
        "days_observed": days_observed,
        "total_spend": float(round(total_spend, 4)),
        "daily_average": float(round(daily_avg, 4)),
        "projected_30d": float(round(projected_30d, 4)),
        "budget_usd": float(round(budget_usd, 4)) if budget_usd is not None else None,
        "budget_utilization_pct": budget_utilization_pct,
        "variance_usd": variance_usd,
        "budget_status": budget_status,
        "passed": passed,
    }
    if target_curr and (fx is not None or base_currency):
        result["base_currency"] = target_curr
        result["fx_unconverted_currencies"] = sorted(unconverted)
        if fx is not None:
            result["fx"] = {"base": fx.base, "date": fx.date, "source": fx.source}
    return result


def _aggregate_for_diff(
    path: Path,
    metric: str,
    target_curr: str | None = None,
    fx: FxRates | None = None,
) -> tuple[Decimal, dict[str, Decimal], dict[tuple[str, str], Decimal], int, set[str]]:
    zero = Decimal(0)
    total = zero
    by_provider: dict[str, Decimal] = {}
    by_service: dict[tuple[str, str], Decimal] = {}
    rows_used = 0
    unconverted: set[str] = set()
    for row in iter_rows(path):
        cost_dec = _parse_decimal(row.get(metric))
        if cost_dec is None:
            continue
        curr = str(
            row.get("BillingCurrency") if row.get("BillingCurrency") is not None else ""
        ).strip()
        if target_curr and curr:
            cost_dec, ok = convert_amount(cost_dec, curr, target_curr, fx)
            if not ok:
                unconverted.add(curr)
        rows_used += 1
        total += cost_dec
        prov = str(row.get("ProviderName") or "Unknown").strip() or "Unknown"
        svc = str(row.get("ServiceName") or "Unknown").strip() or "Unknown"
        by_provider[prov] = by_provider.get(prov, zero) + cost_dec
        key = (prov, svc)
        by_service[key] = by_service.get(key, zero) + cost_dec
    return total, by_provider, by_service, rows_used, unconverted


def diff_exports(
    baseline_path: str | Path,
    current_path: str | Path,
    metric: str = "EffectiveCost",
    min_delta_usd: float = 0.0,
    base_currency: str | None = None,
    fx: FxRates | None = None,
) -> dict[str, Any]:
    """Compare baseline vs current FOCUS exports (streaming, net + provider/service deltas)."""
    if min_delta_usd < 0:
        raise ValueError("min_delta_usd must be non-negative.")

    base_p = Path(baseline_path)
    curr_p = Path(current_path)
    target_curr = (base_currency or (fx.base if fx is not None else "")).upper() or None
    base_total, base_prov, base_svc, base_rows, u_base = _aggregate_for_diff(
        base_p, metric, target_curr=target_curr, fx=fx
    )
    curr_total, curr_prov, curr_svc, curr_rows, u_curr = _aggregate_for_diff(
        curr_p, metric, target_curr=target_curr, fx=fx
    )
    zero = Decimal(0)
    floor = Decimal(str(min_delta_usd))

    net_delta = curr_total - base_total
    net_pct = float(round((net_delta / base_total) * Decimal(100), 2)) if base_total > 0 else None

    provider_deltas = []
    for prov in sorted(set(base_prov) | set(curr_prov)):
        b = base_prov.get(prov, zero)
        c = curr_prov.get(prov, zero)
        d = c - b
        if abs(d) < floor:
            continue
        pct = float(round((d / b) * Decimal(100), 2)) if b > 0 else None
        provider_deltas.append(
            {
                "provider": prov,
                "baseline": float(round(b, 4)),
                "current": float(round(c, 4)),
                "delta_usd": float(round(d, 4)),
                "pct_change": pct,
            }
        )
    provider_deltas.sort(key=lambda item: abs(item["delta_usd"]), reverse=True)

    service_deltas = []
    for key in sorted(set(base_svc) | set(curr_svc)):
        prov, svc = key
        b = base_svc.get(key, zero)
        c = curr_svc.get(key, zero)
        d = c - b
        if abs(d) < floor:
            continue
        pct = float(round((d / b) * Decimal(100), 2)) if b > 0 else None
        service_deltas.append(
            {
                "provider": prov,
                "service": svc,
                "baseline": float(round(b, 4)),
                "current": float(round(c, 4)),
                "delta_usd": float(round(d, 4)),
                "pct_change": pct,
            }
        )
    service_deltas.sort(key=lambda item: abs(item["delta_usd"]), reverse=True)

    result: dict[str, Any] = {
        "baseline_path": str(base_p),
        "current_path": str(curr_p),
        "metric": metric,
        "min_delta_usd": min_delta_usd,
        "baseline_rows": base_rows,
        "current_rows": curr_rows,
        "baseline_total": float(round(base_total, 4)),
        "current_total": float(round(curr_total, 4)),
        "net_delta_usd": float(round(net_delta, 4)),
        "net_pct_change": net_pct,
        "by_provider": provider_deltas,
        "by_service": service_deltas,
    }
    if target_curr and (fx is not None or base_currency):
        result["base_currency"] = target_curr
        result["fx_unconverted_currencies"] = sorted(u_base | u_curr)
        if fx is not None:
            result["fx"] = {"base": fx.base, "date": fx.date, "source": fx.source}
    return result


def check_tag_coverage(
    path: str | Path,
    required_tags: tuple[str, ...] | list[str] = ("env", "team"),
    min_coverage_pct: float = 0.0,
    metric: str = "EffectiveCost",
    base_currency: str | None = None,
    fx: FxRates | None = None,
) -> dict[str, Any]:
    """Compute row-level and spend-weighted tag allocation coverage across a FOCUS export."""
    req = tuple(t.strip() for t in required_tags if t.strip())
    if not req:
        raise ValueError("required_tags must contain at least one tag key.")
    if not 0.0 <= min_coverage_pct <= 100.0:
        raise ValueError("min_coverage_pct must be between 0 and 100.")

    file_path = Path(path)
    zero = Decimal(0)
    total_rows = 0
    fully_tagged_rows = 0
    total_spend = zero
    fully_tagged_spend = zero
    per_tag_rows = dict.fromkeys(req, 0)
    per_tag_spend = dict.fromkeys(req, zero)
    untagged_by_provider: dict[str, Decimal] = {}
    unconverted: set[str] = set()
    target_curr = (base_currency or (fx.base if fx is not None else "")).upper() or None

    for row in iter_rows(file_path):
        cost_dec = _parse_decimal(row.get(metric)) or zero
        curr = str(
            row.get("BillingCurrency") if row.get("BillingCurrency") is not None else ""
        ).strip()
        if target_curr and curr and cost_dec != 0:
            cost_dec, ok = convert_amount(cost_dec, curr, target_curr, fx)
            if not ok:
                unconverted.add(curr)
        spend_weight = cost_dec if cost_dec > 0 else zero
        total_rows += 1
        total_spend += spend_weight
        tags = parse_tags_dict(row.get("Tags"))
        tags_lower = {k.lower(): v for k, v in tags.items()}

        all_present = True
        for tag in req:
            val = tags_lower.get(tag.lower(), "")
            if val:
                per_tag_rows[tag] += 1
                per_tag_spend[tag] += spend_weight
            else:
                all_present = False

        if all_present:
            fully_tagged_rows += 1
            fully_tagged_spend += spend_weight
        else:
            prov = str(row.get("ProviderName") or "Unknown").strip() or "Unknown"
            untagged_by_provider[prov] = untagged_by_provider.get(prov, zero) + spend_weight

    row_cov = (fully_tagged_rows / total_rows * 100.0) if total_rows > 0 else 100.0
    spend_cov = (
        float(round((fully_tagged_spend / total_spend) * Decimal(100), 2))
        if total_spend > 0
        else 100.0
    )
    per_tag = {}
    for tag in req:
        tr = (per_tag_rows[tag] / total_rows * 100.0) if total_rows > 0 else 100.0
        ts = (
            float(round((per_tag_spend[tag] / total_spend) * Decimal(100), 2))
            if total_spend > 0
            else 100.0
        )
        per_tag[tag] = {
            "rows_tagged": per_tag_rows[tag],
            "row_coverage_pct": round(tr, 2),
            "spend_tagged": float(round(per_tag_spend[tag], 4)),
            "spend_coverage_pct": ts,
        }

    result: dict[str, Any] = {
        "path": str(file_path),
        "metric": metric,
        "required_tags": list(req),
        "min_coverage_pct": min_coverage_pct,
        "total_rows": total_rows,
        "tagged_rows": fully_tagged_rows,
        "row_coverage_pct": round(row_cov, 2),
        "total_spend": float(round(total_spend, 4)),
        "tagged_spend": float(round(fully_tagged_spend, 4)),
        "untagged_spend": float(round(total_spend - fully_tagged_spend, 4)),
        "spend_coverage_pct": spend_cov,
        "per_tag": per_tag,
        "untagged_spend_by_provider": {
            k: float(round(v, 4))
            for k, v in sorted(untagged_by_provider.items(), key=lambda x: x[1], reverse=True)
        },
        "passed": spend_cov >= min_coverage_pct,
    }
    if target_curr and (fx is not None or base_currency):
        result["base_currency"] = target_curr
        result["fx_unconverted_currencies"] = sorted(unconverted)
        if fx is not None:
            result["fx"] = {"base": fx.base, "date": fx.date, "source": fx.source}
    return result
