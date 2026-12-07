"""Unit tests for hawser_term_lexer."""

import unittest

from marine_rope_query.hawser_term_lexer import HawserTermLexerService, TokenKind


class TestHawserTermLexer(unittest.TestCase):
    def setUp(self) -> None:
        self.lexer = HawserTermLexerService()

    def test_clean_mixed_imperial_and_metric_tokens(self) -> None:
        raw = "120tf 12-strand 64mm Dyneema mooring"
        res = self.lexer.tokenize(raw)
        self.assertFalse(res.is_empty)
        kinds = [t.kind for t in res.tokens]
        self.assertEqual(
            kinds,
            [
                TokenKind.LOAD_QUANTITY,
                TokenKind.STRAND_SPEC,
                TokenKind.DIAMETER_QUANTITY,
                TokenKind.FIBER_TERM,
                TokenKind.DUTY_MODIFIER,
            ],
        )
        self.assertEqual(res.tokens[0].numeric_value, "120")
        self.assertEqual(res.tokens[0].unit_hint, "tf")
        self.assertEqual(res.tokens[1].numeric_value, "12")
        self.assertEqual(res.tokens[2].numeric_value, "64")
        self.assertEqual(res.tokens[2].unit_hint, "mm")

    def test_zero_width_and_emoji_offsets(self) -> None:
        raw = "\ufeff⚓120\u200btf🔥 8股 64mm 迪尼\u200d玛"
        res = self.lexer.tokenize(raw)
        self.assertEqual(len(res.stripped_control_positions), 3)
        raw_bytes = raw.encode("utf-8")
        for tok in res.tokens:
            cs, ce = tok.char_span
            bs, be = tok.utf8_byte_span
            self.assertEqual(raw[cs:ce], tok.raw_slice)
            self.assertEqual(raw_bytes[bs:be].decode("utf-8"), tok.raw_slice)
        self.assertEqual(res.tokens[0].normalized, "120tf")
        self.assertEqual(res.tokens[0].raw_slice, "120\u200btf")
        self.assertEqual(res.tokens[-1].normalized, "迪尼玛")
        self.assertEqual(res.tokens[-1].raw_slice, "迪尼\u200d玛")

    def test_fullwidth_nfkc_folding_preserves_raw_span(self) -> None:
        raw = "１２０ｋＮ　２－１／２＂ 锦纶"
        res = self.lexer.tokenize(raw)
        self.assertGreaterEqual(len(res.tokens), 3)
        self.assertEqual(res.tokens[0].kind, TokenKind.LOAD_QUANTITY)
        self.assertEqual(res.tokens[0].numeric_value, "120")
        self.assertEqual(res.tokens[0].unit_hint, "kn")
        cs, ce = res.tokens[0].char_span
        self.assertEqual(raw[cs:ce], "１２０ｋＮ")

    def test_fractional_inch_and_circumference_parsing(self) -> None:
        raw = '2-1/4" 9circ 90LT Kevlar'
        res = self.lexer.tokenize(raw)
        self.assertEqual(res.tokens[0].kind, TokenKind.DIAMETER_QUANTITY)
        self.assertEqual(res.tokens[0].numeric_value, "2-1/4")
        self.assertEqual(res.tokens[0].unit_hint, "inch")
        self.assertEqual(res.tokens[1].kind, TokenKind.DIAMETER_QUANTITY)
        self.assertEqual(res.tokens[1].unit_hint, "circ")
        self.assertEqual(res.tokens[2].kind, TokenKind.LOAD_QUANTITY)
        self.assertEqual(res.tokens[2].unit_hint, "lt")

    def test_empty_and_control_only_diagnostics(self) -> None:
        res = self.lexer.tokenize("\u200b\u200c\ufeff\u2060  ")
        self.assertTrue(res.is_empty)
        self.assertIn("EMPTY_OR_CONTROL_ONLY", res.diagnostics)
        self.assertEqual(res.domain_token_ratio, 0.0)

    def test_domain_token_ratio_distinguishes_noise_from_mooring(self) -> None:
        clean = self.lexer.tokenize("120tf 12-strand 64mm HMPE mooring")
        noise = self.lexer.tokenize("espresso grinder stainless steel cup")
        self.assertGreaterEqual(clean.domain_token_ratio, 0.8)
        self.assertEqual(noise.domain_token_ratio, 0.0)


if __name__ == "__main__":
    unittest.main()
