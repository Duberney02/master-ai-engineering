"""Deterministic estimate calculator (Session 12).

Pure Python: no LLM, clock or randomness. Policy (approved design):

* The central value of a component is the MEDIAN of its valid historical hours (engineer-hours).
* A fixed contingency of 15 % is applied ONCE per component, to that median, and nowhere else: the total is the plain
  sum of the already-rounded component values.
* Rounding: Decimal arithmetic, one decimal place, ROUND_HALF_UP (so 1045 * 1.15 = 1201.75 gives 1201.8 and never
  depends on float representation). Money, days and weeks are NOT computed here (projection belongs to a later group).
* A component without references is `unbudgeted`: its hours are UNKNOWN (None), never 0, and it is not added to the
  total. The total of the budgeted components is a KNOWN SUBTOTAL; it is the estimate of the whole project only when
  every requested component is budgeted (`complete=True`).
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

CONTINGENCY_FACTOR = Decimal("0.15")
_ONE_PLACE = Decimal("0.1")


class CalculationError(ValueError):
    """The calculator received invalid input (negative, zero, non-finite, duplicated or blank names)."""


@dataclass(frozen=True)
class CalculationComponent:
    name: str
    reference_hours: tuple[float, ...] = ()
    source_ids: tuple[int, ...] = ()


@dataclass(frozen=True)
class ComponentEstimate:
    name: str
    reference_count: int
    unbudgeted: bool
    median_hours: float | None
    estimated_hours: float | None
    source_ids: tuple[int, ...]
    # Median x 1.15 BEFORE rounding (None when unbudgeted). Internal: later conversions stay below the exact value.
    exact_hours: Decimal | None = None


@dataclass(frozen=True)
class CalculationResult:
    components: tuple[ComponentEstimate, ...]
    # Sum of the budgeted components only; None when no component is budgeted (never 0).
    known_subtotal_hours: float | None
    complete: bool
    unbudgeted_components: tuple[str, ...]
    contingency_factor: float

    def to_dict(self) -> dict:
        return {
            "components": [
                {
                    "name": c.name,
                    "reference_count": c.reference_count,
                    "unbudgeted": c.unbudgeted,
                    "median_hours": c.median_hours,
                    "estimated_hours": c.estimated_hours,
                    "source_ids": list(c.source_ids),
                }
                for c in self.components
            ],
            "total_hours": self.known_subtotal_hours,
            "complete": self.complete,
            "unbudgeted_components": list(self.unbudgeted_components),
            "contingency_factor": self.contingency_factor,
            "summary": summarize(self),
        }


def normalize_name(name: str) -> str:
    return " ".join(name.split()).casefold()


def _decimal(value: float) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise CalculationError("reference hours must be finite numbers greater than 0")
    return Decimal(str(value))


def _round(value: Decimal) -> float:
    return float(value.quantize(_ONE_PLACE, rounding=ROUND_HALF_UP))


def calculate(components: Sequence[CalculationComponent]) -> CalculationResult:
    """Estimate every requested component, in the order received; none is dropped."""
    seen: set[str] = set()
    estimates: list[ComponentEstimate] = []
    subtotal = Decimal(0)
    budgeted = 0
    for component in components:
        key = normalize_name(component.name)
        if not key:
            raise CalculationError("component names must not be blank")
        if key in seen:
            raise CalculationError("component names must be unique")
        seen.add(key)
        values = [_decimal(hours) for hours in component.reference_hours]
        if not values:
            estimates.append(ComponentEstimate(component.name, 0, True, None, None, ()))
            continue
        median = statistics.median(sorted(values))
        estimated = (median * (1 + CONTINGENCY_FACTOR)).quantize(_ONE_PLACE, rounding=ROUND_HALF_UP)
        subtotal += estimated
        budgeted += 1
        estimates.append(
            ComponentEstimate(
                name=component.name,
                reference_count=len(values),
                unbudgeted=False,
                median_hours=_round(median),
                estimated_hours=float(estimated),
                source_ids=tuple(sorted(component.source_ids)),
                exact_hours=median * (1 + CONTINGENCY_FACTOR),
            )
        )
    unbudgeted = tuple(e.name for e in estimates if e.unbudgeted)
    return CalculationResult(
        components=tuple(estimates),
        known_subtotal_hours=float(subtotal) if budgeted else None,
        complete=bool(estimates) and not unbudgeted,
        unbudgeted_components=unbudgeted,
        contingency_factor=float(CONTINGENCY_FACTOR),
    )


def summarize(result: CalculationResult) -> str:
    total = len(result.components)
    if not total:
        return "No components were requested."
    budgeted = total - len(result.unbudgeted_components)
    if result.known_subtotal_hours is None:
        return (
            f"No component has usable historical references (0 of {total}). There is no subtotal: the effort of "
            "every component is unknown, not zero."
        )
    if result.complete:
        return (
            f"Estimate of all {total} components: {result.known_subtotal_hours:.1f} engineer-hours "
            "(median of the references plus a 15% contingency per component)."
        )
    return (
        f"KNOWN SUBTOTAL, NOT the total of the project: {result.known_subtotal_hours:.1f} engineer-hours for "
        f"{budgeted} of {total} components. Unbudgeted (effort unknown, not zero): "
        f"{', '.join(result.unbudgeted_components)}."
    )
