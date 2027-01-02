"""Intentionally weak test suite: passes unittest, but fails testtruth checks/mutation."""

from __future__ import annotations

import unittest

from pricing import apply_discount


class TestPricingWeak(unittest.TestCase):
    def test_discount_smoke(self) -> None:
        result = apply_discount(2000, 10)
        self.assertIsNotNone(result)
        self.assertTrue(result >= 0)
