"""Provider prices used to record what each call cost (personal mode tracks real spend).

DeepSeek prices are copied from https://api-docs.deepseek.com/quick_start/pricing as read on
2026-10-18 (D-051). They change: when they do, update this table and the date. Peak and
off-peak are both listed there; off-peak is half of peak. Chinese public holidays (always
off-peak) are not modelled, so a holiday call is recorded at the peak price: an overestimate,
never an underestimate.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime


@dataclass(frozen=True)
class TokenPrices:
    """USD per 1M tokens at peak; off-peak is half."""

    cache_hit: float
    cache_miss: float
    output: float


DEEPSEEK_PRICES: dict[str, TokenPrices] = {
    "deepseek-flash": TokenPrices(cache_hit=0.006, cache_miss=0.30, output=1.20),
    "deepseek-v4-pro": TokenPrices(cache_hit=0.044, cache_miss=1.32, output=3.96),
    # Retired name, served and billed as deepseek-flash (same page).
    "deepseek-v4-flash": TokenPrices(cache_hit=0.006, cache_miss=0.30, output=1.20),
}

# Peak windows, UTC, Monday to Friday (same page): 01:00-04:00 and 06:00-10:00.
_PEAK_HOURS = frozenset([1, 2, 3, 6, 7, 8, 9])


def is_deepseek_peak(at: datetime) -> bool:
    at = at.astimezone(UTC)
    return at.weekday() < 5 and at.hour in _PEAK_HOURS


def llm_cost_usd(
    model: str,
    uncached_input_tokens: int,
    cached_input_tokens: int,
    output_tokens: int,
    at: datetime | None = None,
) -> float | None:
    """Cost of one call, or None for a model without a known price."""
    prices = DEEPSEEK_PRICES.get(model)
    if prices is None:
        return None
    factor = 1.0 if is_deepseek_peak(at or datetime.now(UTC)) else 0.5
    total = (
        uncached_input_tokens * prices.cache_miss
        + cached_input_tokens * prices.cache_hit
        + output_tokens * prices.output
    )
    return round(total * factor / 1_000_000, 8)
