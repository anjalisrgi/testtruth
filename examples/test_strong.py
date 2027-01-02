"""Strong business-invariant test suite verifying exact outcomes and guardrails."""

from __future__ import annotations

import unittest

from pricing import apply_discount


class TestPricingStrong(unittest.TestCase):
    def test_applies_exact_percentage_above_threshold(self) -> None:
        self.assertEqual(apply_discount(2000, 10), 1800)

    def test_skips_discount_below_minimum_order(self) -> None:
        self.assertEqual(apply_discount(500, 20), 500)

    def test_caps_discount_at_fifty_percent(self) -> None:
        self.assertEqual(apply_discount(2000, 80), 1000)

    def test_rejects_negative_amount(self) -> None:
        with self.assertRaises(ValueError):
            apply_discount(-1, 10)
