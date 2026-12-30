"""Air-gapped, single-file FinOps Command Center HTML dashboard (stdlib only, < 95 KB)."""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from focus_lint.anomalies import detect_anomalies
from focus_lint.governance import parse_tags_dict
from focus_lint.validator import (
    RECOMMENDED_COLUMNS,
    REQUIRED_COLUMNS,
    _parse_decimal,
    _parse_iso,
    _read_csv_columns,
    iter_rows,
)

CSP_CONTENT = (
    "default-src 'none'; img-src data:; style-src 'unsafe-inline'; script-src 'unsafe-inline';"
)


def _safe_json(data: Any) -> str:
    """Serialize JSON safely for embedding inside an HTML <script> tag (blocks XSS breakout)."""
    raw = json.dumps(data, ensure_ascii=True, separators=(",", ":"))
    return (
        raw.replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _extract_date_str(raw: Any) -> str | None:
    text = str(raw if raw is not None else "").strip()
    if not text:
        return None
    dt = _parse_iso(text)
    if dt is not None:
        return dt.date().isoformat()
    if len(text) >= 10:
        try:
            return date.fromisoformat(text[:10]).isoformat()
        except ValueError:
            return None
    return None


def _single_pass_summary(
    path: Path,
    metric: str = "EffectiveCost",
    required_tags: tuple[str, ...] = ("env", "team"),
    budget_usd: float | None = None,
) -> dict[str, Any]:
    """Scan a FOCUS export once in O(1) memory and build compact dashboard aggregates."""
    columns = _read_csv_columns(path) if path.suffix.lower() == ".csv" else []
    req_tags = tuple(t.strip() for t in required_tags if t.strip()) or ("env", "team")
    zero = Decimal(0)

    seen_cols: dict[str, None] = dict.fromkeys(columns)
    row_count = 0
    invalid_cost_rows = 0
    missing_region_rows = 0
    missing_resource_rows = 0
    credit_rows = 0
    tax_rows = 0
    total_billed = zero
    total_effective = zero
    total_credits = zero
    total_taxes = zero
    currencies: set[str] = set()

    # Compact nested rollups keyed by (date, provider, service, category_bucket)
    # Using usage/non-usage split keeps payload tiny even at 100k rows.
    cube: dict[tuple[str, str, str, int], Decimal] = {}
    daily_billed: dict[str, Decimal] = {}
    by_category: dict[str, list[Any]] = {}  # cat -> [count, billed, effective]
    by_resource: dict[tuple[str, str, str], Decimal] = {}  # (resource, provider, service) -> eff
    by_usage_qty: dict[tuple[str, str, str], list[Any]] = {}  # (prov, svc, unit) -> [qty, cost]

    total_pos_spend = zero
    tagged_all_spend = zero
    tagged_all_rows = 0
    per_tag_rows = dict.fromkeys(req_tags, 0)
    per_tag_spend = dict.fromkeys(req_tags, zero)
    untagged_by_prov: dict[str, Decimal] = {}
    all_dates: set[str] = set()
    providers: set[str] = set()
    services: set[str] = set()
    first_date = ""
    last_date = ""

    for row in iter_rows(path):
        row_count += 1
        if not columns:
            for k in row:
                seen_cols.setdefault(k, None)

        cat = str(row.get("ChargeCategory") or "Unknown").strip() or "Unknown"
        is_usage = 1 if cat == "Usage" else 0
        prov = str(row.get("ProviderName") or "Unknown").strip() or "Unknown"
        svc = str(row.get("ServiceName") or "Unknown").strip() or "Unknown"
        res_id = str(row.get("ResourceId") or "").strip()
        region = str(row.get("RegionId") or "").strip()
        curr = str(row.get("BillingCurrency") or "").strip()
        if curr:
            currencies.add(curr)
        if not region:
            missing_region_rows += 1
        if not res_id:
            missing_resource_rows += 1

        billed_dec = _parse_decimal(row.get("BilledCost"))
        eff_dec = _parse_decimal(row.get("EffectiveCost"))
        if billed_dec is None or eff_dec is None:
            invalid_cost_rows += 1
        billed = billed_dec or zero
        eff = eff_dec or zero
        metric_val = eff if metric == "EffectiveCost" else billed

        total_billed += billed
        total_effective += eff
        if cat == "Credit":
            credit_rows += 1
            total_credits += abs(metric_val) if metric_val < 0 else metric_val
        elif cat == "Tax":
            tax_rows += 1
            total_taxes += metric_val

        cat_entry = by_category.get(cat)
        if cat_entry is None:
            by_category[cat] = [1, billed, eff]
        else:
            cat_entry[0] += 1
            cat_entry[1] += billed
            cat_entry[2] += eff

        d_str = _extract_date_str(row.get("ChargePeriodStart")) or ""
        if d_str:
            all_dates.add(d_str)
            if not first_date or d_str < first_date:
                first_date = d_str
            if not last_date or d_str > last_date:
                last_date = d_str
            daily_billed[d_str] = daily_billed.get(d_str, zero) + billed

        providers.add(prov)
        services.add(svc)

        if d_str:
            ck = (d_str, prov, svc, is_usage)
            cube[ck] = cube.get(ck, zero) + metric_val

        if is_usage:
            target_res = res_id or svc
            rk = (target_res, prov, svc)
            by_resource[rk] = by_resource.get(rk, zero) + metric_val
            qty_dec = _parse_decimal(row.get("ConsumedQuantity"))
            unit = str(row.get("ConsumedUnit") or "Units").strip() or "Units"
            if qty_dec is not None and qty_dec > 0:
                uk = (prov, svc, unit)
                ue = by_usage_qty.get(uk)
                if ue is None:
                    by_usage_qty[uk] = [qty_dec, metric_val]
                else:
                    ue[0] += qty_dec
                    ue[1] += metric_val

        spend_w = metric_val if metric_val > 0 else zero
        total_pos_spend += spend_w
        tags = parse_tags_dict(row.get("Tags"))
        tags_lower = {k.lower(): v for k, v in tags.items()}
        all_present = True
        for tag in req_tags:
            if tags_lower.get(tag.lower(), ""):
                per_tag_rows[tag] += 1
                per_tag_spend[tag] += spend_w
            else:
                all_present = False
        if all_present:
            tagged_all_rows += 1
            tagged_all_spend += spend_w
        else:
            untagged_by_prov[prov] = untagged_by_prov.get(prov, zero) + spend_w

    final_cols = list(seen_cols.keys())
    col_set = set(final_cols)
    missing_req = [c for c in REQUIRED_COLUMNS if c not in col_set]
    missing_rec = [c for c in RECOMMENDED_COLUMNS if c not in col_set]

    # Hygiene score (0-100) with transparent deductions
    deductions: list[dict[str, Any]] = []
    score = 100
    if missing_req:
        pen = min(40, len(missing_req) * 10)
        score -= pen
        deductions.append(
            {
                "label": f"{len(missing_req)} missing required col(s)",
                "points": pen,
                "target": "hygiene",
            }
        )
    if missing_rec:
        pen = min(16, len(missing_rec) * 2)
        score -= pen
        deductions.append(
            {
                "label": f"{len(missing_rec)} missing recommended col(s)",
                "points": pen,
                "target": "hygiene",
            }
        )
    if invalid_cost_rows:
        pen = min(20, max(4, round(invalid_cost_rows / max(1, row_count) * 100)))
        score -= pen
        deductions.append(
            {
                "label": f"{invalid_cost_rows} invalid cost row(s)",
                "points": pen,
                "target": "hygiene",
            }
        )
    if len(currencies) > 1:
        score -= 8
        deductions.append(
            {
                "label": f"Mixed currencies ({', '.join(sorted(currencies))})",
                "points": 8,
                "target": "hygiene",
            }
        )
    tag_cov_pct = (
        float(round((tagged_all_spend / total_pos_spend) * Decimal(100), 1))
        if total_pos_spend > 0
        else (100.0 if row_count == 0 else 0.0)
    )
    if tag_cov_pct < 80.0 and row_count > 0:
        pen = min(15, round((80.0 - tag_cov_pct) * 0.2))
        if pen > 0:
            score -= pen
            deductions.append(
                {
                    "label": f"Tag coverage {tag_cov_pct:.1f}% (<80%)",
                    "points": pen,
                    "target": "hygiene",
                }
            )
    if missing_region_rows and row_count > 0:
        pct_mr = missing_region_rows / row_count * 100.0
        if pct_mr >= 10.0:
            pen = min(8, round(pct_mr * 0.1))
            score -= pen
            deductions.append(
                {
                    "label": f"{missing_region_rows} rows missing RegionId",
                    "points": pen,
                    "target": "hygiene",
                }
            )
    score = max(0, score)

    sorted_dates = sorted(all_dates)
    sorted_provs = sorted(providers)
    sorted_svcs = sorted(services)
    prov_idx = {p: i for i, p in enumerate(sorted_provs)}
    svc_idx = {s: i for i, s in enumerate(sorted_svcs)}
    date_idx = {d: i for i, d in enumerate(sorted_dates)}

    # Compact integer-indexed records: [date_i, prov_i, svc_i, is_usage, amount]
    # Keeps HTML tiny even for high-cardinality datasets (capped to top 1,500 tuples if huge).
    compact_cube = [
        [date_idx[d], prov_idx[p], svc_idx[s], u, round(float(val), 2)]
        for (d, p, s, u), val in cube.items()
    ]
    if len(compact_cube) > 1500:
        compact_cube.sort(key=lambda r: abs(r[4]), reverse=True)
        compact_cube = compact_cube[:1500]
    compact_cube.sort(key=lambda r: (r[0], r[1], r[2]))

    top_resources = [
        {"id": rid, "provider": p, "service": s, "cost": round(float(c), 2)}
        for (rid, p, s), c in sorted(by_resource.items(), key=lambda x: x[1], reverse=True)[:15]
    ]
    has_real_resource = any(
        rid != svc
        for (rid, _p, svc), _c in sorted(by_resource.items(), key=lambda x: x[1], reverse=True)[:15]
    )

    usage_drivers = [
        {
            "provider": p,
            "service": s,
            "unit": u,
            "qty": round(float(vals[0]), 2),
            "cost": round(float(vals[1]), 2),
            "unit_price": round(float(vals[1] / vals[0]), 4) if vals[0] > 0 else 0.0,
        }
        for (p, s, u), vals in sorted(by_usage_qty.items(), key=lambda x: x[1][1], reverse=True)[
            :12
        ]
    ]

    per_tag_summary = [
        {
            "tag": t,
            "row_pct": round(per_tag_rows[t] / row_count * 100.0, 1) if row_count else 0.0,
            "spend_pct": (
                float(round((per_tag_spend[t] / total_pos_spend) * Decimal(100), 1))
                if total_pos_spend > 0
                else 0.0
            ),
            "untagged_usd": round(float(total_pos_spend - per_tag_spend[t]), 2),
        }
        for t in req_tags
    ]

    default_budget = budget_usd
    if default_budget is None:
        days = max(1, len(sorted_dates))
        daily_base = float(total_effective if metric == "EffectiveCost" else total_billed) / days
        default_budget = (
            round(max(1000.0, daily_base * 30 * 1.15), -2) if daily_base > 0 else 1000.0
        )

    return {
        "source": path.name,
        "metric": metric,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "row_count": row_count,
        "currencies": sorted(currencies) or ["USD"],
        "dates": sorted_dates,
        "first_date": first_date,
        "last_date": last_date,
        "providers": sorted_provs,
        "services": sorted_svcs,
        "cube": compact_cube,
        "daily_billed": {d: round(float(v), 2) for d, v in sorted(daily_billed.items())},
        "total_billed": round(float(total_billed), 2),
        "total_effective": round(float(total_effective), 2),
        "total_credits": round(float(total_credits), 2),
        "total_taxes": round(float(total_taxes), 2),
        "budget_usd": round(float(default_budget), 2),
        "categories": [
            {
                "cat": c,
                "rows": v[0],
                "billed": round(float(v[1]), 2),
                "effective": round(float(v[2]), 2),
            }
            for c, v in sorted(by_category.items(), key=lambda x: abs(x[1][2]), reverse=True)
        ],
        "top_resources": top_resources,
        "pareto_label": "ResourceId" if has_real_resource else "ServiceName",
        "usage_drivers": usage_drivers,
        "tags": {
            "required": list(req_tags),
            "spend_pct": tag_cov_pct,
            "row_pct": round(tagged_all_rows / row_count * 100.0, 1) if row_count else 0.0,
            "untagged_usd": round(float(total_pos_spend - tagged_all_spend), 2),
            "per_tag": per_tag_summary,
            "untagged_by_provider": [
                {"provider": p, "usd": round(float(u), 2)}
                for p, u in sorted(untagged_by_prov.items(), key=lambda x: x[1], reverse=True)
            ],
        },
        "hygiene": {
            "score": score,
            "deductions": deductions,
            "required_present": len(REQUIRED_COLUMNS) - len(missing_req),
            "required_total": len(REQUIRED_COLUMNS),
            "recommended_present": len(RECOMMENDED_COLUMNS) - len(missing_rec),
            "recommended_total": len(RECOMMENDED_COLUMNS),
            "missing_required": missing_req,
            "missing_recommended": missing_rec,
            "invalid_cost_rows": invalid_cost_rows,
            "missing_region_rows": missing_region_rows,
            "missing_resource_rows": missing_resource_rows,
            "credit_rows": credit_rows,
            "tax_rows": tax_rows,
        },
    }


_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en" data-theme="dark">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="__CSP__">
<title>focus-lint FinOps Command Center</title>
<style>
:root{
  --bg:#0b0e13;--surf:#11161d;--elev:#161c25;--bdr:#252e3a;--bdr-sub:#1d2530;
  --txt:#e6edf3;--mut:#9aa6b2;--cyan:#38bdf8;--slate:#64748b;--em:#34d399;
  --amb:#fbbf24;--rose:#f87171;--accent-bg:#132536;--btn:#1a222d;--btn-h:#222c3a;
  --p0:#38bdf8;--p1:#34d399;--p2:#fbbf24;--p3:#94a3b8;--p4:#f87171;
  --font:ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
  --mono:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;
}
[data-theme="light"]{
  --bg:#f6f8fa;--surf:#ffffff;--elev:#f0f3f6;--bdr:#d0d7de;--bdr-sub:#e5e9ee;
  --txt:#141920;--mut:#4b5563;--cyan:#0284c7;--slate:#475569;--em:#047857;
  --amb:#b45309;--rose:#be123c;--accent-bg:#e0f2fe;--btn:#f3f4f6;--btn-h:#e5e7eb;
  --p0:#0284c7;--p1:#047857;--p2:#b45309;--p3:#475569;--p4:#be123c;
}
*,*::before,*::after{box-sizing:border-box}
html,body{margin:0;padding:0;background:var(--bg);color:var(--txt);font:14px/1.45 var(--font);-webkit-font-smoothing:antialiased}
.num{font-variant-numeric:tabular-nums;font-family:var(--mono)}
.mono{font-family:var(--mono)}
a{color:var(--cyan)}
button,select,input{font:inherit;color:var(--txt)}
button{background:var(--btn);border:1px solid var(--bdr);border-radius:6px;padding:6px 10px;cursor:pointer;transition:background 150ms ease-out,border-color 150ms ease-out}
button:hover{background:var(--btn-h)}
button:focus-visible,select:focus-visible,input:focus-visible,summary:focus-visible{outline:2px solid var(--cyan);outline-offset:2px}
button.active{background:var(--accent-bg);border-color:var(--cyan);color:var(--cyan)}
button.primary{background:var(--cyan);border-color:var(--cyan);color:#06121c;font-weight:600}
[data-theme="light"] button.primary{color:#fff}
.hdr{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:12px;padding:12px 20px;background:var(--surf);border-bottom:1px solid var(--bdr)}
.brand{display:flex;align-items:center;gap:10px}
.brand h1{margin:0;font-size:16px;font-weight:600;letter-spacing:-0.01em}
.brand span{font-size:12px;color:var(--mut);font-family:var(--mono)}
.hdr-actions{display:flex;flex-wrap:wrap;align-items:center;gap:8px}
.filters{position:sticky;top:0;z-index:20;display:flex;flex-wrap:wrap;align-items:center;gap:8px;padding:10px 20px;background:var(--surf);border-bottom:1px solid var(--bdr)}
.fgrp{display:flex;align-items:center;gap:4px;flex-wrap:wrap}
.flbl{font-size:12px;color:var(--mut);margin-right:2px}
select,input[type="search"]{background:var(--bg);border:1px solid var(--bdr);border-radius:6px;padding:5px 8px;min-height:32px}
.tabs{display:flex;gap:4px;padding:0 20px;background:var(--surf);border-bottom:1px solid var(--bdr);overflow-x:auto}
.tab{border:0;border-bottom:2px solid transparent;border-radius:0;background:transparent;padding:10px 12px;color:var(--mut);white-space:nowrap}
.tab:hover{color:var(--txt);background:transparent}
.tab.active{color:var(--txt);border-bottom-color:var(--cyan);background:transparent}
main{max-width:1440px;margin:0 auto;padding:16px 20px 32px;display:flex;flex-direction:column;gap:16px}
.panel{display:none;flex-direction:column;gap:16px}
.panel.active{display:flex}
.grid{display:grid;gap:12px}
.g5{grid-template-columns:repeat(5,minmax(0,1fr))}
.g3{grid-template-columns:repeat(3,minmax(0,1fr))}
.g2{grid-template-columns:repeat(2,minmax(0,1fr))}
.g21{grid-template-columns:minmax(0,2fr) minmax(0,1fr)}
.card{background:var(--surf);border:1px solid var(--bdr);border-radius:8px;padding:14px 16px;display:flex;flex-direction:column;gap:8px;min-width:0}
.card-hdr{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap}
.card h2,.card h3{margin:0;font-size:13px;font-weight:600;color:var(--txt)}
.kpi-lbl{font-size:12px;color:var(--mut)}
.kpi-val{font-size:22px;font-weight:600;line-height:1.15;letter-spacing:-0.02em}
.kpi-sub{font-size:12px;color:var(--mut);display:flex;align-items:center;justify-content:space-between;gap:8px}
.pos{color:var(--em)}.neg{color:var(--rose)}.warn{color:var(--amb)}.info{color:var(--cyan)}
.bar{height:6px;background:var(--elev);border-radius:3px;overflow:hidden;display:flex;width:100%}
.bar>span{height:100%;display:block}
.chip{display:inline-flex;align-items:center;gap:4px;font-size:11px;padding:2px 7px;border:1px solid var(--bdr);border-radius:4px;background:var(--elev);color:var(--txt);cursor:pointer;white-space:nowrap}
.chip.crit{border-color:var(--rose);color:var(--rose)}
.chip.high{border-color:var(--amb);color:var(--amb)}
.chip.med{border-color:var(--cyan);color:var(--cyan)}
.chip.low{border-color:var(--slate);color:var(--mut)}
.chip.ok{border-color:var(--em);color:var(--em)}
.chips{display:flex;flex-wrap:wrap;gap:6px}
.svg-wrap{width:100%;position:relative}
.svg-wrap svg{width:100%;height:auto;display:block}
.gauge-row{display:flex;align-items:center;gap:14px}
.gauge-meta{display:flex;flex-direction:column;gap:6px;flex:1;min-width:0}
.tbl-wrap{overflow-x:auto;border:1px solid var(--bdr-sub);border-radius:6px}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{padding:8px 10px;text-align:left;border-bottom:1px solid var(--bdr-sub);vertical-align:top}
th{font-size:12px;font-weight:600;color:var(--mut);background:var(--elev);white-space:nowrap}
th.sort{cursor:pointer;user-select:none}
td.r,th.r{text-align:right}
tr:last-child td{border-bottom:0}
tbody tr.click{cursor:pointer}
tbody tr.click:hover{background:var(--elev)}
.drawer{background:var(--elev);padding:12px;font-size:12px}
.drawer pre{margin:6px 0 0;padding:8px 10px;background:var(--bg);border:1px solid var(--bdr);border-radius:6px;overflow-x:auto;font:12px/1.4 var(--mono)}
.sim{display:grid;grid-template-columns:1fr 1fr;gap:12px}
.sim label{display:flex;flex-direction:column;gap:4px;font-size:12px;color:var(--mut)}
.sim input[type="range"]{width:100%;accent-color:var(--cyan)}
.dropzone{border:1px dashed var(--bdr);border-radius:8px;padding:12px 16px;display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px;background:var(--elev);font-size:12px;color:var(--mut)}
.dropzone.over{border-color:var(--cyan);background:var(--accent-bg);color:var(--txt)}
.heat{display:grid;grid-template-columns:repeat(auto-fill,minmax(26px,1fr));gap:4px}
.hcell{aspect-ratio:1;border-radius:4px;border:1px solid transparent;cursor:pointer;position:relative;display:flex;align-items:center;justify-content:center;font-size:9px;color:var(--txt)}
.hcell.anom{border:2px solid var(--rose)}
.tip{position:fixed;pointer-events:none;z-index:99;background:var(--elev);color:var(--txt);border:1px solid var(--bdr);border-radius:6px;padding:6px 8px;font-size:12px;max-width:280px;display:none}
.exec-hide{}
body.view-exec .exec-hide{display:none!important}
.takeaways{margin:0;padding-left:18px;font-size:13px;display:flex;flex-direction:column;gap:4px}
.seg{display:inline-flex;border:1px solid var(--bdr);border-radius:6px;overflow:hidden}
.seg button{border:0;border-right:1px solid var(--bdr);border-radius:0;padding:4px 8px;font-size:12px}
.seg button:last-child{border-right:0}
.muted{color:var(--mut)}
.empty{padding:16px;color:var(--mut);font-size:13px;text-align:center}
@media(max-width:1100px){.g5{grid-template-columns:repeat(2,minmax(0,1fr))}.g3,.g21{grid-template-columns:minmax(0,1fr)}}
@media(max-width:760px){.g5,.g2,.sim{grid-template-columns:minmax(0,1fr)}.hdr,.filters,.tabs,main{padding-left:12px;padding-right:12px}}
@media print{
  .filters,.hdr-actions,.dropzone,.tabs,#tip{display:none!important}
  .panel{display:flex!important;break-inside:avoid}
  body{background:#fff;color:#111}
  .card{border-color:#ccc;background:#fff;break-inside:avoid}
}
</style>
</head>
<body>
<header class="hdr">
  <div class="brand">
    <h1>focus-lint Command Center</h1>
    <span id="metaLine"></span>
  </div>
  <div class="hdr-actions">
    <div class="seg" role="group" aria-label="View mode">
      <button id="viewEng" class="active" type="button">Engineer</button>
      <button id="viewExec" type="button">Executive</button>
    </div>
    <button id="themeBtn" type="button" aria-label="Toggle theme">Light</button>
    <button id="dlCsvBtn" type="button">Export CSV</button>
    <button id="cpMdBtn" type="button">Copy Brief</button>
    <button id="cpJsonBtn" type="button" class="exec-hide">Copy JSON</button>
  </div>
</header>

<div class="filters" role="region" aria-label="Global filters">
  <div class="fgrp" role="group" aria-label="Time range">
    <span class="flbl">Range</span>
    <div class="seg" id="rangeSeg">
      <button data-r="7" type="button">7d</button>
      <button data-r="14" type="button">14d</button>
      <button data-r="30" type="button">30d</button>
      <button data-r="0" class="active" type="button">All</button>
    </div>
  </div>
  <div class="fgrp" id="provPills"></div>
  <div class="fgrp">
    <label class="flbl" for="svcSel">Service</label>
    <select id="svcSel"><option value="">All services</option></select>
  </div>
  <div class="fgrp">
    <div class="seg" id="catSeg" role="group" aria-label="Charge category filter">
      <button data-c="usage" class="active" type="button">Usage only</button>
      <button data-c="all" type="button">All incl. Credits/Tax</button>
    </div>
  </div>
  <div class="fgrp" id="activeChips"></div>
  <button id="resetBtn" type="button">Reset All</button>
</div>

<nav class="tabs" role="tablist" aria-label="Dashboard sections">
  <button class="tab active" role="tab" aria-selected="true" data-tab="overview" type="button">Overview</button>
  <button class="tab" role="tab" aria-selected="false" data-tab="drivers" type="button">Drivers &amp; Variance</button>
  <button class="tab" role="tab" aria-selected="false" data-tab="anomalies" type="button">Anomaly Triage</button>
  <button class="tab" role="tab" aria-selected="false" data-tab="hygiene" type="button">Hygiene &amp; Governance</button>
</nav>

<main>
  <section id="tab-overview" class="panel active" role="tabpanel">
    <div class="grid g5" id="kpiGrid"></div>
    <div class="grid g3">
      <div class="card" id="budgetGaugeCard"></div>
      <div class="card" id="tagGaugeCard"></div>
      <div class="card" id="hygieneGaugeCard"></div>
    </div>
    <div class="card" id="impactCard"></div>
    <div class="grid g21">
      <div class="card">
        <div class="card-hdr">
          <h2>Daily Spend &amp; 7d Forecast</h2>
          <div class="seg" id="trendMode">
            <button data-m="total" class="active" type="button">Total + Forecast</button>
            <button data-m="stack" type="button">Stacked Providers</button>
          </div>
        </div>
        <div class="svg-wrap" id="trendChart"></div>
      </div>
      <div class="card">
        <div class="card-hdr">
          <h2>Spend Mix</h2>
          <div class="seg" id="donutMode">
            <button data-m="provider" class="active" type="button">Provider</button>
            <button data-m="service" type="button">Service</button>
          </div>
        </div>
        <div class="svg-wrap" id="donutChart"></div>
      </div>
    </div>
    <div class="grid g2">
      <div class="card">
        <div class="card-hdr"><h2>Daily Spend Heatmap</h2><span class="muted" id="heatMeta"></span></div>
        <div class="heat" id="heatmap"></div>
      </div>
      <div class="card">
        <div class="card-hdr"><h2>What-If Budget Simulator</h2><span class="num muted" id="simSavings"></span></div>
        <div class="sim">
          <label>Monthly Budget (<span class="num" id="simBudLbl"></span>)
            <input id="simBudget" type="range" min="100" max="50000" step="100">
          </label>
          <label>Commitment Discount (<span class="num" id="simDiscLbl">0%</span>)
            <input id="simDisc" type="range" min="0" max="50" step="1" value="0">
          </label>
        </div>
        <div id="simSummary" class="kpi-sub"></div>
        <h3 style="margin-top:6px">Executive Takeaways</h3>
        <ul class="takeaways" id="takeaways"></ul>
      </div>
    </div>
    <div class="dropzone" id="dropzone" tabindex="0">
      <span>Drop any local FOCUS CSV to re-render offline in your browser (zero upload).</span>
      <input id="csvInput" type="file" accept=".csv" aria-label="Load local FOCUS CSV">
    </div>
  </section>

  <section id="tab-drivers" class="panel" role="tabpanel">
    <div class="grid g2">
      <div class="card">
        <div class="card-hdr"><h2>Top Cost Movers (1st vs 2nd Half Daily Avg)</h2></div>
        <div class="svg-wrap" id="waterfallChart"></div>
      </div>
      <div class="card">
        <div class="card-hdr">
          <h2 id="paretoTitle">Pareto 80/20 Concentration</h2>
          <span class="chip med" id="paretoBadge"></span>
        </div>
        <div class="svg-wrap" id="paretoChart"></div>
      </div>
    </div>
    <div class="grid g2">
      <div class="card">
        <div class="card-hdr"><h2>Top Usage Drivers</h2></div>
        <div class="tbl-wrap" id="driversTable"></div>
      </div>
      <div class="card">
        <div class="card-hdr"><h2>Tag Allocation Matrix</h2></div>
        <div class="tbl-wrap" id="tagMatrix"></div>
      </div>
    </div>
  </section>

  <section id="tab-anomalies" class="panel" role="tabpanel">
    <div class="card">
      <div class="card-hdr">
        <h2>Anomaly Score vs Dollar Impact</h2>
        <div class="chips" id="scatterLegend">
          <span class="chip" data-drv="volume">volume</span>
          <span class="chip" data-drv="unit_price">unit_price</span>
          <span class="chip" data-drv="mixed">mixed</span>
          <span class="chip" data-drv="unknown">unknown</span>
        </div>
      </div>
      <div class="svg-wrap" id="scatterChart"></div>
    </div>
    <div class="card">
      <div class="card-hdr">
        <h2>Anomaly Triage Queue</h2>
        <div class="fgrp">
          <div class="chips" id="sevFilter"></div>
          <input id="anomSearch" type="search" placeholder="Search ( / )" aria-label="Search anomalies">
        </div>
      </div>
      <div class="tbl-wrap" id="anomTable"></div>
    </div>
  </section>

  <section id="tab-hygiene" class="panel" role="tabpanel">
    <div class="grid g2">
      <div class="card">
        <div class="card-hdr"><h2>Schema Column Audit</h2></div>
        <div id="schemaAudit"></div>
      </div>
      <div class="card">
        <div class="card-hdr"><h2>Charge Category Reconciliation</h2></div>
        <div class="tbl-wrap" id="catRecon"></div>
      </div>
    </div>
    <div class="grid g2">
      <div class="card">
        <div class="card-hdr"><h2>Data Quality Counters</h2></div>
        <div class="tbl-wrap" id="dqCounters"></div>
      </div>
      <div class="card">
        <div class="card-hdr"><h2>Untagged Spend by Provider</h2></div>
        <div class="tbl-wrap" id="untaggedProv"></div>
      </div>
    </div>
  </section>
</main>

<div id="tip" class="tip" role="status" aria-live="polite"></div>

<script id="rawData" type="application/json">__DATA__</script>
<script>
(function(){
"use strict";
const $=id=>document.getElementById(id);
const esc=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const safeCell=v=>{const s=String(v??"");return /^[=+\-@\t\r]/.test(s)?"'"+s:s;};
const fmt$=v=>{const n=+v||0,a=Math.abs(n);return (n<0?"-":"")+"$"+a.toLocaleString("en-US",{minimumFractionDigits:a<100?2:0,maximumFractionDigits:a<100?2:0});};
const fmtPct=v=>v==null?"n/a":(v>0?"+":"")+Number(v).toFixed(1)+"%";
const pColors=["var(--p0)","var(--p1)","var(--p2)","var(--p3)","var(--p4)"];
const drvColor={volume:"var(--cyan)",unit_price:"var(--amb)",mixed:"var(--rose)",unknown:"var(--slate)"};
const sevRank={CRITICAL:4,HIGH:3,MEDIUM:2,LOW:1};

let DATA=JSON.parse($("rawData").textContent);
let st={range:0,prov:"",svc:"",cat:"usage",trend:"total",donut:"provider",sev:"",drv:"",search:"",sortCol:"sev",sortDir:-1,openKey:null,disc:0,budget:DATA.budget_usd||1000,view:"eng"};

const tip=$("tip");
function showTip(ev,html){tip.innerHTML=html;tip.style.display="block";const x=Math.min(window.innerWidth-290,ev.clientX+12),y=Math.min(window.innerHeight-90,ev.clientY+12);tip.style.left=x+"px";tip.style.top=y+"px";}
function hideTip(){tip.style.display="none";}

function initTheme(){
  const saved=localStorage.getItem("fl_theme");
  const pref=saved||(window.matchMedia&&window.matchMedia("(prefers-color-scheme: light)").matches?"light":"dark");
  document.documentElement.dataset.theme=pref;
  $("themeBtn").textContent=pref==="dark"?"Light":"Dark";
}
$("themeBtn").onclick=()=>{const next=document.documentElement.dataset.theme==="dark"?"light":"dark";document.documentElement.dataset.theme=next;localStorage.setItem("fl_theme",next);$("themeBtn").textContent=next==="dark"?"Light":"Dark";};
$("viewEng").onclick=()=>{st.view="eng";document.body.classList.remove("view-exec");$("viewEng").classList.add("active");$("viewExec").classList.remove("active");};
$("viewExec").onclick=()=>{st.view="exec";document.body.classList.add("view-exec");$("viewExec").classList.add("active");$("viewEng").classList.remove("active");};

function switchTab(id){
  document.querySelectorAll(".tab").forEach(b=>{const on=b.dataset.tab===id;b.classList.toggle("active",on);b.setAttribute("aria-selected",on);});
  document.querySelectorAll(".panel").forEach(p=>p.classList.toggle("active",p.id==="tab-"+id));
}
document.querySelectorAll(".tab").forEach(b=>b.onclick=()=>switchTab(b.dataset.tab));

function filteredRows(){
  const ds=DATA.dates,n=ds.length,minI=st.range>0?Math.max(0,n-st.range):0;
  return DATA.cube.filter(r=>{
    if(r[0]<minI)return false;
    if(st.cat==="usage"&&r[3]!==1)return false;
    if(st.prov&&DATA.providers[r[1]]!==st.prov)return false;
    if(st.svc&&DATA.services[r[2]]!==st.svc)return false;
    return true;
  });
}

function filteredAnoms(){
  const ds=DATA.dates,minDate=st.range>0&&ds.length?ds[Math.max(0,ds.length-st.range)]:"";
  return DATA.anomalies.filter(a=>{
    if(minDate&&a.date<minDate)return false;
    if(st.prov&&(a.dimensions.ProviderName||"")!==st.prov)return false;
    if(st.svc&&(a.dimensions.ServiceName||"")!==st.svc)return false;
    if(st.sev&&a.severity!==st.sev)return false;
    if(st.drv&&a.driver!==st.drv)return false;
    if(st.search){
      const hay=(a.date+" "+Object.values(a.dimensions).join(" ")+" "+a.rule+" "+a.driver).toLowerCase();
      if(!hay.includes(st.search.toLowerCase()))return false;
    }
    return true;
  });
}

function linReg(vals){
  const n=vals.length;if(n<2)return {slope:0,intercept:vals[0]||0};
  let sx=0,sy=0,sxy=0,sxx=0;
  for(let i=0;i<n;i++){sx+=i;sy+=vals[i];sxy+=i*vals[i];sxx+=i*i;}
  const d=n*sxx-sx*sx;if(!d)return {slope:0,intercept:sy/n};
  const slope=(n*sxy-sx*sy)/d;
  return {slope,intercept:(sy-slope*sx)/n};
}

function sparkSVG(vals){
  if(!vals.length)return "";
  const w=120,h=28,mx=Math.max(...vals,1),mn=Math.min(...vals,0),sp=Math.max(1,mx-mn);
  const pts=vals.map((v,i)=>`${(i/Math.max(1,vals.length-1)*w).toFixed(1)},${(h-2-(v-mn)/sp*(h-4)).toFixed(1)}`).join(" ");
  return `<svg viewBox="0 0 ${w} ${h}" width="${w}" height="${h}" aria-hidden="true"><polyline fill="none" stroke="var(--cyan)" stroke-width="1.5" points="${pts}"/></svg>`;
}

function arcGauge(pct,label,color,semi){
  const p=Math.max(0,Math.min(100,pct));
  if(semi){
    const r=44,cx=60,cy=56,c=Math.PI*r,off=c*(1-p/100);
    return `<svg viewBox="0 0 120 68" width="120" height="68" aria-label="${esc(label)}"><path d="M ${cx-r} ${cy} A ${r} ${r} 0 0 1 ${cx+r} ${cy}" fill="none" stroke="var(--elev)" stroke-width="10" stroke-linecap="round"/><path d="M ${cx-r} ${cy} A ${r} ${r} 0 0 1 ${cx+r} ${cy}" fill="none" stroke="${color}" stroke-width="10" stroke-linecap="round" stroke-dasharray="${c.toFixed(1)}" stroke-dashoffset="${off.toFixed(1)}"/><text x="${cx}" y="${cy-8}" text-anchor="middle" fill="var(--txt)" font-size="16" font-weight="600" class="num">${p.toFixed(0)}%</text></svg>`;
  }
  const r=36,cx=46,cy=46,c=2*Math.PI*r,off=c*(1-p/100);
  return `<svg viewBox="0 0 92 92" width="92" height="92" aria-label="${esc(label)}"><circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="var(--elev)" stroke-width="9"/><circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="${color}" stroke-width="9" stroke-linecap="round" transform="rotate(-90 ${cx} ${cy})" stroke-dasharray="${c.toFixed(1)}" stroke-dashoffset="${off.toFixed(1)}"/><text x="${cx}" y="${cy+5}" text-anchor="middle" fill="var(--txt)" font-size="15" font-weight="600" class="num">${p.toFixed(0)}%</text></svg>`;
}

function buildFilters(){
  $("metaLine").textContent=`v${DATA.version} | ${DATA.source} | ${DATA.row_count.toLocaleString()} rows | ${DATA.currencies.join(",")}`;
  const pp=$("provPills");pp.innerHTML='<span class="flbl">Provider</span>';
  DATA.providers.forEach(p=>{
    const b=document.createElement("button");b.type="button";b.textContent=p;b.className=st.prov===p?"active":"";
    b.onclick=()=>{st.prov=st.prov===p?"":p;render();};pp.appendChild(b);
  });
  const sel=$("svcSel"),cur=st.svc;
  sel.innerHTML='<option value="">All services</option>'+DATA.services.map(s=>`<option value="${esc(s)}"${s===cur?" selected":""}>${esc(s)}</option>`).join("");
  const maxB=Math.max(5000,Math.ceil(Math.max(DATA.budget_usd,DATA.total_effective*2)/1000)*1000);
  const sb=$("simBudget");sb.max=maxB;sb.step=maxB>20000?500:100;sb.value=st.budget;
}

function renderActiveChips(){
  const ac=$("activeChips");const out=[];
  if(st.range)out.push(`<span class="chip" data-clr="range">Last ${st.range}d &times;</span>`);
  if(st.prov)out.push(`<span class="chip" data-clr="prov">${esc(st.prov)} &times;</span>`);
  if(st.svc)out.push(`<span class="chip" data-clr="svc">${esc(st.svc)} &times;</span>`);
  if(st.cat==="all")out.push(`<span class="chip" data-clr="cat">Incl. Credits/Tax &times;</span>`);
  if(st.sev)out.push(`<span class="chip" data-clr="sev">${esc(st.sev)} &times;</span>`);
  if(st.drv)out.push(`<span class="chip" data-clr="drv">${esc(st.drv)} &times;</span>`);
  ac.innerHTML=out.join("");
  ac.querySelectorAll("[data-clr]").forEach(el=>el.onclick=()=>{
    const k=el.dataset.clr;if(k==="range")st.range=0;else if(k==="cat")st.cat="usage";else st[k]="";render();
  });
}

function cliSnippet(a){
  const p=(a.dimensions.ProviderName||"").toLowerCase(),svc=a.dimensions.ServiceName||"service",reg=a.dimensions.RegionId||"region",sub=a.dimensions.SubAccountId||"account",res=(a.top_resource_ids&&a.top_resource_ids[0]?a.top_resource_ids[0].resource_id:"<resource-id>");
  if(p.includes("google")||p.includes("gcp"))return `bq query --use_legacy_sql=false "SELECT usage_start_time, sku.description, SUM(cost) AS cost FROM billing_export WHERE project.id='${sub}' AND service.description='${svc}' AND DATE(usage_start_time)='${a.date}' GROUP BY 1,2 ORDER BY cost DESC LIMIT 10"`;
  if(p.includes("aws"))return `aws ce get-cost-and-usage --time-period Start=${a.date},End=${a.date} --granularity DAILY --metrics UnblendedCost --filter '{"Dimensions":{"Key":"SERVICE","Values":["${svc}"]}}'`;
  if(p.includes("azure"))return `az consumption usage list --start-date ${a.date} --end-date ${a.date} --query "[?contains(instanceId,'${res}')]"`;
  return `focus-lint anomalies ${DATA.source} --group-by ProviderName,ServiceName,ResourceId --format json`;
}

function render(){
  buildFilters();renderActiveChips();
  const rows=filteredRows(),anoms=filteredAnoms();
  const ds=DATA.dates,n=ds.length,minI=st.range>0?Math.max(0,n-st.range):0;
  const activeDates=ds.slice(minI);
  const dailyMap=new Map(activeDates.map(d=>[d,0]));
  const dailyProv=new Map(activeDates.map(d=>[d,{}]));
  const provTot=new Map(),svcTot=new Map();
  const discMult=1-st.disc/100;
  let totalEff=0;
  for(const [di,pi,si,_u,val] of rows){
    const d=ds[di],p=DATA.providers[pi],s=DATA.services[si],v=val*discMult;
    totalEff+=v;
    dailyMap.set(d,(dailyMap.get(d)||0)+v);
    const pm=dailyProv.get(d);pm[p]=(pm[p]||0)+v;
    provTot.set(p,(provTot.get(p)||0)+v);
    svcTot.set(s,(svcTot.get(s)||0)+v);
  }
  const dailyVals=activeDates.map(d=>dailyMap.get(d)||0);
  const half=Math.floor(dailyVals.length/2);
  const firstAvg=half>0?dailyVals.slice(0,half).reduce((a,b)=>a+b,0)/half:0;
  const secondAvg=(dailyVals.length-half)>0?dailyVals.slice(half).reduce((a,b)=>a+b,0)/(dailyVals.length-half):0;
  const popPct=firstAvg>0?((secondAvg-firstAvg)/firstAvg*100):null;
  const daysObs=Math.max(1,activeDates.length),dailyAvg=totalEff/daysObs,runRate=dailyAvg*30;
  const billedBase=st.prov||st.svc||st.range?totalEff*(DATA.total_effective>0?DATA.total_billed/DATA.total_effective:1):DATA.total_billed;
  const savings=billedBase-totalEff;
  const discPct=billedBase>0?((billedBase-totalEff)/billedBase*100):0;
  const riskUsd=anoms.reduce((a,x)=>a+Math.max(0,x.delta_usd),0);
  const sevCounts={CRITICAL:0,HIGH:0,MEDIUM:0,LOW:0};
  anoms.forEach(a=>sevCounts[a.severity]=(sevCounts[a.severity]||0)+1);
  const budUtil=st.budget>0?(runRate/st.budget*100):0;
  const budStatus=budUtil>100?["over-budget","var(--rose)","neg"]:budUtil>=85?["at-risk","var(--amb)","warn"]:["on-track","var(--em)","pos"];

  // 5 KPI Cards
  $("kpiGrid").innerHTML=`
    <div class="card"><span class="kpi-lbl">Effective Spend</span><div class="kpi-val num">${fmt$(totalEff)}</div><div class="kpi-sub"><span class="${popPct>10?"neg":popPct<0?"pos":"muted"} num">${popPct==null?"Single period":"PoP "+fmtPct(popPct)}</span>${sparkSVG(dailyVals)}</div></div>
    <div class="card"><span class="kpi-lbl">Billed Cost</span><div class="kpi-val num">${fmt$(billedBase)}</div><div class="bar"><span style="width:${billedBase>0?Math.min(100,totalEff/billedBase*100):100}%;background:var(--cyan)"></span></div><div class="kpi-sub"><span class="${savings>=0?"pos":"muted"} num">Savings ${fmt$(savings)}</span><span class="num">${billedBase>0?(totalEff/billedBase*100).toFixed(0):0}% eff</span></div></div>
    <div class="card"><span class="kpi-lbl">30-Day Run Rate</span><div class="kpi-val num">${fmt$(runRate)}</div><div class="bar"><span style="width:${Math.min(100,budUtil)}%;background:${budStatus[1]}"></span></div><div class="kpi-sub"><span class="${budStatus[2]} num">${budUtil.toFixed(1)}% of ${fmt$(st.budget)}</span><span class="num">${fmt$(dailyAvg)}/d</span></div></div>
    <div class="card"><span class="kpi-lbl">Active Anomalies</span><div class="kpi-val num">${anoms.length}</div><div class="bar">${[["CRITICAL","var(--rose)"],["HIGH","var(--amb)"],["MEDIUM","var(--cyan)"],["LOW","var(--slate)"]].map(([k,c])=>`<span style="width:${anoms.length?sevCounts[k]/anoms.length*100:0}%;background:${c}"></span>`).join("")}</div><div class="kpi-sub"><span class="${riskUsd>0?"neg":"pos"} num">${fmt$(riskUsd)} at risk</span><span>${DATA.suppressed_count} suppressed</span></div></div>
    <div class="card"><span class="kpi-lbl">Effective Discount</span><div class="kpi-val num">${discPct.toFixed(1)}%</div><div class="bar"><span style="width:${Math.max(0,Math.min(100,discPct))}%;background:var(--em)"></span></div><div class="kpi-sub"><span class="num">Credits ${fmt$(DATA.total_credits)}</span><span class="num">Tax ${fmt$(DATA.total_taxes)}</span></div></div>
  `;

  // 3 Gauge Cards
  const overrunDay=dailyAvg>0&&st.budget>0?Math.ceil(st.budget/dailyAvg):null;
  $("budgetGaugeCard").innerHTML=`<div class="card-hdr"><h2>Budget Burn Gauge</h2><span class="chip ${budUtil>100?"crit":budUtil>=85?"high":"ok"}">${budStatus[0]}</span></div><div class="gauge-row">${arcGauge(budUtil,"Budget burn",budStatus[1],true)}<div class="gauge-meta"><span class="num">Projected 30d: ${fmt$(runRate)}</span><span class="num muted">Budget: ${fmt$(st.budget)}</span><span class="num ${budStatus[2]}">${overrunDay&&overrunDay<=30?"Overrun day "+overrunDay:"Within 30d window"}</span></div></div>`;

  const tc=DATA.tags;
  const tColor=tc.spend_pct>=80?"var(--em)":tc.spend_pct>=50?"var(--amb)":"var(--rose)";
  $("tagGaugeCard").innerHTML=`<div class="card-hdr"><h2>Tag Allocation Coverage</h2><span class="num muted">${fmt$(tc.untagged_usd)} untagged</span></div><div class="gauge-row">${arcGauge(tc.spend_pct,"Tag coverage",tColor,false)}<div class="gauge-meta">${tc.per_tag.map(t=>`<div><div class="kpi-sub"><span class="mono">${esc(t.tag)}</span><span class="num">${t.spend_pct}%</span></div><div class="bar"><span style="width:${t.spend_pct}%;background:${t.spend_pct>=80?"var(--em)":t.spend_pct>=50?"var(--amb)":"var(--rose)"}"></span></div></div>`).join("")}</div></div>`;

  const hy=DATA.hygiene,hColor=hy.score>=85?"var(--em)":hy.score>=65?"var(--amb)":"var(--rose)";
  $("hygieneGaugeCard").innerHTML=`<div class="card-hdr"><h2>Schema &amp; Hygiene Score</h2><span class="num muted">${hy.required_present}/${hy.required_total} req cols</span></div><div class="gauge-row">${arcGauge(hy.score,"Hygiene score",hColor,true)}<div class="gauge-meta"><div class="chips">${hy.deductions.length?hy.deductions.map(d=>`<span class="chip high" data-jump="hygiene">-${d.points} ${esc(d.label)}</span>`).join(""):'<span class="chip ok">Zero deductions</span>'}</div></div></div>`;
  $("hygieneGaugeCard").querySelectorAll("[data-jump]").forEach(el=>el.onclick=()=>switchTab(el.dataset.jump));

  // Anomaly Impact Breakdown
  const sevRisk={CRITICAL:0,HIGH:0,MEDIUM:0,LOW:0};
  DATA.anomalies.forEach(a=>sevRisk[a.severity]=(sevRisk[a.severity]||0)+Math.max(0,a.delta_usd));
  const totAllAnom=DATA.anomalies.length;
  $("impactCard").innerHTML=`<div class="card-hdr"><h2>Anomaly Impact Breakdown</h2><span class="muted num">${totAllAnom} active | ${DATA.suppressed_count} suppressed</span></div><div class="bar" style="height:10px">${[["CRITICAL","var(--rose)"],["HIGH","var(--amb)"],["MEDIUM","var(--cyan)"],["LOW","var(--slate)"]].map(([k,c])=>`<span style="width:${totAllAnom?DATA.anomalies.filter(x=>x.severity===k).length/totAllAnom*100:0}%;background:${c}" title="${k}"></span>`).join("")}</div><div class="chips">${[["CRITICAL","crit"],["HIGH","high"],["MEDIUM","med"],["LOW","low"]].map(([k,cls])=>{const cnt=DATA.anomalies.filter(x=>x.severity===k).length;return `<span class="chip ${cls}" data-sev="${k}">${k}: ${cnt} (${fmt$(sevRisk[k])})</span>`;}).join("")}</div>`;
  $("impactCard").querySelectorAll("[data-sev]").forEach(el=>el.onclick=()=>{st.sev=st.sev===el.dataset.sev?"":el.dataset.sev;switchTab("anomalies");render();});

  // Trend & Forecast Chart
  renderTrend(activeDates,dailyVals,dailyProv,anoms,discMult);
  // Donut Chart
  renderDonut(st.donut==="provider"?provTot:svcTot);
  // Heatmap
  renderHeatmap(activeDates,dailyVals,anoms);
  // Simulator & Takeaways
  $("simBudLbl").textContent=fmt$(st.budget);
  $("simDiscLbl").textContent=st.disc+"%";
  const baseRunRate=st.disc<100?runRate/Math.max(0.01,discMult):runRate;
  const annualSave=(baseRunRate-runRate)*12;
  $("simSavings").textContent=st.disc>0?`Annualized savings: ${fmt$(annualSave)}`:"Adjust sliders to model scenarios";
  $("simSummary").innerHTML=`<span>Baseline 30d: <strong class="num">${fmt$(baseRunRate)}</strong></span><span>Simulated 30d: <strong class="num ${budStatus[2]}">${fmt$(runRate)}</strong></span><span>${overrunDay&&overrunDay<=30?"Projected overrun: Day "+overrunDay:"No overrun in 30d"}</span>`;
  const topP=[...provTot.entries()].sort((a,b)=>b[1]-a[1])[0];
  $("takeaways").innerHTML=[
    topP?`Largest provider spend is ${esc(topP[0])} at ${fmt$(topP[1])} (${totalEff>0?(topP[1]/totalEff*100).toFixed(1):0}% of filtered spend).`:"No spend rows match active filters.",
    anoms.length?`${anoms.length} anomaly(s) represent ${fmt$(riskUsd)} delta; highest severity is ${anoms[0].severity}.`:"No anomalies exceed thresholds under current filters.",
    `Tag coverage is ${tc.spend_pct}% by spend (${fmt$(tc.untagged_usd)} untagged across ${tc.required.join(", ")}).`,
    `Hygiene score is ${hy.score}/100 with ${hy.invalid_cost_rows} invalid cost rows.`
  ].map(t=>`<li>${t}</li>`).join("");

  // Drivers tab
  renderWaterfall(activeDates,rows,discMult);
  renderPareto();
  renderDriversTables();
  // Anomalies tab
  renderScatter(anoms);
  renderAnomTable(anoms);
  // Hygiene tab
  renderHygiene();
}

function renderTrend(dates,vals,dailyProv,anoms,discMult){
  const W=680,H=230,pl=56,pr=18,pt=16,pb=28,pw=W-pl-pr,ph=H-pt-pb;
  if(!dates.length){$("trendChart").innerHTML='<div class="empty">No dates available.</div>';return;}
  const fcCount=st.trend==="total"?Math.min(7,Math.max(0,dates.length>=2?7:0)):0;
  const reg=linReg(vals);
  const fcVals=Array.from({length:fcCount},(_,i)=>Math.max(0,reg.intercept+reg.slope*(vals.length+i)));
  const roll=vals.map((_,i)=>{const s=vals.slice(Math.max(0,i-6),i+1);return s.reduce((a,b)=>a+b,0)/s.length;});
  const dailyBud=st.budget/30;
  const allMax=Math.max(...vals,...fcVals,dailyBud*1.05,1);
  const totalPts=dates.length+fcCount;
  const xAt=i=>pl+(i/Math.max(1,totalPts-1))*pw;
  const yAt=v=>pt+ph-(Math.max(0,v)/allMax)*ph;
  let svg=`<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Daily spend and 7 day forecast">`;
  for(let g=0;g<=3;g++){const gv=allMax*g/3,y=yAt(gv);svg+=`<line x1="${pl}" y1="${y}" x2="${W-pr}" y2="${y}" stroke="var(--bdr-sub)" stroke-width="1"/><text x="${pl-6}" y="${y+4}" text-anchor="end" fill="var(--mut)" font-size="10" class="num">${fmt$(gv)}</text>`;}
  if(st.trend==="stack"){
    const provs=DATA.providers.slice(0,5);
    const acc=dates.map(()=>0);
    provs.forEach((p,pi)=>{
      const lower=acc.slice(),upper=dates.map((d,i)=>{const v=(dailyProv.get(d)[p]||0);acc[i]+=v;return acc[i];});
      const pts=upper.map((v,i)=>`${xAt(i).toFixed(1)},${yAt(v).toFixed(1)}`).concat(lower.slice().reverse().map((v,i)=>`${xAt(dates.length-1-i).toFixed(1)},${yAt(v).toFixed(1)}`)).join(" ");
      svg+=`<polygon points="${pts}" fill="${pColors[pi%pColors.length]}" fill-opacity="0.72" stroke="var(--surf)" stroke-width="0.6"/>`;
    });
  }else{
    const area=`${xAt(0).toFixed(1)},${(pt+ph).toFixed(1)} `+vals.map((v,i)=>`${xAt(i).toFixed(1)},${yAt(v).toFixed(1)}`).join(" ")+` ${xAt(vals.length-1).toFixed(1)},${(pt+ph).toFixed(1)}`;
    svg+=`<polygon points="${area}" fill="var(--cyan)" fill-opacity="0.16"/>`;
    svg+=`<polyline fill="none" stroke="var(--cyan)" stroke-width="1.8" points="${vals.map((v,i)=>`${xAt(i).toFixed(1)},${yAt(v).toFixed(1)}`).join(" ")}"/>`;
    svg+=`<polyline fill="none" stroke="var(--slate)" stroke-width="1.4" stroke-dasharray="3,2" points="${roll.map((v,i)=>`${xAt(i).toFixed(1)},${yAt(v).toFixed(1)}`).join(" ")}"/>`;
    if(dailyBud<=allMax)svg+=`<line x1="${pl}" y1="${yAt(dailyBud)}" x2="${W-pr}" y2="${yAt(dailyBud)}" stroke="var(--amb)" stroke-width="1.2" stroke-dasharray="5,3"/><text x="${W-pr}" y="${yAt(dailyBud)-4}" text-anchor="end" fill="var(--amb)" font-size="10">Budget/d ${fmt$(dailyBud)}</text>`;
    if(fcCount){const fp=[`${xAt(vals.length-1).toFixed(1)},${yAt(vals[vals.length-1]).toFixed(1)}`].concat(fcVals.map((v,i)=>`${xAt(vals.length+i).toFixed(1)},${yAt(v).toFixed(1)}`)).join(" ");svg+=`<polyline fill="none" stroke="var(--em)" stroke-width="1.6" stroke-dasharray="4,3" points="${fp}"/>`;}
    const aDates=new Set(anoms.map(a=>a.date));
    dates.forEach((d,i)=>{if(aDates.has(d))svg+=`<rect x="${xAt(i)-4}" y="${yAt(vals[i])-4}" width="8" height="8" fill="var(--rose)" stroke="var(--surf)" stroke-width="1"/>`;});
  }
  // X labels & hover targets
  const step=Math.max(1,Math.ceil(dates.length/6));
  dates.forEach((d,i)=>{
    if(i%step===0||i===dates.length-1)svg+=`<text x="${xAt(i)}" y="${H-8}" text-anchor="middle" fill="var(--mut)" font-size="10" class="num">${d.slice(5)}</text>`;
    svg+=`<rect class="tht" data-d="${d}" data-v="${vals[i].toFixed(2)}" data-r="${roll[i].toFixed(2)}" x="${xAt(i)-6}" y="${pt}" width="12" height="${ph}" fill="transparent"/>`;
  });
  svg+="</svg>";
  $("trendChart").innerHTML=svg;
  $("trendChart").querySelectorAll(".tht").forEach(el=>{
    el.onmousemove=ev=>showTip(ev,`<strong>${esc(el.dataset.d)}</strong><br>Spend: <span class="num">${fmt$(el.dataset.v)}</span><br>7d avg: <span class="num">${fmt$(el.dataset.r)}</span>`);
    el.onmouseleave=hideTip;
  });
}

function renderDonut(map){
  const items=[...map.entries()].filter(([,v])=>v>0).sort((a,b)=>b[1]-a[1]).slice(0,5);
  const tot=items.reduce((a,x)=>a+x[1],0);
  if(!tot){$("donutChart").innerHTML='<div class="empty">No positive spend in selection.</div>';return;}
  const cx=96,cy=96,r=68,sw=22,c=2*Math.PI*r;let off=0;
  let svg=`<svg viewBox="0 0 320 192" role="img" aria-label="Spend mix donut">`;
  items.forEach(([k,v],i)=>{
    const len=c*(v/tot),col=pColors[i%pColors.length];
    const sel=(st.donut==="provider"?st.prov:st.svc)===k;
    svg+=`<circle class="dsl" data-k="${esc(k)}" data-v="${v.toFixed(2)}" cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="${col}" stroke-width="${sel?sw+4:sw}" stroke-dasharray="${len.toFixed(1)} ${c.toFixed(1)}" stroke-dashoffset="${(-off).toFixed(1)}" transform="rotate(-90 ${cx} ${cy})" style="cursor:pointer"/>`;
    off+=len;
    svg+=`<g class="dsl" data-k="${esc(k)}" data-v="${v.toFixed(2)}" style="cursor:pointer"><rect x="190" y="${26+i*28}" width="10" height="10" rx="2" fill="${col}"/><text x="206" y="${35+i*28}" fill="var(--txt)" font-size="11">${esc(k.slice(0,18))}</text><text x="314" y="${35+i*28}" text-anchor="end" fill="var(--mut)" font-size="11" class="num">${(v/tot*100).toFixed(0)}%</text></g>`;
  });
  svg+=`<text x="${cx}" y="${cy-2}" text-anchor="middle" fill="var(--mut)" font-size="10">${st.donut==="provider"?"Selected":"Service"}</text><text x="${cx}" y="${cy+14}" text-anchor="middle" fill="var(--txt)" font-size="13" font-weight="600" class="num">${fmt$(tot)}</text></svg>`;
  $("donutChart").innerHTML=svg;
  $("donutChart").querySelectorAll(".dsl").forEach(el=>{
    el.onclick=()=>{const k=el.dataset.k;if(st.donut==="provider")st.prov=st.prov===k?"":k;else st.svc=st.svc===k?"":k;render();};
    el.onmousemove=ev=>showTip(ev,`<strong>${esc(el.dataset.k)}</strong><br><span class="num">${fmt$(el.dataset.v)} (${(el.dataset.v/tot*100).toFixed(1)}%)</span>`);
    el.onmouseleave=hideTip;
  });
}

function renderHeatmap(dates,vals,anoms){
  const mx=Math.max(...vals,1),aSet=new Set(anoms.map(a=>a.date));
  $("heatMeta").textContent=`${dates.length} day(s) | red border = anomaly`;
  $("heatmap").innerHTML=dates.map((d,i)=>{
    const ratio=Math.max(0,vals[i]/mx);
    const alpha=(0.12+ratio*0.78).toFixed(2);
    const anom=aSet.has(d);
    return `<div class="hcell${anom?" anom":""}" style="background:rgba(56,189,248,${alpha})" data-d="${d}" data-v="${vals[i].toFixed(2)}" data-a="${anom?1:0}" title="${d}: ${fmt$(vals[i])}">${d.slice(8)}</div>`;
  }).join("");
  $("heatmap").querySelectorAll(".hcell").forEach(el=>{
    el.onmousemove=ev=>showTip(ev,`<strong>${esc(el.dataset.d)}</strong><br><span class="num">${fmt$(el.dataset.v)}</span>${el.dataset.a==="1"?'<br><span class="neg">Anomaly detected</span>':""}`);
    el.onmouseleave=hideTip;
  });
}

function renderWaterfall(dates,rows,discMult){
  const mid=Math.floor(dates.length/2);
  if(mid<1){$("waterfallChart").innerHTML='<div class="empty">Need at least 2 days to compare halves.</div>';return;}
  const d1=mid,d2=dates.length-mid,m1=new Map(),m2=new Map();
  for(const [di,_p,si,_u,v] of rows){const s=DATA.services[si];if(di<mid)m1.set(s,(m1.get(s)||0)+v*discMult);else m2.set(s,(m2.get(s)||0)+v*discMult);}
  const keys=new Set([...m1.keys(),...m2.keys()]);
  const deltas=[...keys].map(s=>({s,d:(m2.get(s)||0)/d2-(m1.get(s)||0)/d1})).sort((a,b)=>Math.abs(b.d)-Math.abs(a.d)).slice(0,8);
  const mx=Math.max(...deltas.map(x=>Math.abs(x.d)),1),W=560,H=Math.max(120,deltas.length*28+24),cx=W/2+40,bw=180;
  let svg=`<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Top cost movers waterfall"><line x1="${cx}" y1="8" x2="${cx}" y2="${H-8}" stroke="var(--bdr)"/>`;
  deltas.forEach((it,i)=>{
    const y=14+i*28,len=Math.abs(it.d)/mx*bw,x=it.d>=0?cx:cx-len,col=it.d>=0?"var(--rose)":"var(--em)";
    svg+=`<text x="8" y="${y+13}" fill="var(--txt)" font-size="11">${esc(it.s.slice(0,22))}</text><rect x="${x.toFixed(1)}" y="${y}" width="${Math.max(2,len).toFixed(1)}" height="18" rx="2" fill="${col}" fill-opacity="0.85"/><text x="${it.d>=0?(cx+len+6):(cx-len-6)}" y="${y+13}" text-anchor="${it.d>=0?"start":"end"}" fill="var(--mut)" font-size="10" class="num">${it.d>=0?"+":""}${fmt$(it.d)}/d</text>`;
  });
  $("waterfallChart").innerHTML=svg+"</svg>";
}

function renderPareto(){
  const items=DATA.top_resources.slice(0,10);
  $("paretoTitle").textContent=`Pareto 80/20 Concentration (${DATA.pareto_label})`;
  if(!items.length){$("paretoChart").innerHTML='<div class="empty">No usage resources found.</div>';$("paretoBadge").textContent="n/a";return;}
  const tot=items.reduce((a,x)=>a+Math.max(0,x.cost),0)||1;
  let cum=0,hits=0;
  const pcts=items.map(it=>{cum+=Math.max(0,it.cost);const p=cum/tot*100;if(hits===0&&p>=80)hits=items.indexOf(it)+1;return p;});
  $("paretoBadge").textContent=`Top ${hits||items.length} = ≥80%`;
  const W=560,H=220,pl=44,pr=42,pt=16,pb=46,pw=W-pl-pr,ph=H-pt-pb,mx=Math.max(...items.map(x=>x.cost),1),bw=pw/items.length;
  let svg=`<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Pareto concentration curve">`;
  const y80=pt+ph*0.2;
  svg+=`<line x1="${pl}" y1="${y80}" x2="${W-pr}" y2="${y80}" stroke="var(--amb)" stroke-dasharray="4,3"/><text x="${W-pr+4}" y="${y80+4}" fill="var(--amb)" font-size="10" class="num">80%</text>`;
  items.forEach((it,i)=>{
    const bh=(Math.max(0,it.cost)/mx)*ph,x=pl+i*bw+4;
    svg+=`<rect x="${x.toFixed(1)}" y="${(pt+ph-bh).toFixed(1)}" width="${Math.max(6,bw-8).toFixed(1)}" height="${bh.toFixed(1)}" fill="var(--cyan)" fill-opacity="0.72"/><text x="${(x+(bw-8)/2).toFixed(1)}" y="${H-14}" text-anchor="end" transform="rotate(-22 ${(x+(bw-8)/2).toFixed(1)} ${H-14})" fill="var(--mut)" font-size="9">${esc(it.id.slice(-14))}</text>`;
  });
  const linePts=pcts.map((p,i)=>`${(pl+i*bw+bw/2).toFixed(1)},${(pt+ph-(p/100)*ph).toFixed(1)}`).join(" ");
  svg+=`<polyline fill="none" stroke="var(--em)" stroke-width="1.8" points="${linePts}"/>`;
  pcts.forEach((p,i)=>{svg+=`<rect x="${(pl+i*bw+bw/2-3).toFixed(1)}" y="${(pt+ph-(p/100)*ph-3).toFixed(1)}" width="6" height="6" fill="var(--em)"/>`;});
  $("paretoChart").innerHTML=svg+"</svg>";
}

function renderDriversTables(){
  const ud=DATA.usage_drivers;
  $("driversTable").innerHTML=ud.length?`<table><thead><tr><th>Provider</th><th>Service</th><th class="r">Qty</th><th class="r">Unit Price</th><th class="r">Cost</th></tr></thead><tbody>${ud.map(u=>`<tr><td>${esc(u.provider)}</td><td>${esc(u.service)}</td><td class="r num">${u.qty.toLocaleString()} ${esc(u.unit)}</td><td class="r num">${fmt$(u.unit_price)}</td><td class="r num">${fmt$(u.cost)}</td></tr>`).join("")}</tbody></table>`:'<div class="empty">No ConsumedQuantity data in export.</div>';
  const pt=DATA.tags.per_tag;
  $("tagMatrix").innerHTML=pt.length?`<table><thead><tr><th>Tag Key</th><th class="r">Row %</th><th class="r">Spend %</th><th class="r">Untagged</th></tr></thead><tbody>${pt.map(t=>`<tr><td class="mono">${esc(t.tag)}</td><td class="r num">${t.row_pct}%</td><td class="r num ${t.spend_pct>=80?"pos":t.spend_pct>=50?"warn":"neg"}">${t.spend_pct}%</td><td class="r num">${fmt$(t.untagged_usd)}</td></tr>`).join("")}</tbody></table>`:'<div class="empty">No required tags configured.</div>';
}

function renderScatter(anoms){
  const W=680,H=200,pl=56,pr=20,pt=16,pb=28,pw=W-pl-pr,ph=H-pt-pb;
  if(!anoms.length){$("scatterChart").innerHTML='<div class="empty">No anomalies in selection.</div>';return;}
  const mxS=Math.max(...anoms.map(a=>a.score),10),mxD=Math.max(...anoms.map(a=>a.delta_usd),100);
  const xAt=s=>pl+(s/mxS)*pw,yAt=d=>pt+ph-(d/mxD)*ph;
  let svg=`<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Anomaly score vs dollar impact">`;
  for(let g=0;g<=3;g++){const gv=mxD*g/3,y=yAt(gv);svg+=`<line x1="${pl}" y1="${y}" x2="${W-pr}" y2="${y}" stroke="var(--bdr-sub)"/><text x="${pl-6}" y="${y+4}" text-anchor="end" fill="var(--mut)" font-size="10" class="num">${fmt$(gv)}</text>`;}
  svg+=`<text x="${W/2}" y="${H-6}" text-anchor="middle" fill="var(--mut)" font-size="10">Anomaly score (MAD / Z-score)</text>`;
  anoms.forEach((a,i)=>{
    const k=a.date+"|"+Object.values(a.dimensions).join("|")+"|"+a.rule;
    const col=drvColor[a.driver]||"var(--slate)";
    svg+=`<circle class="sdot" data-k="${esc(k)}" data-i="${i}" cx="${xAt(a.score).toFixed(1)}" cy="${yAt(a.delta_usd).toFixed(1)}" r="7" fill="${col}" fill-opacity="0.88" stroke="var(--surf)" stroke-width="1.2" style="cursor:pointer"/>`;
  });
  $("scatterChart").innerHTML=svg+"</svg>";
  $("scatterChart").querySelectorAll(".sdot").forEach(el=>{
    const a=anoms[+el.dataset.i];
    el.onclick=()=>{st.openKey=el.dataset.k;renderAnomTable(anoms);};
    el.onmousemove=ev=>showTip(ev,`<strong>${esc(a.dimensions.ServiceName||"")}</strong> (${esc(a.severity)})<br>Score: <span class="num">${a.score.toFixed(2)}</span> | Delta: <span class="num">+${fmt$(a.delta_usd)}</span><br>Driver: <span class="mono">${esc(a.driver)}</span>`);
    el.onmouseleave=hideTip;
  });
}

function renderAnomTable(anoms){
  $("sevFilter").innerHTML=["CRITICAL","HIGH","MEDIUM","LOW"].map(s=>`<span class="chip ${s==="CRITICAL"?"crit":s==="HIGH"?"high":s==="MEDIUM"?"med":"low"}${st.sev===s?" active":""}" data-s="${s}">${s}</span>`).join("");
  $("sevFilter").querySelectorAll("[data-s]").forEach(el=>el.onclick=()=>{st.sev=st.sev===el.dataset.s?"":el.dataset.s;render();});
  if(!anoms.length){$("anomTable").innerHTML='<div class="empty">No anomalies match current filters.</div>';return;}
  const sorted=anoms.slice().sort((a,b)=>{
    const dir=st.sortDir;
    if(st.sortCol==="sev")return ((sevRank[a.severity]||0)-(sevRank[b.severity]||0))*dir;
    if(st.sortCol==="delta")return (a.delta_usd-b.delta_usd)*dir;
    if(st.sortCol==="score")return (a.score-b.score)*dir;
    return a.date.localeCompare(b.date)*dir;
  });
  let html=`<table><thead><tr><th class="sort" data-sc="sev">Severity</th><th class="sort" data-sc="date">Date</th><th>Entity</th><th class="exec-hide">Rule</th><th>Driver</th><th class="r">Actual</th><th class="r">Baseline</th><th class="r sort" data-sc="delta">Delta</th><th class="r sort exec-hide" data-sc="score">Score</th></tr></thead><tbody>`;
  sorted.forEach(a=>{
    const k=a.date+"|"+Object.values(a.dimensions).join("|")+"|"+a.rule;
    const entity=Object.values(a.dimensions).filter(Boolean).join(" / ");
    const cls=a.severity==="CRITICAL"?"crit":a.severity==="HIGH"?"high":a.severity==="MEDIUM"?"med":"low";
    html+=`<tr class="click" data-k="${esc(k)}" tabindex="0"><td><span class="chip ${cls}">${esc(a.severity)}</span></td><td class="num">${esc(a.date)}</td><td>${esc(entity)}</td><td class="mono exec-hide">${esc(a.rule)}</td><td class="mono">${esc(a.driver)}</td><td class="r num">${fmt$(a.actual_cost)}</td><td class="r num">${fmt$(a.expected_baseline)}</td><td class="r num neg">+${fmt$(a.delta_usd)}${a.pct_change!=null?" ("+fmtPct(a.pct_change)+")":""}</td><td class="r num exec-hide">${a.score.toFixed(2)}</td></tr>`;
    if(st.openKey===k){
      const top=(a.top_resource_ids||[]).map(r=>`${esc(r.resource_id)}: ${fmt$(r.cost)}`).join(", ")||"n/a";
      const snip=cliSnippet(a);
      html+=`<tr><td colspan="9" class="drawer"><div><strong>Baseline:</strong> ${esc(a.baseline_type)} (n=${a.baseline_samples}) &nbsp; <span class="exec-hide"><strong>Top resources:</strong> <span class="mono">${top}</span></span></div><div class="exec-hide" style="margin-top:8px"><div class="card-hdr"><strong>Investigation CLI / SQL</strong><button type="button" class="cp-snip" data-txt="${esc(snip)}">Copy snippet</button></div><pre>${esc(snip)}</pre></div></td></tr>`;
    }
  });
  $("anomTable").innerHTML=html+"</tbody></table>";
  $("anomTable").querySelectorAll("[data-sc]").forEach(th=>th.onclick=()=>{if(st.sortCol===th.dataset.sc)st.sortDir*=-1;else{st.sortCol=th.dataset.sc;st.sortDir=-1;}renderAnomTable(anoms);});
  $("anomTable").querySelectorAll("tr.click").forEach(tr=>{
    const toggle=()=>{st.openKey=st.openKey===tr.dataset.k?null:tr.dataset.k;renderAnomTable(anoms);};
    tr.onclick=toggle;tr.onkeydown=e=>{if(e.key==="Enter"||e.key===" "){e.preventDefault();toggle();}};
  });
  $("anomTable").querySelectorAll(".cp-snip").forEach(b=>b.onclick=e=>{e.stopPropagation();navigator.clipboard&&navigator.clipboard.writeText(b.dataset.txt);b.textContent="Copied";});
}

function renderHygiene(){
  const hy=DATA.hygiene;
  $("schemaAudit").innerHTML=`<div class="kpi-sub"><span>Required columns: <strong class="num">${hy.required_present}/${hy.required_total}</strong></span><span>Recommended: <strong class="num">${hy.recommended_present}/${hy.recommended_total}</strong></span></div><div class="chips" style="margin-top:8px">${hy.missing_required.map(c=>`<span class="chip crit">Missing req: ${esc(c)}</span>`).join("")}${hy.missing_recommended.map(c=>`<span class="chip high">Missing rec: ${esc(c)}</span>`).join("")}${!hy.missing_required.length&&!hy.missing_recommended.length?'<span class="chip ok">All 19 FOCUS columns present</span>':""}</div>`;
  $("catRecon").innerHTML=`<table><thead><tr><th>Category</th><th class="r">Rows</th><th class="r">Billed</th><th class="r">Effective</th></tr></thead><tbody>${DATA.categories.map(c=>`<tr><td>${esc(c.cat)}</td><td class="r num">${c.rows.toLocaleString()}</td><td class="r num">${fmt$(c.billed)}</td><td class="r num">${fmt$(c.effective)}</td></tr>`).join("")}</tbody></table>`;
  $("dqCounters").innerHTML=`<table><tbody><tr><td>Invalid cost rows</td><td class="r num ${hy.invalid_cost_rows?"neg":"pos"}">${hy.invalid_cost_rows.toLocaleString()}</td></tr><tr><td>Missing RegionId rows</td><td class="r num">${hy.missing_region_rows.toLocaleString()}</td></tr><tr><td>Missing ResourceId rows</td><td class="r num">${hy.missing_resource_rows.toLocaleString()}</td></tr><tr><td>Credit rows</td><td class="r num">${hy.credit_rows.toLocaleString()}</td></tr><tr><td>Tax rows</td><td class="r num">${hy.tax_rows.toLocaleString()}</td></tr><tr><td>Currencies</td><td class="r mono">${esc(DATA.currencies.join(", "))}</td></tr></tbody></table>`;
  const up=DATA.tags.untagged_by_provider;
  $("untaggedProv").innerHTML=up.length?`<table><thead><tr><th>Provider</th><th class="r">Untagged Spend</th></tr></thead><tbody>${up.map(u=>`<tr><td>${esc(u.provider)}</td><td class="r num">${fmt$(u.usd)}</td></tr>`).join("")}</tbody></table>`:'<div class="empty">All spend is tagged.</div>';
}

// Offline client-side CSV parser for dropzone
function parseCSVLine(line){
  const out=[];let cur="",q=false;
  for(let i=0;i<line.length;i++){const ch=line[i];if(q){if(ch==='"'&&line[i+1]==='"'){cur+='"';i++;}else if(ch==='"')q=false;else cur+=ch;}else{if(ch==='"')q=true;else if(ch===","){out.push(cur);cur="";}else cur+=ch;}}
  out.push(cur);return out;
}
function loadLocalCSV(text,name){
  const lines=text.replace(/^\uFEFF/,"").split(/\r?\n/).filter(l=>l.trim());
  if(lines.length<2)return;
  const hdr=parseCSVLine(lines[0]).map(h=>h.trim());
  const idx=k=>hdr.indexOf(k);
  const iD=idx("ChargePeriodStart"),iP=idx("ProviderName"),iS=idx("ServiceName"),iC=idx("ChargeCategory"),iE=idx("EffectiveCost"),iB=idx("BilledCost");
  const dSet=new Set(),pSet=new Set(),sSet=new Set(),cubeMap=new Map(),catMap=new Map();
  let tB=0,tE=0,inv=0,rows=0;
  for(let i=1;i<lines.length;i++){
    const c=parseCSVLine(lines[i]);rows++;
    const d=(c[iD]||"").slice(0,10),p=(c[iP]||"Unknown").trim(),s=(c[iS]||"Unknown").trim(),cat=(c[iC]||"Unknown").trim();
    const b=parseFloat(c[iB]),e=parseFloat(c[iE]);
    if(!isFinite(b)||!isFinite(e))inv++;
    const bv=isFinite(b)?b:0,ev=isFinite(e)?e:0;tB+=bv;tE+=ev;
    if(d)dSet.add(d);pSet.add(p);sSet.add(s);
    const ck=`${d}|${p}|${s}|${cat==="Usage"?1:0}`;cubeMap.set(ck,(cubeMap.get(ck)||0)+ev);
    const cm=catMap.get(cat)||[0,0,0];cm[0]++;cm[1]+=bv;cm[2]+=ev;catMap.set(cat,cm);
  }
  const dates=[...dSet].sort(),provs=[...pSet].sort(),svcs=[...sSet].sort();
  const di=new Map(dates.map((x,i)=>[x,i])),pi=new Map(provs.map((x,i)=>[x,i])),si=new Map(svcs.map((x,i)=>[x,i]));
  DATA=Object.assign({},DATA,{
    source:name,row_count:rows,dates,providers:provs,services:svcs,total_billed:tB,total_effective:tE,
    cube:[...cubeMap.entries()].map(([k,v])=>{const [d,p,s,u]=k.split("|");return [di.get(d),pi.get(p),si.get(s),+u,+v.toFixed(2)];}),
    categories:[...catMap.entries()].map(([cat,v])=>({cat,rows:v[0],billed:+v[1].toFixed(2),effective:+v[2].toFixed(2)})),
    hygiene:Object.assign({},DATA.hygiene,{invalid_cost_rows:inv})
  });
  st.prov="";st.svc="";st.range=0;render();
}

// Controls wiring
$("rangeSeg").querySelectorAll("button").forEach(b=>b.onclick=()=>{st.range=+b.dataset.r;$("rangeSeg").querySelectorAll("button").forEach(x=>x.classList.toggle("active",x===b));render();});
$("catSeg").querySelectorAll("button").forEach(b=>b.onclick=()=>{st.cat=b.dataset.c;$("catSeg").querySelectorAll("button").forEach(x=>x.classList.toggle("active",x===b));render();});
$("trendMode").querySelectorAll("button").forEach(b=>b.onclick=()=>{st.trend=b.dataset.m;$("trendMode").querySelectorAll("button").forEach(x=>x.classList.toggle("active",x===b));render();});
$("donutMode").querySelectorAll("button").forEach(b=>b.onclick=()=>{st.donut=b.dataset.m;$("donutMode").querySelectorAll("button").forEach(x=>x.classList.toggle("active",x===b));render();});
$("svcSel").onchange=e=>{st.svc=e.target.value;render();};
$("anomSearch").oninput=e=>{st.search=e.target.value;renderAnomTable(filteredAnoms());};
$("scatterLegend").querySelectorAll("[data-drv]").forEach(el=>el.onclick=()=>{st.drv=st.drv===el.dataset.drv?"":el.dataset.drv;render();});
$("resetBtn").onclick=()=>{st.range=0;st.prov="";st.svc="";st.cat="usage";st.sev="";st.drv="";st.search="";$("anomSearch").value="";$("rangeSeg").querySelectorAll("button").forEach(x=>x.classList.toggle("active",x.dataset.r==="0"));$("catSeg").querySelectorAll("button").forEach(x=>x.classList.toggle("active",x.dataset.c==="usage"));render();};
$("simBudget").oninput=e=>{st.budget=+e.target.value;render();};
$("simDisc").oninput=e=>{st.disc=+e.target.value;render();};

// Exports
$("dlCsvBtn").onclick=()=>{
  const lines=[["Date","Provider","Service","Category","Amount"].join(",")];
  filteredRows().forEach(([di,pi,si,u,v])=>lines.push([DATA.dates[di],safeCell(DATA.providers[pi]),safeCell(DATA.services[si]),u?"Usage":"Non-Usage",v].map(x=>`"${String(x).replace(/"/g,'""')}"`).join(",")));
  const blob=new Blob([lines.join("\n")],{type:"text/csv;charset=utf-8"});
  const url=URL.createObjectURL(blob),a=document.createElement("a");a.href=url;a.download="focus-lint-export.csv";a.click();URL.revokeObjectURL(url);
};
$("cpMdBtn").onclick=()=>{
  const md=`# FinOps Brief (${DATA.source})\n- Rows: ${DATA.row_count.toLocaleString()}\n- Effective Spend: ${fmt$(DATA.total_effective)}\n- Billed Spend: ${fmt$(DATA.total_billed)}\n- Anomalies: ${DATA.anomalies.length} (suppressed: ${DATA.suppressed_count})\n- Tag Coverage: ${DATA.tags.spend_pct}%\n- Hygiene Score: ${DATA.hygiene.score}/100\n`;
  navigator.clipboard&&navigator.clipboard.writeText(md);$("cpMdBtn").textContent="Copied";setTimeout(()=>$("cpMdBtn").textContent="Copy Brief",1200);
};
$("cpJsonBtn").onclick=()=>{
  navigator.clipboard&&navigator.clipboard.writeText(JSON.stringify(DATA.anomalies,null,2));$("cpJsonBtn").textContent="Copied";setTimeout(()=>$("cpJsonBtn").textContent="Copy JSON",1200);
};

// Dropzone
const dz=$("dropzone");
dz.ondragover=e=>{e.preventDefault();dz.classList.add("over");};
dz.ondragleave=()=>dz.classList.remove("over");
dz.ondrop=e=>{e.preventDefault();dz.classList.remove("over");const f=e.dataTransfer.files[0];if(f){const r=new FileReader();r.onload=()=>loadLocalCSV(String(r.result),f.name);r.readAsText(f);}};
$("csvInput").onchange=e=>{const f=e.target.files[0];if(f){const r=new FileReader();r.onload=()=>loadLocalCSV(String(r.result),f.name);r.readAsText(f);}};

// Keyboard shortcuts
document.addEventListener("keydown",e=>{
  if(e.key==="/"&&document.activeElement.tagName!=="INPUT"){e.preventDefault();switchTab("anomalies");$("anomSearch").focus();}
  if(e.key==="Escape"){st.openKey=null;hideTip();renderAnomTable(filteredAnoms());}
});

initTheme();render();
})();
</script>
</body>
</html>
"""


def build_dashboard_html(
    input_path: str | Path,
    metric: str = "EffectiveCost",
    policy_path: str | Path | None = None,
    budget_usd: float | None = None,
    required_tags: tuple[str, ...] = ("env", "team"),
) -> str:
    """Build an air-gapped HTML FinOps Command Center in exactly 2 streaming passes."""
    from focus_lint import __version__

    src = Path(input_path)
    # Pass 1: single-pass compact summary (O(1) memory)
    summary = _single_pass_summary(
        src,
        metric=metric,
        required_tags=required_tags,
        budget_usd=budget_usd,
    )
    # Pass 2: anomaly detection engine
    anom_report = detect_anomalies(
        src,
        metric=metric,
        policy_path=policy_path,
    )
    summary["version"] = __version__
    summary["suppressed_count"] = anom_report.suppressed_count
    summary["anomalies"] = [a.to_dict() for a in anom_report.anomalies]

    return _HTML_TEMPLATE.replace("__CSP__", CSP_CONTENT).replace("__DATA__", _safe_json(summary))


def write_dashboard(
    input_path: str | Path,
    output_path: str | Path = "focus-dashboard.html",
    metric: str = "EffectiveCost",
    policy_path: str | Path | None = None,
    budget_usd: float | None = None,
    required_tags: tuple[str, ...] = ("env", "team"),
) -> Path:
    """Write the generated air-gapped HTML dashboard to disk."""
    html = build_dashboard_html(
        input_path=input_path,
        metric=metric,
        policy_path=policy_path,
        budget_usd=budget_usd,
        required_tags=required_tags,
    )
    dst = Path(output_path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(html, encoding="utf-8")
    return dst
