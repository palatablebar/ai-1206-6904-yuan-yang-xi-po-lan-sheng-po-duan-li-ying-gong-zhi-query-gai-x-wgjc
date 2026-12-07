"""Maritime hawser lexical analyzer with NFKC folding and exact raw offset tracking."""

from __future__ import annotations

import re
import unicodedata
from typing import Dict, List, Set, Tuple

from marine_rope_query.hawser_term_lexer.contracts import (
    CharOffsetMapping,
    LexemeToken,
    LexerResult,
    TokenKind,
)


class HawserTermLexerService:
    """Tokenize mixed-language imperial/metric mooring queries with exact offset recovery."""

    ZERO_WIDTH_CHARS: Set[str] = {
        "\u200b",  # ZERO WIDTH SPACE
        "\u200c",  # ZERO WIDTH NON-JOINER
        "\u200d",  # ZERO WIDTH JOINER
        "\ufeff",  # ZERO WIDTH NO-BREAK SPACE / BOM
        "\u2060",  # WORD JOINER
        "\u00ad",  # SOFT HYPHEN
        "\u180e",  # MONGOLIAN VOWEL SEPARATOR
    }

    LOAD_PATTERN = re.compile(
        r"^(?P<num>\d+(?:[.,]\d+)?)\s*(?P<unit>kn|tf|mt|lt|st|tonnes?|tons?|kgf|吨力|公吨|英吨|短吨|千牛)$",
        re.IGNORECASE,
    )
    DIAMETER_PATTERN = re.compile(
        r"^(?P<num>(?:\d+-)?\d+/\d+|\d+(?:\.\d+)?)\s*(?P<unit>mm|cm|in|inch|inches|circ|英寸|毫米|\"|″)$",
        re.IGNORECASE,
    )
    STRAND_PATTERN = re.compile(
        r"^(?P<num>8|12|3|4|6)\s*(?:-?\s*strand|股|strands?)$",
        re.IGNORECASE,
    )
    TOKEN_SCAN_PATTERN = re.compile(
        r"(?:\d+-\d+/\d+|\d+(?:\.\d+)?)\s*(?:kn|tf|mt|lt|st|tonnes?|tons?|kgf|mm|cm|inch(?:es)?|in|circ|\"|″|吨力|公吨|英吨|短吨|千牛|英寸|毫米)"
        r"|(?:8|12|3|4|6)\s*(?:-?\s*strand(?:s)?|股)"
        r"|[A-Za-z0-9][A-Za-z0-9_\-/\.#]*"
        r"|[\u4e00-\u9fff]+",
        re.IGNORECASE,
    )

    FIBER_KEYWORDS: Set[str] = {
        "hmpe", "uhmwpe", "dyneema", "sk78", "sk75", "sk99", "spectra", "迪尼玛", "大力马",
        "aramid", "kevlar", "twaron", "technora", "芳纶",
        "nylon", "pa6", "pa66", "polyamide", "锦纶", "尼龙",
        "pet", "polyester", "dacron", "涤纶", "聚酯",
        "pp", "polypropylene", "丙纶", "聚丙烯", "polyolefin", "混编",
    }

    SHEATH_KEYWORDS: Set[str] = {
        "sheath", "jacket", "sleeve", "chafe", "护套", "耐磨套", "防磨套",
        "ptfe", "pu", "polyurethane", "pvc", "cryo", "arctic", "polar", "极地", "低温",
        "sh_uhmwpe_cryo", "sh_ptfe_arctic", "sh_pu_lowtemp", "sh_pa_std", "sh_pvc_economy",
    }

    DUTY_KEYWORDS: Set[str] = {
        "mooring", "hawser", "tail", "surge", "breast", "spring", "headline", "stern",
        "系泊", "缆绳", "尾缆", "浪涌", "首缆", "倒缆", "横缆", "mbl", "破断力", "breakload",
        "dnv", "abs", "lr", "ccs", "ocimf", "meg4",
    }

    def clean_with_mapping(self, raw_query: str) -> Tuple[CharOffsetMapping, Tuple[int, ...]]:
        """Normalize text via NFKC while preserving exact raw character and UTF-8 byte offsets."""
        norm_chars: List[str] = []
        raw_indices: List[int] = []
        byte_starts: List[int] = []
        byte_ends: List[int] = []
        stripped_positions: List[int] = []
        folded_count = 0

        running_byte = 0
        for idx, ch in enumerate(raw_query):
            ch_bytes = len(ch.encode("utf-8"))
            b_start = running_byte
            b_end = running_byte + ch_bytes
            running_byte = b_end

            if ch in self.ZERO_WIDTH_CHARS or unicodedata.category(ch) == "Cf":
                stripped_positions.append(idx)
                continue

            # Expand NFKC safely while tying every produced char back to its source raw index.
            folded = unicodedata.normalize("NFKC", ch)
            if folded != ch:
                folded_count += 1
            for sub in folded:
                if sub in self.ZERO_WIDTH_CHARS or unicodedata.category(sub) == "Cf":
                    continue
                norm_chars.append(sub)
                raw_indices.append(idx)
                byte_starts.append(b_start)
                byte_ends.append(b_end)

        mapping = CharOffsetMapping(
            normalized_text="".join(norm_chars),
            raw_char_indices=tuple(raw_indices),
            raw_utf8_byte_starts=tuple(byte_starts),
            raw_utf8_byte_ends=tuple(byte_ends),
            stripped_control_count=len(stripped_positions),
            fullwidth_folded_count=folded_count,
        )
        return mapping, tuple(stripped_positions)

    def _classify_token(self, text: str) -> Tuple[TokenKind, str | None, str | None]:
        compact = re.sub(r"\s+", "", text)
        m_load = self.LOAD_PATTERN.match(compact)
        if m_load:
            return TokenKind.LOAD_QUANTITY, m_load.group("num"), m_load.group("unit").lower()

        m_diam = self.DIAMETER_PATTERN.match(compact)
        if m_diam:
            unit = m_diam.group("unit").lower()
            if unit in {'"', "″"}:
                unit = "inch"
            return TokenKind.DIAMETER_QUANTITY, m_diam.group("num"), unit

        m_strand = self.STRAND_PATTERN.match(compact)
        if m_strand:
            return TokenKind.STRAND_SPEC, m_strand.group("num"), "strand"

        lower = text.lower()
        if lower in self.FIBER_KEYWORDS or any(k in lower for k in ("dyneema", "hmpe", "uhmwpe", "迪尼玛", "大力马", "芳纶", "锦纶", "涤纶", "丙纶")):
            return TokenKind.FIBER_TERM, None, None
        if lower in self.SHEATH_KEYWORDS or lower.startswith("sh_"):
            return TokenKind.SHEATH_TERM, None, None
        if lower in self.DUTY_KEYWORDS:
            return TokenKind.DUTY_MODIFIER, None, None
        return TokenKind.GENERAL_TERM, None, None

    def tokenize(self, raw_query: str) -> LexerResult:
        """Scan query string into typed maritime tokens with verified original offsets."""
        if not isinstance(raw_query, str):
            raw_query = str(raw_query)

        mapping, stripped_positions = self.clean_with_mapping(raw_query)
        cleaned = mapping.normalized_text
        diagnostics: List[str] = []

        if not cleaned.strip():
            diagnostics.append("EMPTY_OR_CONTROL_ONLY")
            return LexerResult(
                raw_query=raw_query,
                cleaned_text="",
                tokens=(),
                stripped_control_positions=stripped_positions,
                domain_token_ratio=0.0,
                diagnostics=tuple(diagnostics),
            )

        tokens: List[LexemeToken] = []
        domain_count = 0
        for match in self.TOKEN_SCAN_PATTERN.finditer(cleaned):
            span_text = match.group(0).strip()
            if not span_text:
                continue
            start, end = match.span()
            char_span, byte_span = mapping.slice_raw_range(raw_query, start, end)
            raw_slice = raw_query[char_span[0]:char_span[1]]
            kind, num_val, unit_hint = self._classify_token(span_text)
            if kind != TokenKind.GENERAL_TERM:
                domain_count += 1
            tokens.append(
                LexemeToken(
                    normalized=span_text,
                    raw_slice=raw_slice,
                    kind=kind,
                    char_span=char_span,
                    utf8_byte_span=byte_span,
                    numeric_value=num_val,
                    unit_hint=unit_hint,
                )
            )

        if stripped_positions:
            diagnostics.append(f"STRIPPED_CONTROL_CHARS:{len(stripped_positions)}")
        if mapping.fullwidth_folded_count:
            diagnostics.append(f"FOLDED_WIDTH_CHARS:{mapping.fullwidth_folded_count}")

        ratio = domain_count / len(tokens) if tokens else 0.0
        if not tokens:
            diagnostics.append("EMPTY_OR_CONTROL_ONLY")

        return LexerResult(
            raw_query=raw_query,
            cleaned_text=" ".join(t.normalized for t in tokens),
            tokens=tuple(tokens),
            stripped_control_positions=stripped_positions,
            domain_token_ratio=round(ratio, 4),
            diagnostics=tuple(diagnostics),
        )
