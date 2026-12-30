"""Multi-currency FX conversion with live keyless API fetch, TTL cache, and offline snapshots."""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
DEFAULT_CACHE_DIR = Path.home() / ".cache" / "focus-lint"
DEFAULT_CACHE_TTL_SECONDS = 43200  # 12 hours
DEFAULT_TIMEOUT_SECONDS = 10

ZERO_DECIMAL_CURRENCIES = frozenset(
    {
        "BIF",
        "CLP",
        "DJF",
        "GNF",
        "ISK",
        "JPY",
        "KMF",
        "KRW",
        "PYG",
        "RWF",
        "UGX",
        "VND",
        "VUV",
        "XAF",
        "XOF",
        "XPF",
    }
)

FX_ENDPOINTS = (
    ("open.er-api.com", "https://open.er-api.com/v6/latest/{base}"),
    ("frankfurter.app", "https://api.frankfurter.app/latest?from={base}"),
)


def _normalize_currency(code: str) -> str:
    norm = code.strip().upper()
    if not CURRENCY_RE.match(norm):
        raise ValueError(f"Invalid ISO-4217 currency code: '{code}'. Expected 3 uppercase letters.")
    return norm


def _parse_rate(code: str, value: Any) -> Decimal:
    if isinstance(value, bool):
        raise TypeError(f"Invalid FX rate for {code}: boolean value.")
    try:
        dec = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f"Invalid FX rate for {code}: '{value}'.") from exc
    if not dec.is_finite() or dec <= 0:
        raise ValueError(f"FX rate for {code} must be positive and finite (got {value}).")
    return dec


@dataclass
class FxRates:
    """Immutable-style snapshot mapping ISO-4217 currency codes to rates per 1 `base` unit."""

    base: str
    rates: dict[str, Decimal]
    date: str
    source: str = "file"
    provider: str = ""

    def __post_init__(self) -> None:
        self.base = _normalize_currency(self.base)
        cleaned: dict[str, Decimal] = {}
        for k, v in self.rates.items():
            code = str(k).strip().upper()
            if CURRENCY_RE.match(code):
                cleaned[code] = _parse_rate(code, v)
        cleaned[self.base] = Decimal(1)
        self.rates = dict(sorted(cleaned.items()))

    def convert(
        self, amount: Decimal, from_currency: str, to_currency: str
    ) -> tuple[Decimal, bool]:
        """Convert `amount` from `from_currency` to `to_currency` using exact Decimal arithmetic."""
        src = from_currency.strip().upper()
        dst = to_currency.strip().upper()
        if not src or src == dst:
            return amount, True
        src_rate = self.rates.get(src)
        dst_rate = self.rates.get(dst)
        if src_rate is None or dst_rate is None:
            return amount, False
        base_amt = amount / src_rate
        return base_amt * dst_rate, True

    def to_dict(self) -> dict[str, Any]:
        return {
            "base": self.base,
            "date": self.date,
            "source": self.source,
            "provider": self.provider,
            "currency_count": len(self.rates),
            "rates": {k: float(round(v, 8)) for k, v in self.rates.items()},
        }

    def compact_dict(self, include_currencies: set[str] | None = None) -> dict[str, Any]:
        """Compact JSON representation suitable for embedding in offline HTML dashboards."""
        if include_currencies is None:
            rate_map = {k: round(float(v), 6) for k, v in self.rates.items()}
        else:
            keep = {self.base} | {c.upper() for c in include_currencies if c}
            rate_map = {k: round(float(v), 6) for k, v in self.rates.items() if k in keep}
        return {
            "base": self.base,
            "date": self.date,
            "source": self.source,
            "provider": self.provider,
            "rates": rate_map,
        }


def convert_amount(
    amount: Decimal,
    from_currency: str,
    to_currency: str | None,
    fx: FxRates | None,
) -> tuple[Decimal, bool]:
    """Convert an amount when a target currency and FX table are provided."""
    if not to_currency:
        return amount, True
    src = from_currency.strip().upper()
    dst = to_currency.strip().upper()
    if not src or src == dst:
        return amount, True
    if fx is None:
        return amount, False
    return fx.convert(amount, src, dst)


def load_fx_rates(path: str | Path) -> FxRates:
    """Load an offline FX snapshot JSON file."""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"FX rates file not found: {p}")
    with p.open("r", encoding="utf-8") as fh:
        try:
            data = json.load(fh)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON in FX rates file {p}: {exc}") from exc
    if not isinstance(data, dict):
        raise TypeError("FX rates file must be a JSON object.")
    raw_base = data.get("base")
    raw_rates = data.get("rates")
    if not isinstance(raw_base, str) or not isinstance(raw_rates, dict) or not raw_rates:
        raise ValueError("FX rates JSON must include string 'base' and non-empty object 'rates'.")
    return FxRates(
        base=raw_base,
        rates=raw_rates,
        date=str(data.get("date") or datetime.now(timezone.utc).date().isoformat()),
        source=str(data.get("source") or "file"),
        provider=str(data.get("provider") or p.name),
    )


def save_fx_rates(fx: FxRates, path: str | Path) -> Path:
    """Persist an FX rate snapshot to JSON on disk."""
    dst = Path(path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(json.dumps(fx.to_dict(), indent=2) + "\n", encoding="utf-8")
    return dst


def _parse_provider_payload(provider: str, base: str, payload: dict[str, Any]) -> FxRates:
    if provider == "open.er-api.com":
        if payload.get("result") != "success":
            raise ValueError(f"{provider} returned non-success result: {payload.get('error-type')}")
        raw_rates = payload.get("rates")
        raw_date = str(payload.get("time_last_update_utc") or "")
        # Extract ISO date when available, otherwise today UTC.
        fx_date = datetime.now(timezone.utc).date().isoformat()
        if raw_date:
            try:
                parsed_dt = datetime.strptime(raw_date[:25].strip(), "%a, %d %b %Y %H:%M:%S")
                fx_date = parsed_dt.date().isoformat()
            except ValueError:
                pass
    else:
        raw_rates = payload.get("rates")
        fx_date = str(payload.get("date") or datetime.now(timezone.utc).date().isoformat())

    if not isinstance(raw_rates, dict) or not raw_rates:
        raise ValueError(f"{provider} returned empty rates payload.")

    return FxRates(
        base=base,
        rates=raw_rates,
        date=fx_date,
        source="live",
        provider=provider,
    )


def _read_cache(cache_file: Path, ttl_seconds: int) -> FxRates | None:
    if ttl_seconds <= 0 or not cache_file.is_file():
        return None
    try:
        age = time.time() - cache_file.stat().st_mtime
        if age < 0 or age > ttl_seconds:
            return None
        fx = load_fx_rates(cache_file)
    except (OSError, ValueError, TypeError):
        return None
    else:
        fx.source = "cache"
        return fx


def _write_cache(fx: FxRates, cache_file: Path) -> None:
    try:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(json.dumps(fx.to_dict(), indent=2) + "\n", encoding="utf-8")
    except OSError:
        # Read-only environments should still succeed with live in-memory rates.
        pass


def fetch_live_rates(
    base: str = "USD",
    cache_ttl_seconds: int = DEFAULT_CACHE_TTL_SECONDS,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    use_cache: bool = True,
    cache_dir: Path | None = None,
) -> FxRates:
    """Fetch live ISO-4217 FX rates from free keyless APIs with local TTL caching."""
    norm_base = _normalize_currency(base)
    if timeout < 1:
        raise ValueError("timeout must be >= 1 second.")

    cache_file = (cache_dir or DEFAULT_CACHE_DIR) / f"fx_rates_{norm_base}.json"
    if use_cache:
        cached = _read_cache(cache_file, cache_ttl_seconds)
        if cached is not None:
            return cached

    errors: list[str] = []
    for provider, template in FX_ENDPOINTS:
        url = template.format(base=norm_base)
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "focus-lint/0.4.0 (+https://github.com/Harish118726/focus-lint)"
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw_bytes = resp.read()
            payload = json.loads(raw_bytes.decode("utf-8"))
            if not isinstance(payload, dict):
                errors.append(f"{provider}: response was not a JSON object")
                continue
            fx = _parse_provider_payload(provider, norm_base, payload)
        except (
            urllib.error.URLError,
            TimeoutError,
            OSError,
            json.JSONDecodeError,
            ValueError,
            TypeError,
        ) as exc:
            errors.append(f"{provider}: {exc}")
        else:
            if use_cache:
                _write_cache(fx, cache_file)
            return fx

    detail = "; ".join(errors)
    raise ValueError(
        f"Unable to fetch live FX rates for {norm_base} ({detail}). "
        "Pass --fx-rates <file.json> for offline conversion."
    )


def resolve_fx(
    base_currency: str | None = None,
    fx_live: bool = False,
    fx_rates_path: str | Path | None = None,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    cache_ttl_seconds: int = DEFAULT_CACHE_TTL_SECONDS,
) -> tuple[str | None, FxRates | None]:
    """Resolve CLI FX arguments into `(normalized_base_currency, FxRates | None)`."""
    if fx_live and fx_rates_path:
        raise ValueError("Pass either --fx-live or --fx-rates, not both.")
    norm_base = _normalize_currency(base_currency) if base_currency else None
    if fx_rates_path:
        fx = load_fx_rates(fx_rates_path)
        return (norm_base or fx.base), fx
    if fx_live:
        target = norm_base or "USD"
        fx = fetch_live_rates(base=target, cache_ttl_seconds=cache_ttl_seconds, timeout=timeout)
        return target, fx
    return norm_base, None
