"""Per-run ledger of the historical references the agent actually retrieved (Session 12).

One `ReferenceLedger` lives for ONE agent run (no persistence, no sharing between runs). It is the only source of the
hours used by `calculate_estimate`: the amounts written by the model are only compared against it and never used.
That a reference is in the ledger proves it was retrieved in this run; it does NOT prove it is semantically relevant
to the component.

Historical identity: chunks that represent the same historical component (same budget and same component label) are
one reference. The first one retrieved is canonical; later duplicates are not registered, so they cannot add weight,
and citing one of them is rejected with a pointer to the canonical id.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field

from app.generation.agentic.estimate_calculator import normalize_name


@dataclass(frozen=True)
class ReferenceHit:
    """A retrieved reference, as handed over by a searcher adapter (already free of RAG types)."""

    source_id: int
    hours: float | None
    budget_id: str | None = None
    document_id: int | None = None
    sector: str = "unknown"
    project_year: int = 0
    distance: float = 0.0
    has_vector_distance: bool = True
    relevance_score: float | None = None
    content: str = ""
    # Label of the historical component inside the chunk ("Component: <label>"), when it has one.
    component_label: str | None = None


@dataclass(frozen=True)
class LedgerEntry:
    source_id: int
    hours: float  # canonical: finite and > 0
    budget_id: str | None
    document_id: int | None
    sector: str
    project_year: int
    distance: float
    relevance_score: float | None
    content: str
    component_label: str | None
    first_call: int


@dataclass(frozen=True)
class RegistrationSummary:
    registered: int = 0
    already_known: int = 0
    excluded_without_usable_hours: int = 0
    duplicate_historical_component: int = 0


@dataclass(frozen=True)
class LedgerIssue:
    code: str
    message: str


def usable_hours(value: float | None) -> bool:
    return (
        value is not None
        and not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(value)
        and value > 0
    )


@dataclass
class ReferenceLedger:
    _entries: dict[int, LedgerEntry] = field(default_factory=dict)
    _origins: dict[int, set[str]] = field(default_factory=dict)
    _historical: dict[tuple[str, str], int] = field(default_factory=dict)
    _aliases: dict[int, int] = field(default_factory=dict)

    def __contains__(self, source_id: object) -> bool:
        return source_id in self._entries

    def __len__(self) -> int:
        return len(self._entries)

    def get(self, source_id: int) -> LedgerEntry | None:
        return self._entries.get(source_id)

    def canonical_id(self, source_id: int) -> int | None:
        """The registered id for a chunk: itself, or the earlier chunk of the same historical component."""
        if source_id in self._entries:
            return source_id
        return self._aliases.get(source_id)

    def entries(self) -> list[LedgerEntry]:
        return list(self._entries.values())

    def origins(self, source_id: int) -> frozenset[str]:
        return frozenset(self._origins.get(source_id, ()))

    def register(
        self, component_name: str | None, call_index: int, hits: Sequence[ReferenceHit]
    ) -> RegistrationSummary:
        """Record what a search returned. `component_name=None` is an exploratory search: nothing becomes citable."""
        origin = normalize_name(component_name) if component_name else None
        registered = known = excluded = duplicates = 0
        for hit in hits:
            if not usable_hours(hit.hours):
                excluded += 1
                continue
            if hit.source_id in self._entries:
                known += 1
                canonical = hit.source_id
            else:
                key = self._historical_key(hit)
                canonical = self._historical.get(key) if key else None
                if canonical is not None:
                    self._aliases[hit.source_id] = canonical
                    duplicates += 1
                else:
                    self._entries[hit.source_id] = LedgerEntry(
                        source_id=hit.source_id,
                        hours=float(hit.hours),
                        budget_id=hit.budget_id,
                        document_id=hit.document_id,
                        sector=hit.sector,
                        project_year=hit.project_year,
                        distance=hit.distance,
                        relevance_score=hit.relevance_score,
                        content=hit.content,
                        component_label=hit.component_label,
                        first_call=call_index,
                    )
                    if key:
                        self._historical[key] = hit.source_id
                    registered += 1
                    canonical = hit.source_id
            if origin:
                self._origins.setdefault(canonical, set()).add(origin)
        return RegistrationSummary(registered, known, excluded, duplicates)

    @staticmethod
    def _historical_key(hit: ReferenceHit) -> tuple[str, str] | None:
        if hit.budget_id and hit.component_label and normalize_name(hit.component_label):
            return hit.budget_id, normalize_name(hit.component_label)
        return None

    def verify_component(
        self, name: str, reference_amounts: Sequence[object], source_ids: Sequence[object]
    ) -> list[LedgerIssue]:
        """Rules of one component against this run's evidence. An empty list means it can be calculated."""
        issues: list[LedgerIssue] = []
        label = f"component '{name}'"
        if len(reference_amounts) != len(source_ids):
            return [
                LedgerIssue(
                    "length_mismatch",
                    f"{label}: reference_amounts and source_ids must have the same length "
                    f"({len(reference_amounts)} vs {len(source_ids)}).",
                )
            ]
        seen: set[int] = set()
        for amount, source_id in zip(reference_amounts, source_ids, strict=True):
            if isinstance(source_id, bool) or not isinstance(source_id, int):
                issues.append(LedgerIssue("invalid_source_id", f"{label}: source_ids must be integers."))
                continue
            if (
                isinstance(amount, bool)
                or not isinstance(amount, (int, float))
                or not math.isfinite(amount)
                or amount <= 0
            ):
                issues.append(
                    LedgerIssue(
                        "invalid_amount", f"{label}: source {source_id} has an amount that is not a finite number > 0."
                    )
                )
                continue
            if source_id in seen:
                issues.append(LedgerIssue("duplicate_source", f"{label}: source {source_id} is listed more than once."))
                continue
            seen.add(source_id)
            entry = self._entries.get(source_id)
            if entry is None:
                canonical = self._aliases.get(source_id)
                if canonical is not None:
                    issues.append(
                        LedgerIssue(
                            "duplicate_historical_component",
                            f"{label}: source {source_id} is the same historical component as source {canonical}; "
                            f"cite {canonical} only.",
                        )
                    )
                else:
                    issues.append(
                        LedgerIssue(
                            "unknown_source",
                            f"{label}: source {source_id} was not retrieved in this run. Use only ids returned by "
                            "search_budgets.",
                        )
                    )
                continue
            if not math.isclose(float(amount), entry.hours, rel_tol=1e-9, abs_tol=1e-6):
                issues.append(
                    LedgerIssue(
                        "amount_not_verified",
                        f"{label}: the amount for source {source_id} does not match the retrieved hours "
                        f"({entry.hours:g}). Copy the hours exactly as returned.",
                    )
                )
            if normalize_name(name) not in self._origins.get(source_id, ()):
                issues.append(
                    LedgerIssue(
                        "not_associated_with_component",
                        f"{label}: source {source_id} was not retrieved by a search for this component.",
                    )
                )
        return issues

    def verify_request(self, components: Sequence[tuple[str, Sequence[object], Sequence[object]]]) -> list[LedgerIssue]:
        """All components together: unique names, per-component rules and no source shared between components."""
        issues: list[LedgerIssue] = []
        names: set[str] = set()
        owner: dict[int, str] = {}
        for name, amounts, ids in components:
            key = normalize_name(name)
            if not key:
                issues.append(LedgerIssue("invalid_name", "component names must not be blank."))
                continue
            if key in names:
                issues.append(LedgerIssue("duplicate_component", f"component '{name}' appears more than once."))
                continue
            names.add(key)
            issues.extend(self.verify_component(name, amounts, ids))
            for source_id in ids:
                if isinstance(source_id, int) and not isinstance(source_id, bool):
                    if source_id in owner and owner[source_id] != key:
                        issues.append(
                            LedgerIssue(
                                "double_counting",
                                f"source {source_id} is cited by '{owner[source_id]}' and '{name}'; a reference "
                                "can support only one component.",
                            )
                        )
                    owner.setdefault(source_id, key)
        return issues
