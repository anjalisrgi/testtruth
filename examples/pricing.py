"""Synthetic discount pricing module used by the testtruth examples."""

from __future__ import annotations


def apply_discount(amount_cents: int, pct: int, *, min_order_cents: int = 1000) -> int:
    """Apply percentage discount only when order meets minimum threshold."""
    if amount_cents < 0:
        raise ValueError("amount_cents must be non-negative")
    if pct <= 0 or amount_cents < min_order_cents:
        return amount_cents
    if pct > 50:
        pct = 50
    return amount_cents - (amount_cents * pct // 100)
