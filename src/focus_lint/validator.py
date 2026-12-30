"""Core FOCUS v1.0 schema and data-quality validation rules."""

from __future__ import annotations

import csv
import json
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from focus_lint.fx import FxRates, convert_amount

DEFAULT_MAX_ISSUES = 500

REQUIRED_COLUMNS = (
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
)

NON_EMPTY_REQUIRED_COLUMNS = (
    "BillingAccountId",
    "ProviderName",
    "ServiceName",
)

RECOMMENDED_COLUMNS = (
    "ServiceCategory",
    "RegionId",
    "ResourceId",
    "SubAccountId",
    "PricingCategory",
    "ConsumedQuantity",
    "ConsumedUnit",
    "Tags",
)

VALID_CHARGE_CATEGORIES = frozenset({"Usage", "Purchase", "Tax", "Credit", "Adjustment"})
CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_TZ_OFFSET_RE = re.compile(r"([+-])(\d{2})(\d{2})$")
_FRAC_SECONDS_RE = re.compile(r"(\.\d+)")
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def sanitize_cell(value: Any) -> str:
    """Neutralize spreadsheet formula-injection prefixes in untrusted text cells."""
    text = "" if value is None else str(value)
    if text and text[0] in _FORMULA_PREFIXES:
        return "'" + text
    return text


@dataclass
class Issue:
    severity: str  # "ERROR" or "WARN"
    rule: str
    message: str
    row: int | None = None
    column: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "severity": self.severity,
            "rule": self.rule,
            "message": self.message,
            "row": self.row,
            "column": self.column,
        }


class _IssueCollector:
    """Bounded issue list keeping exact total error/warning counts in O(1) memory."""

    def __init__(self, max_issues: int | None = DEFAULT_MAX_ISSUES) -> None:
        self.max_issues = max_issues if (max_issues is not None and max_issues > 0) else None
        self.issues: list[Issue] = []
        self.total_errors = 0
        self.total_warnings = 0
        self.truncated = 0

    def append(self, issue: Issue) -> None:
        if issue.severity == "ERROR":
            self.total_errors += 1
        else:
            self.total_warnings += 1
        if self.max_issues is None or len(self.issues) < self.max_issues:
            self.issues.append(issue)
        else:
            self.truncated += 1


@dataclass
class ValidationReport:
    path: str
    row_count: int
    columns: list[str]
    issues: list[Issue] = field(default_factory=list)
    invalid_cost_rows: int = 0
    truncated_issues: int = 0
    max_issues: int | None = None
    _total_errors: int | None = None
    _total_warnings: int | None = None

    @property
    def error_count(self) -> int:
        if self._total_errors is not None:
            return self._total_errors
        return sum(1 for i in self.issues if i.severity == "ERROR")

    @property
    def warning_count(self) -> int:
        if self._total_warnings is not None:
            return self._total_warnings
        return sum(1 for i in self.issues if i.severity == "WARN")

    def passed(self, strict: bool = False) -> bool:
        if self.error_count > 0:
            return False
        return not (strict and self.warning_count > 0)

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "row_count": self.row_count,
            "invalid_cost_rows": self.invalid_cost_rows,
            "error_count": self.error_count,
            "warning_count": self.warning_count,
            "truncated_issues": self.truncated_issues,
            "issues": [i.to_dict() for i in self.issues],
        }


def _collect_columns(rows: list[dict[str, Any]]) -> list[str]:
    columns_seen: dict[str, None] = {}
    for row in rows:
        for key in row:
            columns_seen.setdefault(key, None)
    return list(columns_seen.keys())


def _validate_path(path: Path) -> str:
    if not path.exists():
        raise FileNotFoundError(f"File not found: {path}")
    if not path.is_file():
        raise ValueError(f"Path is not a file: {path}")
    suffix = path.suffix.lower()
    if suffix not in {".csv", ".json", ".ndjson", ".jsonl"}:
        raise ValueError(
            f"Unsupported file format: {suffix or '<none>'}. Use .csv, .json, or .ndjson."
        )
    return suffix


def iter_rows(path: str | Path) -> Iterator[dict[str, Any]]:
    """Yield billing rows one at a time (constant memory for CSV and NDJSON/JSONL)."""
    file_path = Path(path)
    suffix = _validate_path(file_path)

    if suffix == ".csv":
        with file_path.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            if not reader.fieldnames:
                return
            for row in reader:
                yield dict(row)
        return

    if suffix in {".ndjson", ".jsonl"}:
        with file_path.open("r", encoding="utf-8") as fh:
            for line_no, raw_line in enumerate(fh, start=1):
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise ValueError(
                        f"Invalid JSON on line {line_no} of {file_path}: {exc}"
                    ) from exc
                if not isinstance(obj, dict):
                    raise TypeError(f"Each NDJSON line must be a JSON object (line {line_no}).")
                yield obj
        return

    with file_path.open("r", encoding="utf-8") as fh:
        try:
            data = json.load(fh)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON in {file_path}: {exc}") from exc
    if not isinstance(data, list) or any(not isinstance(item, dict) for item in data):
        raise TypeError("JSON input must be an array of objects.")
    yield from data


def _read_csv_columns(file_path: Path) -> list[str]:
    with file_path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.reader(fh)
        try:
            header = next(reader)
        except StopIteration:
            return []
    return [c for c in header if c is not None]


def load_rows(path: Path) -> tuple[list[str], list[dict[str, Any]]]:
    """Load billing rows from a CSV, JSON, or NDJSON/JSONL file."""
    file_path = Path(path)
    suffix = _validate_path(file_path)

    if suffix == ".csv":
        columns = _read_csv_columns(file_path)
        if not columns:
            return [], []
        return columns, list(iter_rows(file_path))

    rows = list(iter_rows(file_path))
    return _collect_columns(rows), rows


def _parse_iso(value: str) -> datetime | None:
    """Parse an ISO-8601 timestamp string safely across Python 3.9+."""
    text = value.strip()
    if not text:
        return None
    if text[-1] in {"Z", "z"}:
        text = text[:-1] + "+00:00"
    else:
        tz_match = _TZ_OFFSET_RE.search(text)
        if tz_match and ":" not in text[tz_match.start() :]:
            text = (
                text[: tz_match.start()]
                + f"{tz_match.group(1)}{tz_match.group(2)}:{tz_match.group(3)}"
            )

    # Python 3.9/3.10 fromisoformat only accepts 3 or 6 fractional digits.
    frac_match = _FRAC_SECONDS_RE.search(text)
    if frac_match:
        digits = frac_match.group(1)[1:]
        normalized = "." + digits[:6].ljust(6, "0")
        text = text[: frac_match.start()] + normalized + text[frac_match.end() :]

    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _parse_decimal(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        num = Decimal(text)
    except InvalidOperation:
        return None
    if not num.is_finite():
        return None
    return num


def _compare_datetimes(start: datetime, end: datetime) -> bool | None:
    """Return True if start > end, False if start <= end, or None if tz-awareness differs."""
    if (start.tzinfo is None) != (end.tzinfo is None):
        return None
    return start > end


def _validate_row(
    idx: int,
    row: dict[str, Any],
    col_set: set[str],
    issues: Any,
    seen_currencies: set[str],
) -> bool:
    """Validate one row, append issues, and return True if cost fields are invalid."""
    row_has_invalid_cost = False

    # Required string fields must not be blank
    for col in NON_EMPTY_REQUIRED_COLUMNS:
        if col in col_set and not str(row.get(col) if row.get(col) is not None else "").strip():
            issues.append(
                Issue(
                    "ERROR",
                    "empty_required_value",
                    f"Required column '{col}' is empty.",
                    row=idx,
                    column=col,
                )
            )

    # ChargeCategory check
    cat = str(row.get("ChargeCategory") if row.get("ChargeCategory") is not None else "").strip()
    if "ChargeCategory" in col_set and cat not in VALID_CHARGE_CATEGORIES:
        issues.append(
            Issue(
                "ERROR",
                "invalid_charge_category",
                f"Invalid ChargeCategory '{cat}'. "
                f"Expected one of {sorted(VALID_CHARGE_CATEGORIES)}.",
                row=idx,
                column="ChargeCategory",
            )
        )

    # Currency check
    if "BillingCurrency" in col_set:
        curr = str(
            row.get("BillingCurrency") if row.get("BillingCurrency") is not None else ""
        ).strip()
        if not CURRENCY_RE.match(curr):
            issues.append(
                Issue(
                    "ERROR",
                    "invalid_currency",
                    f"Invalid ISO-4217 BillingCurrency '{curr}'.",
                    row=idx,
                    column="BillingCurrency",
                )
            )
        else:
            seen_currencies.add(curr)

    # Numeric cost checks + sign sanity
    billed = _parse_decimal(row.get("BilledCost")) if "BilledCost" in col_set else None
    effective = _parse_decimal(row.get("EffectiveCost")) if "EffectiveCost" in col_set else None

    if "BilledCost" in col_set and billed is None:
        row_has_invalid_cost = True
        issues.append(
            Issue(
                "ERROR",
                "invalid_decimal",
                f"Invalid BilledCost '{row.get('BilledCost')}'.",
                row=idx,
                column="BilledCost",
            )
        )
    if "EffectiveCost" in col_set and effective is None:
        row_has_invalid_cost = True
        issues.append(
            Issue(
                "ERROR",
                "invalid_decimal",
                f"Invalid EffectiveCost '{row.get('EffectiveCost')}'.",
                row=idx,
                column="EffectiveCost",
            )
        )

    if cat == "Credit":
        if billed is not None and billed > 0:
            issues.append(
                Issue(
                    "WARN",
                    "positive_credit_cost",
                    f"Credit row has positive BilledCost ({billed}); "
                    "credits are typically negative.",
                    row=idx,
                    column="BilledCost",
                )
            )
        if effective is not None and effective > 0:
            issues.append(
                Issue(
                    "WARN",
                    "positive_credit_cost",
                    f"Credit row has positive EffectiveCost ({effective}); "
                    "credits are typically negative.",
                    row=idx,
                    column="EffectiveCost",
                )
            )

    # Optional ConsumedQuantity numeric check
    if "ConsumedQuantity" in col_set:
        qty_raw = row.get("ConsumedQuantity")
        if qty_raw is not None and str(qty_raw).strip() != "" and _parse_decimal(qty_raw) is None:
            issues.append(
                Issue(
                    "ERROR",
                    "invalid_decimal",
                    f"Invalid ConsumedQuantity '{qty_raw}'.",
                    row=idx,
                    column="ConsumedQuantity",
                )
            )

    # Optional Tags JSON object check
    if "Tags" in col_set:
        tags_raw = row.get("Tags")
        if isinstance(tags_raw, str) and tags_raw.strip():
            try:
                parsed_tags = json.loads(tags_raw)
            except json.JSONDecodeError:
                parsed_tags = None
            if not isinstance(parsed_tags, dict):
                issues.append(
                    Issue(
                        "WARN",
                        "invalid_tags_json",
                        "Tags field is not a valid JSON object.",
                        row=idx,
                        column="Tags",
                    )
                )
        elif tags_raw is not None and not isinstance(tags_raw, (str, dict)):
            issues.append(
                Issue(
                    "WARN",
                    "invalid_tags_json",
                    "Tags field is not a JSON object.",
                    row=idx,
                    column="Tags",
                )
            )

    # Date bounds
    parsed_dates: dict[str, datetime | None] = {}
    for start_col, end_col in (
        ("BillingPeriodStart", "BillingPeriodEnd"),
        ("ChargePeriodStart", "ChargePeriodEnd"),
    ):
        if start_col in col_set and end_col in col_set:
            s_raw = str(row.get(start_col) if row.get(start_col) is not None else "")
            e_raw = str(row.get(end_col) if row.get(end_col) is not None else "")
            s_dt = _parse_iso(s_raw)
            e_dt = _parse_iso(e_raw)
            parsed_dates[start_col] = s_dt
            parsed_dates[end_col] = e_dt
            if s_dt is None:
                issues.append(
                    Issue(
                        "ERROR",
                        "invalid_timestamp",
                        f"Invalid ISO-8601 {start_col} '{s_raw}'.",
                        row=idx,
                        column=start_col,
                    )
                )
            if e_dt is None:
                issues.append(
                    Issue(
                        "ERROR",
                        "invalid_timestamp",
                        f"Invalid ISO-8601 {end_col} '{e_raw}'.",
                        row=idx,
                        column=end_col,
                    )
                )
            if s_dt is not None and e_dt is not None:
                is_inverted = _compare_datetimes(s_dt, e_dt)
                if is_inverted is None:
                    issues.append(
                        Issue(
                            "ERROR",
                            "mixed_timezone_awareness",
                            f"{start_col} and {end_col} must both include "
                            "or both omit timezone offsets.",
                            row=idx,
                            column=start_col,
                        )
                    )
                elif is_inverted:
                    issues.append(
                        Issue(
                            "ERROR",
                            "inverted_period",
                            f"{start_col} ({s_raw}) is after {end_col} ({e_raw}).",
                            row=idx,
                            column=start_col,
                        )
                    )

    # Warn if valid charge period falls outside the billing period
    bp_start = parsed_dates.get("BillingPeriodStart")
    bp_end = parsed_dates.get("BillingPeriodEnd")
    cp_start = parsed_dates.get("ChargePeriodStart")
    cp_end = parsed_dates.get("ChargePeriodEnd")
    if all(dt is not None for dt in (bp_start, bp_end, cp_start, cp_end)):
        assert bp_start is not None and bp_end is not None
        assert cp_start is not None and cp_end is not None
        before_bp = _compare_datetimes(bp_start, cp_start)
        after_bp = _compare_datetimes(cp_end, bp_end)
        if before_bp is True or after_bp is True:
            issues.append(
                Issue(
                    "WARN",
                    "charge_outside_billing_period",
                    "ChargePeriod falls outside the declared BillingPeriod bounds.",
                    row=idx,
                    column="ChargePeriodStart",
                )
            )

    return row_has_invalid_cost


def validate_rows(
    columns: list[str],
    rows: list[dict[str, Any]],
    path: str = "<memory>",
    max_issues: int | None = DEFAULT_MAX_ISSUES,
) -> ValidationReport:
    """Validate pre-loaded FOCUS columns and rows and return a structured report."""
    collector = _IssueCollector(max_issues=max_issues)
    col_set = set(columns)
    for col in REQUIRED_COLUMNS:
        if col not in col_set:
            collector.append(
                Issue(
                    "ERROR",
                    "missing_required_column",
                    f"Missing required FOCUS column: {col}",
                    column=col,
                )
            )
    for col in RECOMMENDED_COLUMNS:
        if col not in col_set:
            collector.append(
                Issue(
                    "WARN",
                    "missing_recommended_column",
                    f"Missing recommended FOCUS column: {col}",
                    column=col,
                )
            )

    seen_currencies: set[str] = set()
    invalid_cost_rows = 0
    for idx, row in enumerate(rows, start=1):
        if _validate_row(idx, row, col_set, collector, seen_currencies):
            invalid_cost_rows += 1

    if len(seen_currencies) > 1:
        collector.append(
            Issue(
                "WARN",
                "mixed_currencies",
                f"Multiple billing currencies detected in one export: {sorted(seen_currencies)}.",
                column="BillingCurrency",
            )
        )
    return ValidationReport(
        path=path,
        row_count=len(rows),
        columns=list(columns),
        issues=collector.issues,
        invalid_cost_rows=invalid_cost_rows,
        truncated_issues=collector.truncated,
        max_issues=collector.max_issues,
        _total_errors=collector.total_errors,
        _total_warnings=collector.total_warnings,
    )


def validate_file(
    path: str | Path,
    max_issues: int | None = DEFAULT_MAX_ISSUES,
) -> ValidationReport:
    """Validate a FOCUS billing export file (streaming CSV in constant memory)."""
    file_path = Path(path)
    suffix = _validate_path(file_path)

    if suffix != ".csv":
        columns, rows = load_rows(file_path)
        return validate_rows(columns, rows, path=str(file_path), max_issues=max_issues)

    columns = _read_csv_columns(file_path)
    col_set = set(columns)
    collector = _IssueCollector(max_issues=max_issues)

    for col in REQUIRED_COLUMNS:
        if col not in col_set:
            collector.append(
                Issue(
                    "ERROR",
                    "missing_required_column",
                    f"Missing required FOCUS column: {col}",
                    column=col,
                )
            )
    for col in RECOMMENDED_COLUMNS:
        if col not in col_set:
            collector.append(
                Issue(
                    "WARN",
                    "missing_recommended_column",
                    f"Missing recommended FOCUS column: {col}",
                    column=col,
                )
            )

    seen_currencies: set[str] = set()
    row_count = 0
    invalid_cost_rows = 0
    if columns:
        for idx, row in enumerate(iter_rows(file_path), start=1):
            row_count = idx
            if _validate_row(idx, row, col_set, collector, seen_currencies):
                invalid_cost_rows += 1

    if len(seen_currencies) > 1:
        collector.append(
            Issue(
                "WARN",
                "mixed_currencies",
                f"Multiple billing currencies detected in one export: {sorted(seen_currencies)}.",
                column="BillingCurrency",
            )
        )
    return ValidationReport(
        path=str(file_path),
        row_count=row_count,
        columns=columns,
        issues=collector.issues,
        invalid_cost_rows=invalid_cost_rows,
        truncated_issues=collector.truncated,
        max_issues=collector.max_issues,
        _total_errors=collector.total_errors,
        _total_warnings=collector.total_warnings,
    )


def inspect_file(
    path: str | Path,
    base_currency: str | None = None,
    fx: FxRates | None = None,
) -> dict[str, Any]:
    """Return a compact cost, currency, provider, and service summary (streaming O(1) memory)."""
    file_path = Path(path)
    total_billed = Decimal(0)
    total_effective = Decimal(0)
    by_provider: dict[str, Decimal] = {}
    by_service: dict[str, Decimal] = {}
    by_category: dict[str, int] = {}
    currencies: set[str] = set()
    unconverted: set[str] = set()
    row_count = 0
    invalid_cost_rows = 0
    target_curr = (base_currency or (fx.base if fx is not None else "")).upper() or None

    for row in iter_rows(file_path):
        row_count += 1
        billed_dec = _parse_decimal(row.get("BilledCost"))
        effective_dec = _parse_decimal(row.get("EffectiveCost"))
        if billed_dec is None or effective_dec is None:
            invalid_cost_rows += 1
        billed = billed_dec or Decimal(0)
        effective = effective_dec or Decimal(0)
        curr = str(row.get("BillingCurrency") or "").strip()
        if curr:
            currencies.add(curr)
        if target_curr and curr:
            billed, ok_b = convert_amount(billed, curr, target_curr, fx)
            effective, ok_e = convert_amount(effective, curr, target_curr, fx)
            if not (ok_b and ok_e):
                unconverted.add(curr)
        total_billed += billed
        total_effective += effective
        prov = str(row.get("ProviderName") or "Unknown").strip() or "Unknown"
        by_provider[prov] = by_provider.get(prov, Decimal(0)) + effective
        svc = str(row.get("ServiceName") or "Unknown").strip() or "Unknown"
        by_service[svc] = by_service.get(svc, Decimal(0)) + effective
        cat = str(row.get("ChargeCategory") or "Unknown").strip() or "Unknown"
        by_category[cat] = by_category.get(cat, 0) + 1

    result: dict[str, Any] = {
        "path": str(file_path),
        "rows": row_count,
        "invalid_cost_rows": invalid_cost_rows,
        "currencies": sorted(currencies),
        "total_billed_cost": float(round(total_billed, 4)),
        "total_effective_cost": float(round(total_effective, 4)),
        "effective_cost_by_provider": {
            k: float(round(v, 4)) for k, v in sorted(by_provider.items())
        },
        "effective_cost_by_service": {k: float(round(v, 4)) for k, v in sorted(by_service.items())},
        "rows_by_charge_category": dict(sorted(by_category.items())),
    }
    if target_curr and (fx is not None or base_currency):
        result["base_currency"] = target_curr
        result["fx_unconverted_currencies"] = sorted(unconverted)
        if fx is not None:
            result["fx"] = {"base": fx.base, "date": fx.date, "source": fx.source}
    return result
