"""Deterministic projection of an assembled estimate into the public `EstimationResult` (Session 12).

Three different magnitudes, never mixed:

* effort: hours (and engineer-days) that come from the references, with the 15% contingency already applied ONCE by the
  calculator. Nothing here applies it again.
* cost: `hours x PROJECTION_HOURLY_RATE_EUR`.
* nominal duration: `hours / (PROJECTION_FTE x PROJECTION_HOURS_PER_WEEK_PER_FTE)`. It is a nominal capacity figure, not
  a calendar or a staffing plan.

The three parameters come from `Settings` (academic-environment values, not verified commercial rates); nothing is
hardcoded and a missing one is a configuration error. Arithmetic is `Decimal` with ROUND_HALF_UP: cost to cents,
weeks to
one decimal (never below 0.1, because a phase must last more than zero); the totals are the sums of the rounded phases,
which is what the existing business rule checks.

An incomplete estimate (any unbudgeted component) or an insufficient one is projected with the existing abstention
(`Out of scope:` prefix, confidence below 30, placeholder phase). `EstimationResult` cannot express a partial estimate
safely (the clients show `total_cost_eur` as the cost of the whole project), so a known subtotal is only mentioned in
the
summary, labelled as a subtotal. No public field is added.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from app.config import Settings
from app.domain.agent_estimate import AssembledEstimate
from app.domain.schemas import EstimationResult
from app.domain.schemas.project_estimation import OUT_OF_SCOPE_PREFIX, Phase
from app.domain.validation import apply_out_of_scope_filter, validate_result
from app.generation.rag.quality.hallucination import HOURS_PER_DAY
from app.generation.rag.schemas import Estimate

SUMMARY_MAX_CHARS = 2000
CONFIDENCE_PCT = {"high": 85, "medium": 65, "low": 40}
ABSTENTION_CONFIDENCE_PCT = 10
_CENTS = Decimal("0.01")
_TENTH = Decimal("0.1")


class ProjectionConfigurationError(Exception):
    """A projection parameter is missing. Sanitized."""


@dataclass(frozen=True)
class ProjectionParameters:
    hourly_rate_eur: Decimal
    fte: Decimal
    hours_per_week_per_fte: Decimal

    @classmethod
    def from_settings(cls, settings: Settings) -> ProjectionParameters:
        values = {
            "PROJECTION_HOURLY_RATE_EUR": settings.projection_hourly_rate_eur,
            "PROJECTION_FTE": settings.projection_fte,
            "PROJECTION_HOURS_PER_WEEK_PER_FTE": settings.projection_hours_per_week_per_fte,
        }
        missing = [name for name, value in values.items() if value is None]
        if missing:
            raise ProjectionConfigurationError(f"missing projection parameters: {', '.join(missing)}")
        return cls(*(Decimal(str(v)) for v in values.values()))

    @property
    def weekly_capacity_hours(self) -> Decimal:
        return self.fte * self.hours_per_week_per_fte


def _fmt(value: Decimal) -> str:
    text = format(value.normalize(), "f")
    return text


def _hours(value: float) -> str:
    return f"{value:.1f}".rstrip("0").rstrip(".") if value != int(value) else str(int(value))


def project(
    assembled: AssembledEstimate, params: ProjectionParameters, *, estimate: Estimate | None = None
) -> EstimationResult:
    """`estimate` overrides the assembled one, e.g. with the confidence the quality gate lowered."""
    final = estimate if estimate is not None else assembled.estimate
    if assembled.status != "complete":
        return _abstention(assembled)

    phases: list[Phase] = []
    total_cost = Decimal(0)
    total_weeks = Decimal(0)
    total_hours = Decimal(0)
    for component in assembled.components:
        hours = Decimal(str(component.estimated_hours))
        cost = (hours * params.hourly_rate_eur).quantize(_CENTS, rounding=ROUND_HALF_UP)
        weeks = max((hours / params.weekly_capacity_hours).quantize(_TENTH, rounding=ROUND_HALF_UP), _TENTH)
        phases.append(
            Phase(
                name=component.name,
                description=component.description,
                duration_weeks=float(weeks),
                cost_eur=float(cost),
            )
        )
        total_cost += cost
        total_weeks += weeks
        total_hours += hours
    refs = sorted({i for c in assembled.components for i in c.source_ids})
    shown = ", ".join(str(i) for i in refs[:20]) + (f" (+{len(refs) - 20} more)" if len(refs) > 20 else "")
    summary = (
        f"Estimación orientativa de {len(phases)} componentes a partir de {len(refs)} referencias históricas del "
        "corpus "
        f"(mediana de las horas de cada componente más un 15 % de contingencia, aplicado una sola vez). "
        f"Esfuerzo total: {_fmt(total_hours)} h. Supuestos de proyección del entorno académico, "
        "no tarifas comerciales: "
        f"{_fmt(params.hourly_rate_eur)} EUR/h, {_fmt(params.fte)} FTE y "
        f"{_fmt(params.hours_per_week_per_fte)} h/semana "
        f"por FTE; la duración es nominal (horas entre capacidad semanal), no un calendario. Referencias: {shown}."
    )
    result = EstimationResult(
        summary=summary[:SUMMARY_MAX_CHARS],
        confidence_pct=CONFIDENCE_PCT[final.confidence],
        phases=phases,
        total_duration_weeks=float(total_weeks),
        total_cost_eur=float(total_cost),
    )
    return validate_result(apply_out_of_scope_filter(result))


def _abstain(body: str) -> EstimationResult:
    result = EstimationResult(
        summary=f"{OUT_OF_SCOPE_PREFIX} {body}"[:SUMMARY_MAX_CHARS],
        confidence_pct=ABSTENTION_CONFIDENCE_PCT,
        phases=[Phase(name="placeholder", duration_weeks=1, cost_eur=0)],
        total_duration_weeks=1,
        total_cost_eur=0,
    )
    return validate_result(apply_out_of_scope_filter(result))


def no_scope_abstention() -> EstimationResult:
    """The existing abstention for a request whose transcript has no estimable scope (nothing was estimated)."""
    return _abstain(
        "the description does not contain an estimable scope, so nothing was estimated. "
        "This is not an estimate of zero effort and no cost or duration is implied."
    )


def project_native(estimate: Estimate, params: ProjectionParameters) -> EstimationResult:
    """Projection of the RAG strategy's native `Estimate` (engineer-days per grounded task) into `EstimationResult`.

    One phase per module. Hours are the grounded task days x `HOURS_PER_DAY`; the confidence is the one the S11 quality
    gate left on the estimate (this function never restores anything). An insufficient estimate, or one with any
    ungrounded task or module without grounded days, is an abstention: `EstimationResult` cannot express a partial
    estimate safely and an ungrounded line is unknown effort, never zero cost.
    """
    if estimate.confidence == "insufficient" or not estimate.modules:
        return _abstain(
            "the retrieved history does not support an estimate. No effort, cost or duration is implied "
            "(unknown is not zero)."
        )
    pending = [
        f"{module.name}: {task.name}" for module in estimate.modules for task in module.tasks if not task.grounded
    ] + [module.name for module in estimate.modules if not module.tasks]
    if pending:
        shown = "; ".join(pending[:5]) + (f" (+{len(pending) - 5} more)" if len(pending) > 5 else "")
        return _abstain(
            f"estimación incompleta: sin respaldo histórico para {shown}. Su esfuerzo es desconocido (no es cero) y "
            "no está estimado."
        )
    day_hours = Decimal(str(HOURS_PER_DAY))
    phases: list[Phase] = []
    total_cost = total_weeks = total_hours = Decimal(0)
    for module in estimate.modules:
        hours = sum((Decimal(str(task.engineer_days)) * day_hours for task in module.tasks), Decimal(0))
        cost = (hours * params.hourly_rate_eur).quantize(_CENTS, rounding=ROUND_HALF_UP)
        weeks = max((hours / params.weekly_capacity_hours).quantize(_TENTH, rounding=ROUND_HALF_UP), _TENTH)
        phases.append(
            Phase(
                name=module.name[:120],
                description=(module.description or "")[:1000],
                duration_weeks=float(weeks),
                cost_eur=float(cost),
            )
        )
        total_cost += cost
        total_weeks += weeks
        total_hours += hours
    refs = sorted({s.chunk_id for m in estimate.modules for t in m.tasks for s in t.sources})
    shown_refs = ", ".join(str(i) for i in refs[:20]) + (f" (+{len(refs) - 20} more)" if len(refs) > 20 else "")
    summary = (
        f"Estimación orientativa de {len(phases)} módulos a partir de {len(refs)} referencias históricas citadas. "
        f"Esfuerzo total: {_fmt(total_hours)} h. Supuestos de proyección del entorno académico, no tarifas "
        f"comerciales: {_fmt(params.hourly_rate_eur)} EUR/h, {_fmt(params.fte)} FTE y "
        f"{_fmt(params.hours_per_week_per_fte)} h/semana por FTE; la duración es nominal (horas entre capacidad "
        f"semanal), no un calendario. Referencias: {shown_refs}."
    )
    result = EstimationResult(
        summary=summary[:SUMMARY_MAX_CHARS],
        confidence_pct=CONFIDENCE_PCT[estimate.confidence],
        phases=phases,
        total_duration_weeks=float(total_weeks),
        total_cost_eur=float(total_cost),
    )
    return validate_result(apply_out_of_scope_filter(result))


def _abstention(assembled: AssembledEstimate) -> EstimationResult:
    pending = [c.name for c in assembled.components if c.unbudgeted]
    budgeted = [c for c in assembled.components if not c.unbudgeted]
    if assembled.status == "insufficient" or not budgeted:
        body = (
            f"no hay referencias históricas utilizables para ningún componente ({', '.join(pending)}). "
            "Su esfuerzo es desconocido (no es cero) y no está estimado."
        )
    else:
        subtotal = sum(c.estimated_hours or 0 for c in budgeted)
        body = (
            f"estimación incompleta: sin referencias históricas utilizables para {', '.join(pending)}. Su esfuerzo es "
            "desconocido (no es cero) y no está estimado. Subtotal conocido de referencia, "
            "NO es el total del proyecto: "
            f"{_hours(subtotal)} h en {len(budgeted)} de {len(assembled.components)} componentes."
        )
    return _abstain(body)
