"""Data contracts for breakload unit conversion and rope construction normalization."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum
from typing import Tuple


class FiberFamily(str, Enum):
    """Canonical marine mooring fiber classifications."""

    HMPE = "HMPE"
    ARAMID = "ARAMID"
    POLYESTER_PET = "POLYESTER_PET"
    NYLON_PA6 = "NYLON_PA6"
    POLYPROPYLENE_PP = "POLYPROPYLENE_PP"
    UNKNOWN = "UNKNOWN"


class BraidArchitecture(str, Enum):
    """Standardized mooring hawser strand constructions."""

    EIGHT_STRAND_PLAITED = "8_STRAND_PLAITED"
    TWELVE_STRAND_SINGLE = "12_STRAND_SINGLE"
    DOUBLE_BRAID = "DOUBLE_BRAID"
    THREE_STRAND_TWISTED = "3_STRAND_TWISTED"
    UNSPECIFIED = "UNSPECIFIED"


@dataclass(frozen=True)
class UnitConversionTrace:
    """Audit record of an imperial or metric unit conversion step."""

    source_raw: str
    source_value: str
    source_unit: str
    normalized_value: Decimal
    normalized_unit: str
    conversion_factor: Decimal


@dataclass(frozen=True)
class NormalizedHawserSpec:
    """Normalized mechanical and material specification parsed from a query."""

    mbl_kn: Decimal | None
    diameter_mm: Decimal | None
    braid: BraidArchitecture
    fiber_family: FiberFamily
    raw_fiber_aliases: Tuple[str, ...]
    sheath_hint: str | None
    requires_surge_elongation: bool
    min_elongation_pct: float
    conversions: Tuple[UnitConversionTrace, ...] = field(default_factory=tuple)
    diagnostics: Tuple[str, ...] = field(default_factory=tuple)
