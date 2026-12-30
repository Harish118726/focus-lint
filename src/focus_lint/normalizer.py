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


def _get_ci(row: dict[str, str], *candidates: str) -> str:
    lower_map = {k.strip().lower(): v for k, v in row.items() if k is not None}
    for cand in candidates:
        val = lower_map.get(cand.lower())
        if val is not None and str(val).strip() != "":
            return str(val).strip()
    return ""


def _normalize_timestamp(raw: str) -> str:
    text = raw.strip()
    if not text:
        return ""
    parsed = _parse_iso(text)
    if parsed is not None:
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    # Support MM/DD/YYYY commonly seen in Azure exports
    for fmt in ("%m/%d/%Y", "%Y/%m/%d", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(text[:10], fmt).replace(tzinfo=timezone.utc)
            return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            continue
    return text


def _normalize_currency(raw: str) -> str:
    cleaned = raw.strip().upper()
    return cleaned or "USD"


def _normalize_category(raw: str, billed: Decimal | None) -> str:
    low = raw.strip().lower()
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


def _normalize_tags(raw: str) -> str:
    tags = parse_tags_dict(raw)
    if not tags:
        return ""
    safe_tags = {sanitize_cell(k): sanitize_cell(v) for k, v in tags.items()}
    return json.dumps(safe_tags, ensure_ascii=False, separators=(",", ":"))


def _map_gcp(row: dict[str, str]) -> dict[str, str]:
    billed_raw = _get_ci(row, "cost", "billed_cost", "BilledCost")
    effective_raw = _get_ci(row, "effective_cost", "net_cost", "EffectiveCost")
    billed_dec = _parse_decimal(billed_raw)
    credits_raw = _get_ci(row, "credits.amount", "credit_amount")
    if not effective_raw and billed_dec is not None and credits_raw:
        cred_dec = _parse_decimal(credits_raw)
        if cred_dec is not None:
            effective_raw = str(billed_dec + cred_dec)

    cp_start = _normalize_timestamp(_get_ci(row, "usage_start_time", "ChargePeriodStart"))
    cp_end = _normalize_timestamp(_get_ci(row, "usage_end_time", "ChargePeriodEnd")) or cp_start
    bp_start = _normalize_timestamp(_get_ci(row, "invoice.month", "billing_period_start"))
    if bp_start and len(_get_ci(row, "invoice.month")) == 6:
        ym = _get_ci(row, "invoice.month")
        bp_start = f"{ym[:4]}-{ym[4:6]}-01T00:00:00Z"
    if not bp_start:
        bp_start = cp_start
    bp_end = _normalize_timestamp(_get_ci(row, "billing_period_end")) or cp_end
    if bp_end < bp_start:
        bp_end = cp_end or bp_start

    raw_cat = _get_ci(row, "cost_type", "charge_category", "ChargeCategory")
    return {
        "BillingAccountId": sanitize_cell(_get_ci(row, "billing_account_id", "BillingAccountId")),
        "BillingCurrency": _normalize_currency(_get_ci(row, "currency", "BillingCurrency")),
        "BillingPeriodStart": bp_start,
        "BillingPeriodEnd": bp_end,
        "ChargePeriodStart": cp_start,
        "ChargePeriodEnd": cp_end,
        "ChargeCategory": _normalize_category(raw_cat, billed_dec),
        "BilledCost": _normalize_decimal_str(billed_raw),
        "EffectiveCost": _normalize_decimal_str(effective_raw, fallback=billed_raw),
        "ProviderName": "Google Cloud",
        "ServiceName": sanitize_cell(_get_ci(row, "service.description", "service", "ServiceName")),
        "ServiceCategory": sanitize_cell(_get_ci(row, "service.category", "sku.category")),
        "SubAccountId": sanitize_cell(_get_ci(row, "project.id", "project_id", "SubAccountId")),
        "RegionId": sanitize_cell(_get_ci(row, "location.region", "location.location", "RegionId")),
        "ResourceId": sanitize_cell(_get_ci(row, "resource.name", "sku.id", "ResourceId")),
        "PricingCategory": sanitize_cell(_get_ci(row, "pricing_category", "price.effective_tier")),
        "ConsumedQuantity": _normalize_decimal_str(
            _get_ci(row, "usage.amount", "ConsumedQuantity")
        ),
        "ConsumedUnit": sanitize_cell(_get_ci(row, "usage.unit", "ConsumedUnit")),
        "Tags": _normalize_tags(_get_ci(row, "labels", "tags", "Tags")),
    }


def _map_aws(row: dict[str, str]) -> dict[str, str]:
    billed_raw = _get_ci(row, "lineItem/UnblendedCost", "bill/UnblendedCost", "BilledCost")
    effective_raw = _get_ci(
        row,
        "lineItem/NetUnblendedCost",
        "savingsPlan/SavingsPlanEffectiveCost",
        "reservation/EffectiveCost",
        "EffectiveCost",
    )
    billed_dec = _parse_decimal(billed_raw)
    cp_start = _normalize_timestamp(_get_ci(row, "lineItem/UsageStartDate", "ChargePeriodStart"))
    cp_end = _normalize_timestamp(_get_ci(row, "lineItem/UsageEndDate", "ChargePeriodEnd"))
    bp_start = _normalize_timestamp(
        _get_ci(row, "bill/BillingPeriodStartDate", "BillingPeriodStart")
    )
    bp_end = _normalize_timestamp(_get_ci(row, "bill/BillingPeriodEndDate", "BillingPeriodEnd"))
    raw_cat = _get_ci(row, "lineItem/LineItemType", "ChargeCategory")

    return {
        "BillingAccountId": sanitize_cell(_get_ci(row, "bill/PayerAccountId", "BillingAccountId")),
        "BillingCurrency": _normalize_currency(
            _get_ci(row, "lineItem/CurrencyCode", "bill/BillingCurrency", "BillingCurrency")
        ),
        "BillingPeriodStart": bp_start or cp_start,
        "BillingPeriodEnd": bp_end or cp_end or bp_start,
        "ChargePeriodStart": cp_start,
        "ChargePeriodEnd": cp_end or cp_start,
        "ChargeCategory": _normalize_category(raw_cat, billed_dec),
        "BilledCost": _normalize_decimal_str(billed_raw),
        "EffectiveCost": _normalize_decimal_str(effective_raw, fallback=billed_raw),
        "ProviderName": "AWS",
        "ServiceName": sanitize_cell(
            _get_ci(row, "product/ProductName", "lineItem/ProductCode", "ServiceName")
        ),
        "ServiceCategory": sanitize_cell(_get_ci(row, "product/productFamily", "ServiceCategory")),
        "SubAccountId": sanitize_cell(_get_ci(row, "lineItem/UsageAccountId", "SubAccountId")),
        "RegionId": sanitize_cell(_get_ci(row, "product/region", "product/regionCode", "RegionId")),
        "ResourceId": sanitize_cell(_get_ci(row, "lineItem/ResourceId", "ResourceId")),
        "PricingCategory": sanitize_cell(_get_ci(row, "pricing/term", "PricingCategory")),
        "ConsumedQuantity": _normalize_decimal_str(
            _get_ci(row, "lineItem/UsageAmount", "ConsumedQuantity")
        ),
        "ConsumedUnit": sanitize_cell(_get_ci(row, "pricing/unit", "ConsumedUnit")),
        "Tags": _normalize_tags(_get_ci(row, "resourceTags/user:tags", "tags", "Tags")),
    }


def _map_azure(row: dict[str, str]) -> dict[str, str]:
    billed_raw = _get_ci(row, "costInBillingCurrency", "Cost", "BilledCost")
    effective_raw = _get_ci(row, "paygCostInBillingCurrency", "EffectiveCost")
    if effective_raw and _parse_decimal(effective_raw) is not None and billed_raw:
        # In Azure Cost Management, costInBillingCurrency is already the effective/billed cost;
        # keep billed as-is and fall back effective to billed when absent.
        effective_raw = billed_raw
    billed_dec = _parse_decimal(billed_raw)
    cp_start = _normalize_timestamp(_get_ci(row, "date", "usageDateTime", "ChargePeriodStart"))
    cp_end = _normalize_timestamp(_get_ci(row, "usageEndDate", "ChargePeriodEnd")) or cp_start
    bp_start = _normalize_timestamp(_get_ci(row, "billingPeriodStartDate", "BillingPeriodStart"))
    bp_end = _normalize_timestamp(_get_ci(row, "billingPeriodEndDate", "BillingPeriodEnd"))
    raw_cat = _get_ci(row, "chargeType", "ChargeCategory")

    return {
        "BillingAccountId": sanitize_cell(_get_ci(row, "billingAccountId", "BillingAccountId")),
        "BillingCurrency": _normalize_currency(
            _get_ci(row, "billingCurrencyCode", "currency", "BillingCurrency")
        ),
        "BillingPeriodStart": bp_start or cp_start,
        "BillingPeriodEnd": bp_end or cp_end or bp_start,
        "ChargePeriodStart": cp_start,
        "ChargePeriodEnd": cp_end,
        "ChargeCategory": _normalize_category(raw_cat, billed_dec),
        "BilledCost": _normalize_decimal_str(billed_raw),
        "EffectiveCost": _normalize_decimal_str(effective_raw, fallback=billed_raw),
        "ProviderName": "Microsoft Azure",
        "ServiceName": sanitize_cell(
            _get_ci(row, "consumedService", "meterCategory", "ServiceName")
        ),
        "ServiceCategory": sanitize_cell(_get_ci(row, "meterCategory", "ServiceCategory")),
        "SubAccountId": sanitize_cell(_get_ci(row, "subscriptionId", "SubAccountId")),
        "RegionId": sanitize_cell(_get_ci(row, "resourceLocation", "location", "RegionId")),
        "ResourceId": sanitize_cell(_get_ci(row, "resourceId", "instanceName", "ResourceId")),
        "PricingCategory": sanitize_cell(_get_ci(row, "pricingModel", "PricingCategory")),
        "ConsumedQuantity": _normalize_decimal_str(_get_ci(row, "quantity", "ConsumedQuantity")),
        "ConsumedUnit": sanitize_cell(_get_ci(row, "unitOfMeasure", "ConsumedUnit")),
        "Tags": _normalize_tags(_get_ci(row, "tags", "Tags")),
    }


_MAPPERS = {
    "gcp": _map_gcp,
    "aws": _map_aws,
    "azure": _map_azure,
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
        reader = csv.DictReader(fin)
        if not reader.fieldnames or not any(h.strip() for h in reader.fieldnames if h):
            raise ValueError(f"Empty or malformed CSV header in {src}.")
        headers = [h for h in reader.fieldnames if h is not None]
        resolved_provider = detect_provider(headers) if prov == "auto" else prov
        mapper = _MAPPERS[resolved_provider]

        dst.parent.mkdir(parents=True, exist_ok=True)
        with dst.open("w", encoding="utf-8", newline="") as fout:
            writer = csv.DictWriter(fout, fieldnames=FOCUS_COLUMNS)
            writer.writeheader()
            for row in reader:
                writer.writerow(mapper(row))
                rows_written += 1

    return {
        "input_path": str(src),
        "output_path": str(dst),
        "provider": resolved_provider,
        "rows_written": rows_written,
        "columns": list(FOCUS_COLUMNS),
    }
