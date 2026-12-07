"""Unit tests for breakload_unit_norm."""

import unittest
from decimal import Decimal

from marine_rope_query.breakload_unit_norm import (
    BraidArchitecture,
    BreakloadUnitNormService,
    FiberFamily,
)
from marine_rope_query.hawser_term_lexer import HawserTermLexerService


class TestBreakloadUnitNorm(unittest.TestCase):
    def setUp(self) -> None:
        self.lexer = HawserTermLexerService()
        self.norm = BreakloadUnitNormService()

    def test_decimal_force_conversions_tf_lt_st_kgf(self) -> None:
        kn_tf, _ = self.norm.convert_force_to_kn("100", "tf")
        kn_lt, _ = self.norm.convert_force_to_kn("100", "lt")
        kn_kgf, _ = self.norm.convert_force_to_kn("10000", "kgf")
        self.assertEqual(kn_tf, Decimal("980.665"))
        self.assertEqual(kn_lt, Decimal("996.402"))
        self.assertEqual(kn_kgf, Decimal("98.067"))

    def test_fractional_inch_and_circumference_to_mm(self) -> None:
        mm_frac, _ = self.norm.convert_diameter_to_mm("2-1/2", "inch")
        mm_circ, _ = self.norm.convert_diameter_to_mm("8", "circ")
        self.assertEqual(mm_frac, Decimal("63.50"))
        self.assertEqual(mm_circ, Decimal("64.68"))

    def test_strand_architecture_and_fiber_normalization(self) -> None:
        lex = self.lexer.tokenize("120tf 12-strand 64mm 迪尼玛 mooring")
        spec = self.norm.normalize(lex)
        self.assertEqual(spec.mbl_kn, Decimal("1176.798"))
        self.assertEqual(spec.diameter_mm, Decimal("64.00"))
        self.assertEqual(spec.braid, BraidArchitecture.TWELVE_STRAND_SINGLE)
        self.assertEqual(spec.fiber_family, FiberFamily.HMPE)
        self.assertFalse(spec.requires_surge_elongation)

    def test_nylon_surge_tail_enforces_elongation_floor(self) -> None:
        lex = self.lexer.tokenize("810kN 8股 64mm 锦纶 tail")
        spec = self.norm.normalize(lex)
        self.assertEqual(spec.braid, BraidArchitecture.EIGHT_STRAND_PLAITED)
        self.assertEqual(spec.fiber_family, FiberFamily.NYLON_PA6)
        self.assertTrue(spec.requires_surge_elongation)
        self.assertGreaterEqual(spec.min_elongation_pct, 18.0)

    def test_estimate_mbl_when_force_omitted(self) -> None:
        lex = self.lexer.tokenize("12-strand 64mm HMPE mooring")
        spec = self.norm.normalize(lex)
        self.assertEqual(spec.mbl_kn, Decimal("2450.000"))
        self.assertIn("MBL_ESTIMATED_FROM_DIAMETER", spec.diagnostics)

    def test_reject_non_positive_or_invalid_units(self) -> None:
        kn_zero, _ = self.norm.convert_force_to_kn("0", "tf")
        kn_bad, _ = self.norm.convert_force_to_kn("abc", "kn")
        mm_bad_frac, _ = self.norm.convert_diameter_to_mm("2-1/0", "inch")
        self.assertIsNone(kn_zero)
        self.assertIsNone(kn_bad)
        self.assertIsNone(mm_bad_frac)


if __name__ == "__main__":
    unittest.main()
