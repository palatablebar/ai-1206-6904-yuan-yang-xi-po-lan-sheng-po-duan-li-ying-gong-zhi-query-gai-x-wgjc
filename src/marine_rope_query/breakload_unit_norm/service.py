"""Breakload force conversion, braid geometry normalization, and fiber taxonomy mapper."""

from __future__ import annotations

import math
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Dict, List, Tuple

from marine_rope_query.breakload_unit_norm.contracts import (
    BraidArchitecture,
    FiberFamily,
    NormalizedHawserSpec,
    UnitConversionTrace,
)
from marine_rope_query.hawser_term_lexer.contracts import LexerResult, TokenKind


class BreakloadUnitNormService:
    """Convert mixed imperial/metric mooring loads and diameters to canonical SI units."""

    QUANT_3 = Decimal("0.001")
    QUANT_2 = Decimal("0.01")
    PI_DEC = Decimal(str(math.pi))
    INCH_TO_MM = Decimal("25.4")

    FORCE_TO_KN: Dict[str, Decimal] = {
        "kn": Decimal("1"),
        "千牛": Decimal("1"),
        "tf": Decimal("9.80665"),
        "mt": Decimal("9.80665"),
        "tonne": Decimal("9.80665"),
        "tonnes": Decimal("9.80665"),
        "吨力": Decimal("9.80665"),
        "公吨": Decimal("9.80665"),
        "lt": Decimal("9.96401641818"),
        "英吨": Decimal("9.96401641818"),
        "st": Decimal("8.896443230521"),
        "ton": Decimal("8.896443230521"),
        "tons": Decimal("8.896443230521"),
        "短吨": Decimal("8.896443230521"),
        "kgf": Decimal("0.00980665"),
    }

    FIBER_ALIAS_MAP: Dict[str, FiberFamily] = {
        "hmpe": FiberFamily.HMPE,
        "uhmwpe": FiberFamily.HMPE,
        "dyneema": FiberFamily.HMPE,
        "sk78": FiberFamily.HMPE,
        "sk75": FiberFamily.HMPE,
        "sk99": FiberFamily.HMPE,
        "spectra": FiberFamily.HMPE,
        "迪尼玛": FiberFamily.HMPE,
        "大力马": FiberFamily.HMPE,
        "aramid": FiberFamily.ARAMID,
        "kevlar": FiberFamily.ARAMID,
        "twaron": FiberFamily.ARAMID,
        "technora": FiberFamily.ARAMID,
        "芳纶": FiberFamily.ARAMID,
        "nylon": FiberFamily.NYLON_PA6,
        "pa6": FiberFamily.NYLON_PA6,
        "pa66": FiberFamily.NYLON_PA6,
        "polyamide": FiberFamily.NYLON_PA6,
        "锦纶": FiberFamily.NYLON_PA6,
        "尼龙": FiberFamily.NYLON_PA6,
        "pet": FiberFamily.POLYESTER_PET,
        "polyester": FiberFamily.POLYESTER_PET,
        "dacron": FiberFamily.POLYESTER_PET,
        "涤纶": FiberFamily.POLYESTER_PET,
        "聚酯": FiberFamily.POLYESTER_PET,
        "pp": FiberFamily.POLYPROPYLENE_PP,
        "polypropylene": FiberFamily.POLYPROPYLENE_PP,
        "丙纶": FiberFamily.POLYPROPYLENE_PP,
        "聚丙烯": FiberFamily.POLYPROPYLENE_PP,
    }

    BASE_ELONGATION_PCT: Dict[FiberFamily, float] = {
        FiberFamily.HMPE: 3.5,
        FiberFamily.ARAMID: 2.8,
        FiberFamily.POLYESTER_PET: 12.0,
        FiberFamily.NYLON_PA6: 18.0,
        FiberFamily.POLYPROPYLENE_PP: 15.0,
        FiberFamily.UNKNOWN: 3.0,
    }

    STRAND_MBL_MULTIPLIER: Dict[BraidArchitecture, Decimal] = {
        BraidArchitecture.TWELVE_STRAND_SINGLE: Decimal("1.00"),
        BraidArchitecture.EIGHT_STRAND_PLAITED: Decimal("0.92"),
        BraidArchitecture.DOUBLE_BRAID: Decimal("0.96"),
        BraidArchitecture.THREE_STRAND_TWISTED: Decimal("0.82"),
        BraidArchitecture.UNSPECIFIED: Decimal("1.00"),
    }

    def convert_force_to_kn(self, raw_num: str, unit: str) -> Tuple[Decimal | None, UnitConversionTrace | None]:
        """Convert a breakload force expression to kN with Decimal precision."""
        cleaned = raw_num.replace(",", "").strip()
        try:
            value = Decimal(cleaned)
        except InvalidOperation:
            return None, None
        if value <= Decimal("0"):
            return None, None
        factor = self.FORCE_TO_KN.get(unit.lower())
        if factor is None:
            return None, None
        kn_val = (value * factor).quantize(self.QUANT_3, rounding=ROUND_HALF_UP)
        trace = UnitConversionTrace(
            source_raw=f"{raw_num}{unit}",
            source_value=cleaned,
            source_unit=unit.lower(),
            normalized_value=kn_val,
            normalized_unit="kN",
            conversion_factor=factor,
        )
        return kn_val, trace

    def _parse_fractional_number(self, expr: str) -> Decimal | None:
        expr = expr.strip()
        if "-" in expr and "/" in expr:
            whole_part, frac_part = expr.split("-", 1)
            num_s, den_s = frac_part.split("/", 1)
            try:
                whole = Decimal(whole_part)
                num = Decimal(num_s)
                den = Decimal(den_s)
                if den <= 0:
                    return None
                return whole + (num / den)
            except (InvalidOperation, ZeroDivisionError):
                return None
        if "/" in expr:
            num_s, den_s = expr.split("/", 1)
            try:
                num = Decimal(num_s)
                den = Decimal(den_s)
                if den <= 0:
                    return None
                return num / den
            except (InvalidOperation, ZeroDivisionError):
                return None
        try:
            val = Decimal(expr)
            return val if val > 0 else None
        except InvalidOperation:
            return None

    def convert_diameter_to_mm(self, raw_num: str, unit: str) -> Tuple[Decimal | None, UnitConversionTrace | None]:
        """Convert mm, cm, fractional inches, or maritime circumference to mm."""
        val = self._parse_fractional_number(raw_num)
        if val is None:
            return None, None
        unit_l = unit.lower()
        if unit_l in {"mm", "毫米"}:
            factor = Decimal("1")
        elif unit_l == "cm":
            factor = Decimal("10")
        elif unit_l in {"in", "inch", "inches", "英寸"}:
            factor = self.INCH_TO_MM
        elif unit_l == "circ":
            factor = (self.INCH_TO_MM / self.PI_DEC).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
        else:
            return None, None
        mm_val = (val * factor).quantize(self.QUANT_2, rounding=ROUND_HALF_UP)
        trace = UnitConversionTrace(
            source_raw=f"{raw_num}{unit}",
            source_value=str(val),
            source_unit=unit_l,
            normalized_value=mm_val,
            normalized_unit="mm",
            conversion_factor=factor,
        )
        return mm_val, trace

    def estimate_reference_mbl_kn(
        self,
        diameter_mm: Decimal | None,
        fiber: FiberFamily,
        braid: BraidArchitecture,
    ) -> Decimal | None:
        """Estimate catalog MBL (kN) from diameter, fiber modulus, and braid architecture."""
        if diameter_mm is None or fiber == FiberFamily.UNKNOWN:
            return None
        base_at_64mm = {
            FiberFamily.HMPE: Decimal("2450"),
            FiberFamily.ARAMID: Decimal("2380"),
            FiberFamily.POLYESTER_PET: Decimal("920"),
            FiberFamily.NYLON_PA6: Decimal("810"),
            FiberFamily.POLYPROPYLENE_PP: Decimal("490"),
        }[fiber]
        scale = (diameter_mm / Decimal("64")) ** 2
        braid_mult = self.STRAND_MBL_MULTIPLIER.get(braid, Decimal("1.00"))
        return (base_at_64mm * scale * braid_mult).quantize(self.QUANT_3, rounding=ROUND_HALF_UP)

    def normalize(self, lexer_result: LexerResult) -> NormalizedHawserSpec:
        """Produce canonical physical and material specs from tokenized hawser query."""
        mbl_kn: Decimal | None = None
        diameter_mm: Decimal | None = None
        braid = BraidArchitecture.UNSPECIFIED
        fiber = FiberFamily.UNKNOWN
        raw_aliases: List[str] = []
        sheath_hint: str | None = None
        requires_surge = False
        conversions: List[UnitConversionTrace] = []
        diagnostics: List[str] = []

        for tok in lexer_result.tokens:
            if tok.kind == TokenKind.LOAD_QUANTITY and tok.numeric_value and tok.unit_hint:
                converted, trace = self.convert_force_to_kn(tok.numeric_value, tok.unit_hint)
                if converted is None or trace is None:
                    diagnostics.append("UNRECOGNIZED_UNIT")
                else:
                    if mbl_kn is not None and abs(mbl_kn - converted) > Decimal("1.0"):
                        diagnostics.append("MULTIPLE_LOAD_SPECIFIED")
                    mbl_kn = converted if mbl_kn is None else max(mbl_kn, converted)
                    conversions.append(trace)
            elif tok.kind == TokenKind.DIAMETER_QUANTITY and tok.numeric_value and tok.unit_hint:
                converted_d, trace_d = self.convert_diameter_to_mm(tok.numeric_value, tok.unit_hint)
                if converted_d is None or trace_d is None:
                    diagnostics.append("UNRECOGNIZED_UNIT")
                else:
                    diameter_mm = converted_d
                    conversions.append(trace_d)
            elif tok.kind == TokenKind.STRAND_SPEC and tok.numeric_value:
                if tok.numeric_value == "8":
                    braid = BraidArchitecture.EIGHT_STRAND_PLAITED
                elif tok.numeric_value == "12":
                    braid = BraidArchitecture.TWELVE_STRAND_SINGLE
                elif tok.numeric_value == "3":
                    braid = BraidArchitecture.THREE_STRAND_TWISTED
            elif tok.kind == TokenKind.FIBER_TERM:
                lower = tok.normalized.lower()
                raw_aliases.append(tok.normalized)
                for key, fam in self.FIBER_ALIAS_MAP.items():
                    if key in lower:
                        fiber = fam
                        break
            elif tok.kind == TokenKind.SHEATH_TERM:
                sheath_hint = tok.normalized.upper()
            elif tok.kind == TokenKind.DUTY_MODIFIER:
                lower = tok.normalized.lower()
                if lower in {"tail", "surge", "尾缆", "浪涌"}:
                    requires_surge = True

        if fiber == FiberFamily.NYLON_PA6:
            requires_surge = True
        if mbl_kn is None and diameter_mm is not None and fiber != FiberFamily.UNKNOWN:
            mbl_kn = self.estimate_reference_mbl_kn(diameter_mm, fiber, braid)
            if mbl_kn is not None:
                diagnostics.append("MBL_ESTIMATED_FROM_DIAMETER")

        min_elong = self.BASE_ELONGATION_PCT[fiber]
        if requires_surge and min_elong < 12.0:
            min_elong = 12.0

        return NormalizedHawserSpec(
            mbl_kn=mbl_kn,
            diameter_mm=diameter_mm,
            braid=braid,
            fiber_family=fiber,
            raw_fiber_aliases=tuple(raw_aliases),
            sheath_hint=sheath_hint,
            requires_surge_elongation=requires_surge,
            min_elongation_pct=min_elong,
            conversions=tuple(conversions),
            diagnostics=tuple(diagnostics),
        )
