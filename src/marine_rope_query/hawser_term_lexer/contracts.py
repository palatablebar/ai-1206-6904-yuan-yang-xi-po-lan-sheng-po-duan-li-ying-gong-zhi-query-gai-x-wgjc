"""Data contracts for maritime hawser lexical analysis and offset preservation."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Tuple


class TokenKind(str, Enum):
    """Typed lexical categories for mooring hawser search queries."""

    LOAD_QUANTITY = "LOAD_QUANTITY"
    DIAMETER_QUANTITY = "DIAMETER_QUANTITY"
    STRAND_SPEC = "STRAND_SPEC"
    FIBER_TERM = "FIBER_TERM"
    SHEATH_TERM = "SHEATH_TERM"
    DUTY_MODIFIER = "DUTY_MODIFIER"
    GENERAL_TERM = "GENERAL_TERM"


@dataclass(frozen=True)
class CharOffsetMapping:
    """Bidirectional alignment between normalized text and original raw query indices."""

    normalized_text: str
    raw_char_indices: Tuple[int, ...]
    raw_utf8_byte_starts: Tuple[int, ...]
    raw_utf8_byte_ends: Tuple[int, ...]
    stripped_control_count: int
    fullwidth_folded_count: int

    def slice_raw_range(self, raw_query: str, norm_start: int, norm_end: int) -> Tuple[Tuple[int, int], Tuple[int, int]]:
        """Map a half-open span [norm_start, norm_end) back to raw char and UTF-8 byte spans."""
        if norm_start >= norm_end or not self.raw_char_indices:
            return (0, 0), (0, 0)
        clamped_start = max(0, min(norm_start, len(self.raw_char_indices) - 1))
        clamped_end = max(clamped_start + 1, min(norm_end, len(self.raw_char_indices)))
        raw_start = self.raw_char_indices[clamped_start]
        raw_end = self.raw_char_indices[clamped_end - 1] + 1
        byte_start = self.raw_utf8_byte_starts[clamped_start]
        byte_end = self.raw_utf8_byte_ends[clamped_end - 1]
        if raw_end > len(raw_query):
            raw_end = len(raw_query)
        return (raw_start, raw_end), (byte_start, byte_end)


@dataclass(frozen=True)
class LexemeToken:
    """Single parsed token carrying exact original character and UTF-8 byte intervals."""

    normalized: str
    raw_slice: str
    kind: TokenKind
    char_span: Tuple[int, int]
    utf8_byte_span: Tuple[int, int]
    numeric_value: str | None = None
    unit_hint: str | None = None


@dataclass(frozen=True)
class LexerResult:
    """Structured output of hawser query tokenization and cleaning."""

    raw_query: str
    cleaned_text: str
    tokens: Tuple[LexemeToken, ...]
    stripped_control_positions: Tuple[int, ...]
    domain_token_ratio: float
    diagnostics: Tuple[str, ...] = field(default_factory=tuple)

    @property
    def is_empty(self) -> bool:
        return len(self.tokens) == 0
