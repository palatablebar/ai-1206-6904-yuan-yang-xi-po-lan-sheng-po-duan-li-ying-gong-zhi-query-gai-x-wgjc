"""Polar brittle-fracture gate and strict half-open [start, end) UTC certificate validator."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Dict, Iterable, List, Set, Tuple

from marine_rope_query.cryo_sheath_gate.contracts import (
    ClassCertificate,
    CryoGateDecision,
    SheathBlockItem,
    SheathSpec,
)
from marine_rope_query.fiber_alias_tree.contracts import RewriteBranch, RewriteTreeResult


class CryoSheathGateService:
    """Enforce polar sheath glass-transition rules and UTC certificate validity windows."""

    POLAR_SEA_AREAS: Set[str] = {
        "ARCTIC",
        "NORTHERN_SEA_ROUTE",
        "ANTARCTIC",
        "BALTIC_ICE",
        "BERING_WINTER",
        "KARA_SEA",
    }

    def __init__(
        self,
        sheaths: Dict[str, SheathSpec],
        certificates: Iterable[ClassCertificate],
        config_hash: str,
        polar_threshold_c: float = -20.0,
    ) -> None:
        self._sheaths: Dict[str, SheathSpec] = dict(sheaths)
        self._certificates: Tuple[ClassCertificate, ...] = tuple(certificates)
        self._config_hash = config_hash
        self._polar_threshold_c = polar_threshold_c
        self._decision_cache: Dict[Tuple[str, str, float, str], CryoGateDecision] = {}

    @property
    def config_hash(self) -> str:
        return self._config_hash

    def reload_policy(
        self,
        sheaths: Dict[str, SheathSpec],
        certificates: Iterable[ClassCertificate],
        new_config_hash: str,
    ) -> int:
        """Update sheath/certificate catalog upon edition publish and purge stale cache."""
        self._sheaths = dict(sheaths)
        self._certificates = tuple(certificates)
        return self.invalidate_cache(new_config_hash)

    def invalidate_cache(self, new_config_hash: str) -> int:
        """Evict cached cryogenic gate decisions tied to previous config hashes."""
        evicted = len(self._decision_cache)
        self._decision_cache.clear()
        self._config_hash = new_config_hash
        return evicted

    @staticmethod
    def parse_utc_timestamp(ts_str: str) -> datetime:
        """Parse ISO-8601 timestamp (Z or offset) into timezone-aware UTC datetime."""
        normalized = ts_str.strip()
        if normalized.endswith("Z") or normalized.endswith("z"):
            normalized = normalized[:-1] + "+00:00"
        dt = datetime.fromisoformat(normalized)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)

    def detect_certificate_overlaps(self) -> Tuple[str, ...]:
        """Detect overlapping half-open [start, end) intervals for identical (sheath, society)."""
        grouped: Dict[Tuple[str, str], List[Tuple[datetime, datetime, str]]] = {}
        for cert in self._certificates:
            start = self.parse_utc_timestamp(cert.valid_from_utc)
            end = self.parse_utc_timestamp(cert.valid_until_utc)
            grouped.setdefault((cert.sheath_code, cert.society), []).append((start, end, cert.cert_id))

        conflicts: List[str] = []
        for (sheath_code, society), windows in sorted(grouped.items()):
            windows.sort(key=lambda item: (item[0], item[1]))
            for idx in range(len(windows) - 1):
                s1, e1, id1 = windows[idx]
                s2, e2, id2 = windows[idx + 1]
                # Half-open intervals [s1, e1) and [s2, e2) overlap iff max(s1, s2) < min(e1, e2).
                if max(s1, s2) < min(e1, e2):
                    conflicts.append(f"{sheath_code}:{society}:{id1}<->{id2}")
        return tuple(conflicts)

    def _active_certs_for_sheath(
        self,
        sheath_code: str,
        query_dt: datetime,
    ) -> Tuple[List[ClassCertificate], bool]:
        matching: List[ClassCertificate] = []
        saw_any_cert = False
        for cert in self._certificates:
            if cert.sheath_code != sheath_code:
                continue
            saw_any_cert = True
            start = self.parse_utc_timestamp(cert.valid_from_utc)
            end = self.parse_utc_timestamp(cert.valid_until_utc)
            if start <= query_dt < end:
                matching.append(cert)
        return matching, saw_any_cert

    def evaluate(
        self,
        rewrite_tree: RewriteTreeResult,
        sea_area: str,
        ambient_temp_c: float,
        query_utc: str,
    ) -> CryoGateDecision:
        """Filter rewrite branches through cryogenic safety and UTC certificate gates."""
        query_dt = self.parse_utc_timestamp(query_utc)
        norm_utc = query_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        area_upper = sea_area.strip().upper() or "NORTH_ATLANTIC"
        cache_key = (
            f"{rewrite_tree.root_term}:{','.join(b.target_term for b in rewrite_tree.branches)}",
            area_upper,
            float(ambient_temp_c),
            norm_utc,
        )
        cached = self._decision_cache.get(cache_key)
        if cached is not None and cached.config_hash == self._config_hash:
            return CryoGateDecision(
                sea_area=cached.sea_area,
                ambient_temp_c=cached.ambient_temp_c,
                query_utc=cached.query_utc,
                polar_regime=cached.polar_regime,
                config_hash=cached.config_hash,
                approved_branches=cached.approved_branches,
                blocked_items=cached.blocked_items,
                overlap_conflicts=cached.overlap_conflicts,
                cache_hit=True,
            )

        polar_regime = (ambient_temp_c <= self._polar_threshold_c) or (area_upper in self.POLAR_SEA_AREAS)
        overlaps = self.detect_certificate_overlaps()
        overlap_sheaths = {entry.split(":", 1)[0] for entry in overlaps}

        approved: List[RewriteBranch] = []
        blocked: List[SheathBlockItem] = []

        for branch in rewrite_tree.branches:
            sheath = self._sheaths.get(branch.sheath_code)
            if sheath is None:
                blocked.append(
                    SheathBlockItem(
                        target_term=branch.target_term,
                        sheath_code=branch.sheath_code,
                        reason_code="UNKNOWN_SHEATH_SPEC",
                        detail=f"Sheath {branch.sheath_code} missing from active catalog",
                        query_utc=norm_utc,
                    )
                )
                continue

            if branch.sheath_code in overlap_sheaths:
                blocked.append(
                    SheathBlockItem(
                        target_term=branch.target_term,
                        sheath_code=branch.sheath_code,
                        reason_code="CERT_WINDOW_OVERLAP",
                        detail=f"Overlapping class certificate intervals detected for {branch.sheath_code}",
                        query_utc=norm_utc,
                    )
                )
                continue

            if ambient_temp_c < sheath.min_operating_temp_c:
                blocked.append(
                    SheathBlockItem(
                        target_term=branch.target_term,
                        sheath_code=branch.sheath_code,
                        reason_code="CRYO_GLASS_TRANSITION",
                        detail=f"Ambient {ambient_temp_c:.1f}C below sheath floor {sheath.min_operating_temp_c:.1f}C",
                        query_utc=norm_utc,
                    )
                )
                continue

            if polar_regime and not sheath.polar_rated:
                blocked.append(
                    SheathBlockItem(
                        target_term=branch.target_term,
                        sheath_code=branch.sheath_code,
                        reason_code="SHEATH_NOT_POLAR_RATED",
                        detail=f"Sheath {branch.sheath_code} prohibited in polar regime ({area_upper})",
                        query_utc=norm_utc,
                    )
                )
                continue

            active_certs, saw_cert = self._active_certs_for_sheath(branch.sheath_code, query_dt)
            if saw_cert and not active_certs:
                blocked.append(
                    SheathBlockItem(
                        target_term=branch.target_term,
                        sheath_code=branch.sheath_code,
                        reason_code="CERT_EXPIRED_AT_BOUNDARY",
                        detail=f"No active certificate at {norm_utc} under [start, end) window",
                        query_utc=norm_utc,
                    )
                )
                continue

            if active_certs and all(ambient_temp_c < c.min_temp_c for c in active_certs):
                blocked.append(
                    SheathBlockItem(
                        target_term=branch.target_term,
                        sheath_code=branch.sheath_code,
                        reason_code="CRYO_CERT_TEMP_EXCEEDED",
                        detail=f"Ambient {ambient_temp_c:.1f}C below certified limit",
                        query_utc=norm_utc,
                    )
                )
                continue

            approved.append(branch)

        decision = CryoGateDecision(
            sea_area=area_upper,
            ambient_temp_c=float(ambient_temp_c),
            query_utc=norm_utc,
            polar_regime=polar_regime,
            config_hash=self._config_hash,
            approved_branches=tuple(approved),
            blocked_items=tuple(blocked),
            overlap_conflicts=overlaps,
            cache_hit=False,
        )
        self._decision_cache[cache_key] = decision
        return decision
