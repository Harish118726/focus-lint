"""Streaming raw cloud billing export -> FinOps FOCUS v1.0 CSV normalizer."""

from __future__ import annotations

import csv
import json
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from focus_lint.governance import parse_tags_dict
from focus_lint.validator import _parse_decimal, _parse_iso, sanitize_cell

FOCUS_COLUMNS = (
    "BillingAccountId",
    "BillingCurrency",
    "BillingPeriodStart",
    "BillingPeriodEnd",
    "ChargePeriodStart",
    "ChargePeriodEnd",
    "ChargeCategory",
    "BilledCost",
    "EffectiveCost",
    "ProviderName",
    "ServiceName",
    "ServiceCategory",
    "SubAccountId",
    "RegionId",
    "ResourceId",
    "PricingCategory",
    "ConsumedQuantity",
    "ConsumedUnit",
    "Tags",
)

SUPPORTED_PROVIDERS = ("auto", "gcp", "aws", "azure")

_PROVIDER_SIGNATURES: dict[str, set[str]] = {
    "gcp": {
        "billing_account_id",
        "service.description",
        "usage_start_time",
        "usage_end_time",
        "project.id",
    },
    "aws": {
        "bill/payeraccountid",
        "lineitem/usageaccountid",
        "lineitem/usagestartdate",
        "lineitem/productcode",
        "lineitem/unblendedcost",
    },
    "azure": {
        "billingaccountid",
        "subscriptionid",
        "consumedservice",
        "costinbillingcurrency",
        "billingperiodstartdate",
    },
}


def detect_provider(headers: list[str]) -> str:
    """Detect cloud billing provider ('gcp', 'aws', or 'azure') from CSV header names."""
    normalized = {h.strip().lower() for h in headers if h and h.strip()}
    if not normalized:
        raise ValueError("CSV header row is empty.")

    scores: dict[str, int] = {}
    for provider, signature in _PROVIDER_SIGNATURES.items():
        scores[provider] = len(normalized & signature)

    best_provider, best_score = max(scores.items(), key=lambda item: item[1])
    if best_score < 2:
        raise ValueError(
            "Unable to auto-detect provider from CSV headers. "
            "Pass --provider gcp, aws, or azure explicitly."
        )
    return best_provider


def _pick(row_l: dict[str, str], *candidates_lower: str) -> str:
    """Fetch first non-empty value from a pre-lowercased row dict."""
    for cand in candidates_lower:
        val = row_l.get(cand)
        if val is not None and val != "":
            s = val.strip()
            if s:
                return s
    return ""


def _build_lower_map(row: dict[str, str]) -> dict[str, str]:
    """Lowercase and strip CSV keys once per row (fast path for large exports)."""
    return {k.strip().lower(): v for k, v in row.items() if k is not None and v is not None}


def _build_col_index(headers: list[str]) -> dict[str, int]:
    """Map lowercased trimmed header name -> column index for zero-dict fast path."""
    return {h.strip().lower(): idx for idx, h in enumerate(headers) if h is not None}


def _pick_idx(cells: list[str], col_idx: dict[str, int], *candidates_lower: str) -> str:
    n = len(cells)
    for cand in candidates_lower:
        i = col_idx.get(cand)
        if i is not None and i < n:
            val = cells[i]
            if val:
                s = val.strip()
                if s:
                    return s
    return ""


def _resolve_idx(col_idx: dict[str, int], *candidates_lower: str) -> tuple[int, ...]:
    """Precompute matching column indices once per file instead of per row."""
    return tuple(col_idx[c] for c in candidates_lower if c in col_idx)


def _first_val(cells: list[str], indices: tuple[int, ...]) -> str:
    n = len(cells)
    for i in indices:
        if i < n:
            v = cells[i]
            if v:
                s = v.strip()
                if s:
                    return s
    return ""


def _normalize_timestamp(raw: str, cache: dict[str, str] | None = None) -> str:
    text = raw.strip()
    if not text:
        return ""
    if cache is not None:
        hit = cache.get(text)
        if hit is not None:
            return hit
    result = text
    parsed = _parse_iso(text)
    if parsed is not None:
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        result = parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    else:
        for fmt in ("%m/%d/%Y", "%Y/%m/%d", "%Y-%m-%d"):
            try:
                dt = datetime.strptime(text[:10], fmt).replace(tzinfo=timezone.utc)
                result = dt.strftime("%Y-%m-%dT%H:%M:%SZ")
                break
            except ValueError:
                continue
    if cache is not None and len(cache) < 4096:
        cache[text] = result
    return result


def _normalize_currency(raw: str) -> str:
    cleaned = raw.strip().upper()
    return cleaned or "USD"


def _normalize_category(raw: str, billed: Decimal | None) -> str:
    low = raw.strip().lower()
    if low == "usage" or low == "regular":
        return "Usage"
    if any(tok in low for tok in ("credit", "refund", "discount")):
        return "Credit"
    if "tax" in low or "vat" in low or "gst" in low:
        return "Tax"
    if any(tok in low for tok in ("purchase", "fee", "rifee", "savingsplan", "reservation")):
        return "Purchase"
    if any(tok in low for tok in ("adjust", "round")):
        return "Adjustment"
    if billed is not None and billed < 0 and not low:
        return "Credit"
    return "Usage"


def _normalize_decimal_str(raw: str, fallback: str = "") -> str:
    dec = _parse_decimal(raw)
    if dec is None:
        dec = _parse_decimal(fallback)
    if dec is None:
        return raw.strip() or "0"
    return f"{dec:.6f}".rstrip("0").rstrip(".") or "0"


def _normalize_tags(raw: str, cache: dict[str, str] | None = None) -> str:
    if not raw:
        return ""
    if cache is not None:
        hit = cache.get(raw)
        if hit is not None:
            return hit
    tags = parse_tags_dict(raw)
    if not tags:
        out = ""
    else:
        safe_tags = {sanitize_cell(k): sanitize_cell(v) for k, v in tags.items()}
        out = json.dumps(safe_tags, ensure_ascii=False, separators=(",", ":"))
    if cache is not None and len(cache) < 4096:
        cache[raw] = out
    return out


def _make_gcp_mapper(headers: list[str]) -> Any:
    ci = _build_col_index(headers)
    idx_acct = _resolve_idx(ci, "billing_account_id", "billingaccountid")
    idx_curr = _resolve_idx(ci, "currency", "billingcurrency")
    idx_billed = _resolve_idx(ci, "cost", "billed_cost", "billedcost")
    idx_eff = _resolve_idx(ci, "effective_cost", "net_cost", "effectivecost")
    idx_cred = _resolve_idx(ci, "credits.amount", "credit_amount")
    idx_cps = _resolve_idx(ci, "usage_start_time", "chargeperiodstart")
    idx_cpe = _resolve_idx(ci, "usage_end_time", "chargeperiodend")
    idx_inv = _resolve_idx(ci, "invoice.month", "billing_period_start")
    idx_bpe = _resolve_idx(ci, "billing_period_end")
    idx_cat = _resolve_idx(ci, "cost_type", "charge_category", "chargecategory")
    idx_svc = _resolve_idx(ci, "service.description", "service", "servicename")
    idx_scat = _resolve_idx(ci, "service.category", "sku.category")
    idx_sub = _resolve_idx(ci, "project.id", "project_id", "subaccountid")
    idx_reg = _resolve_idx(ci, "location.region", "location.location", "regionid")
    idx_res = _resolve_idx(ci, "resource.name", "sku.id", "resourceid")
    idx_pcat = _resolve_idx(ci, "pricing_category", "price.effective_tier")
    idx_qty = _resolve_idx(ci, "usage.amount", "consumedquantity")
    idx_unit = _resolve_idx(ci, "usage.unit", "consumedunit")
    idx_tags = _resolve_idx(ci, "labels", "tags")
    ts_cache: dict[str, str] = {}
    tag_cache: dict[str, str] = {}

    def _map(cells: list[str]) -> list[str]:
        billed_raw = _first_val(cells, idx_billed)
        effective_raw = _first_val(cells, idx_eff)
        billed_dec = _parse_decimal(billed_raw)
        if not effective_raw and billed_dec is not None:
            credits_raw = _first_val(cells, idx_cred)
            if credits_raw:
                cred_dec = _parse_decimal(credits_raw)
                if cred_dec is not None:
                    effective_raw = str(billed_dec + cred_dec)

        cp_start = _normalize_timestamp(_first_val(cells, idx_cps), ts_cache)
        cp_end = _normalize_timestamp(_first_val(cells, idx_cpe), ts_cache) or cp_start
        inv_raw = _first_val(cells, idx_inv)
        if len(inv_raw) == 6 and inv_raw.isdigit():
            bp_start = f"{inv_raw[:4]}-{inv_raw[4:6]}-01T00:00:00Z"
        else:
            bp_start = _normalize_timestamp(inv_raw, ts_cache) or cp_start
        bp_end = _normalize_timestamp(_first_val(cells, idx_bpe), ts_cache) or cp_end
        if bp_end < bp_start:
            bp_end = cp_end or bp_start

        return [
            sanitize_cell(_first_val(cells, idx_acct)),
            _normalize_currency(_first_val(cells, idx_curr)),
            bp_start,
            bp_end,
            cp_start,
            cp_end,
            _normalize_category(_first_val(cells, idx_cat), billed_dec),
            _normalize_decimal_str(billed_raw),
            _normalize_decimal_str(effective_raw, fallback=billed_raw),
            "Google Cloud",
            sanitize_cell(_first_val(cells, idx_svc)),
            sanitize_cell(_first_val(cells, idx_scat)),
            sanitize_cell(_first_val(cells, idx_sub)),
            sanitize_cell(_first_val(cells, idx_reg)),
            sanitize_cell(_first_val(cells, idx_res)),
            sanitize_cell(_first_val(cells, idx_pcat)),
            _normalize_decimal_str(_first_val(cells, idx_qty)),
            sanitize_cell(_first_val(cells, idx_unit)),
            _normalize_tags(_first_val(cells, idx_tags), tag_cache),
        ]

    return _map


def _make_aws_mapper(headers: list[str]) -> Any:
    ci = _build_col_index(headers)
    idx_acct = _resolve_idx(ci, "bill/payeraccountid", "billingaccountid")
    idx_curr = _resolve_idx(ci, "lineitem/currencycode", "bill/billingcurrency", "billingcurrency")
    idx_billed = _resolve_idx(ci, "lineitem/unblendedcost", "bill/unblendedcost", "billedcost")
    idx_eff = _resolve_idx(
        ci,
        "lineitem/netunblendedcost",
        "savingsplan/savingsplaneffectivecost",
        "reservation/effectivecost",
        "effectivecost",
    )
    idx_cps = _resolve_idx(ci, "lineitem/usagestartdate", "chargeperiodstart")
    idx_cpe = _resolve_idx(ci, "lineitem/usageenddate", "chargeperiodend")
    idx_bps = _resolve_idx(ci, "bill/billingperiodstartdate", "billingperiodstart")
    idx_bpe = _resolve_idx(ci, "bill/billingperiodenddate", "billingperiodend")
    idx_cat = _resolve_idx(ci, "lineitem/lineitemtype", "chargecategory")
    idx_svc = _resolve_idx(ci, "product/productname", "lineitem/productcode", "servicename")
    idx_scat = _resolve_idx(ci, "product/productfamily", "servicecategory")
    idx_sub = _resolve_idx(ci, "lineitem/usageaccountid", "subaccountid")
    idx_reg = _resolve_idx(ci, "product/region", "product/regioncode", "regionid")
    idx_res = _resolve_idx(ci, "lineitem/resourceid", "resourceid")
    idx_pcat = _resolve_idx(ci, "pricing/term", "pricingcategory")
    idx_qty = _resolve_idx(ci, "lineitem/usageamount", "consumedquantity")
    idx_unit = _resolve_idx(ci, "pricing/unit", "consumedunit")
    idx_tags = _resolve_idx(ci, "resourcetags/user:tags", "tags")
    ts_cache: dict[str, str] = {}
    tag_cache: dict[str, str] = {}

    def _map(cells: list[str]) -> list[str]:
        billed_raw = _first_val(cells, idx_billed)
        effective_raw = _first_val(cells, idx_eff)
        billed_dec = _parse_decimal(billed_raw)
        cp_start = _normalize_timestamp(_first_val(cells, idx_cps), ts_cache)
        cp_end = _normalize_timestamp(_first_val(cells, idx_cpe), ts_cache) or cp_start
        bp_start = _normalize_timestamp(_first_val(cells, idx_bps), ts_cache) or cp_start
        bp_end = _normalize_timestamp(_first_val(cells, idx_bpe), ts_cache) or cp_end or bp_start
        return [
            sanitize_cell(_first_val(cells, idx_acct)),
            _normalize_currency(_first_val(cells, idx_curr)),
            bp_start,
            bp_end,
            cp_start,
            cp_end,
            _normalize_category(_first_val(cells, idx_cat), billed_dec),
            _normalize_decimal_str(billed_raw),
            _normalize_decimal_str(effective_raw, fallback=billed_raw),
            "AWS",
            sanitize_cell(_first_val(cells, idx_svc)),
            sanitize_cell(_first_val(cells, idx_scat)),
            sanitize_cell(_first_val(cells, idx_sub)),
            sanitize_cell(_first_val(cells, idx_reg)),
            sanitize_cell(_first_val(cells, idx_res)),
            sanitize_cell(_first_val(cells, idx_pcat)),
            _normalize_decimal_str(_first_val(cells, idx_qty)),
            sanitize_cell(_first_val(cells, idx_unit)),
            _normalize_tags(_first_val(cells, idx_tags), tag_cache),
        ]

    return _map


def _make_azure_mapper(headers: list[str]) -> Any:
    ci = _build_col_index(headers)
    idx_acct = _resolve_idx(ci, "billingaccountid")
    idx_curr = _resolve_idx(ci, "billingcurrencycode", "currency", "billingcurrency")
    idx_billed = _resolve_idx(ci, "costinbillingcurrency", "cost", "billedcost")
    idx_eff = _resolve_idx(ci, "paygcostinbillingcurrency", "effectivecost")
    idx_cps = _resolve_idx(ci, "date", "usagedatetime", "chargeperiodstart")
    idx_cpe = _resolve_idx(ci, "usageenddate", "chargeperiodend")
    idx_bps = _resolve_idx(ci, "billingperiodstartdate", "billingperiodstart")
    idx_bpe = _resolve_idx(ci, "billingperiodenddate", "billingperiodend")
    idx_cat = _resolve_idx(ci, "chargetype", "chargecategory")
    idx_svc = _resolve_idx(ci, "consumedservice", "metercategory", "servicename")
    idx_scat = _resolve_idx(ci, "metercategory", "servicecategory")
    idx_sub = _resolve_idx(ci, "subscriptionid", "subaccountid")
    idx_reg = _resolve_idx(ci, "resourcelocation", "location", "regionid")
    idx_res = _resolve_idx(ci, "resourceid", "instancename", "resourceid")
    idx_pcat = _resolve_idx(ci, "pricingmodel", "pricingcategory")
    idx_qty = _resolve_idx(ci, "quantity", "consumedquantity")
    idx_unit = _resolve_idx(ci, "unitofmeasure", "consumedunit")
    idx_tags = _resolve_idx(ci, "tags")
    ts_cache: dict[str, str] = {}
    tag_cache: dict[str, str] = {}

    def _map(cells: list[str]) -> list[str]:
        billed_raw = _first_val(cells, idx_billed)
        effective_raw = _first_val(cells, idx_eff)
        if effective_raw and _parse_decimal(effective_raw) is not None and billed_raw:
            effective_raw = billed_raw
        billed_dec = _parse_decimal(billed_raw)
        cp_start = _normalize_timestamp(_first_val(cells, idx_cps), ts_cache)
        cp_end = _normalize_timestamp(_first_val(cells, idx_cpe), ts_cache) or cp_start
        bp_start = _normalize_timestamp(_first_val(cells, idx_bps), ts_cache) or cp_start
        bp_end = _normalize_timestamp(_first_val(cells, idx_bpe), ts_cache) or cp_end or bp_start
        return [
            sanitize_cell(_first_val(cells, idx_acct)),
            _normalize_currency(_first_val(cells, idx_curr)),
            bp_start,
            bp_end,
            cp_start,
            cp_end,
            _normalize_category(_first_val(cells, idx_cat), billed_dec),
            _normalize_decimal_str(billed_raw),
            _normalize_decimal_str(effective_raw, fallback=billed_raw),
            "Microsoft Azure",
            sanitize_cell(_first_val(cells, idx_svc)),
            sanitize_cell(_first_val(cells, idx_scat)),
            sanitize_cell(_first_val(cells, idx_sub)),
            sanitize_cell(_first_val(cells, idx_reg)),
            sanitize_cell(_first_val(cells, idx_res)),
            sanitize_cell(_first_val(cells, idx_pcat)),
            _normalize_decimal_str(_first_val(cells, idx_qty)),
            sanitize_cell(_first_val(cells, idx_unit)),
            _normalize_tags(_first_val(cells, idx_tags), tag_cache),
        ]

    return _map


_MAPPER_FACTORIES = {
    "gcp": _make_gcp_mapper,
    "aws": _make_aws_mapper,
    "azure": _make_azure_mapper,
}


def normalize_file(
    input_path: str | Path,
    output_path: str | Path,
    provider: str = "auto",
) -> dict[str, Any]:
    """Stream a raw GCP, AWS, or Azure billing CSV into a canonical FOCUS v1.0 CSV."""
    prov = provider.lower().strip()
    if prov not in SUPPORTED_PROVIDERS:
        raise ValueError(f"Unsupported provider '{provider}'. Use one of {SUPPORTED_PROVIDERS}.")

    src = Path(input_path)
    if not src.exists():
        raise FileNotFoundError(f"Input file not found: {src}")
    if not src.is_file():
        raise ValueError(f"Path is not a file: {src}")
    if src.suffix.lower() != ".csv":
        raise ValueError(f"normalize currently requires a .csv input file (got {src.suffix}).")

    dst = Path(output_path)
    rows_written = 0

    with src.open("r", encoding="utf-8-sig", newline="") as fin:
        reader = csv.reader(fin)
        try:
            headers = next(reader)
        except StopIteration:
            raise ValueError(f"Empty or malformed CSV header in {src}.") from None
        if not headers or not any(h.strip() for h in headers if h):
            raise ValueError(f"Empty or malformed CSV header in {src}.")

        resolved_provider = detect_provider(headers) if prov == "auto" else prov
        mapper = _MAPPER_FACTORIES[resolved_provider](headers)

        dst.parent.mkdir(parents=True, exist_ok=True)
        with dst.open("w", encoding="utf-8", newline="") as fout:
            writer = csv.writer(fout)
            writer.writerow(FOCUS_COLUMNS)
            for cells in reader:
                if not cells or not any(cells):
                    continue
                writer.writerow(mapper(cells))
                rows_written += 1

    return {
        "input_path": str(src),
        "output_path": str(dst),
        "provider": resolved_provider,
        "rows_written": rows_written,
        "columns": list(FOCUS_COLUMNS),
    }
