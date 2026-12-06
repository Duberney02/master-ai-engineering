"""Assembly and quality control of the estimate produced by the agent (Session 12).

The agent's `AgentRunResult` is evidence, not an answer. This module turns it into the existing `Estimate` contract
only when the run succeeded, the scope matches the manifest and the calculation can be reproduced from the ledger:

* The figures are RECALCULATED here, with the pure calculator, from the canonical hours of the references the model
  cited in its last calculation (never from the amounts or totals the model wrote); the recalculation must equal what
  `calculate_estimate` returned, or the assembly is refused.
* Every planned component is kept. A component the model left out, or calculated without references, is an
  unbudgeted line (`grounded=false`, no days): its effort is unknown, not zero. A reference that sits in the ledger
  is NOT used just because it exists: only the references the model cited for that component count.
* A calculation that later actions contradict (a search after it, or a failed attempt to change it) is refused.
* Citations come from real ledger evidence (literal fragments of the retrieved chunk). The model's narrative is never
  a source of figures: narrative text with figures that do not match the calculation is dropped and reported.

What this does NOT prove: that the manifest itself is a complete decomposition of the transcript (semantic
completeness stays open until real runs), nor that a cited reference is semantically relevant.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_FLOOR, Decimal
from typing import Literal

import structlog

from app.generation.agentic.agent_trace import calculation_status
from app.generation.agentic.component_manifest import ComponentManifest, ManifestComponent, ScopeReport, validate_scope
from app.generation.agentic.estimate_calculator import (
    CalculationComponent,
    CalculationResult,
    calculate,
    normalize_name,
)
from app.generation.agentic.estimation_agent import AgentRunResult
from app.generation.agentic.reference_ledger import LedgerEntry
from app.generation.rag.estimator import insufficient_estimate
from app.generation.rag.quality.hallucination import HOURS_PER_DAY, run_gate
from app.generation.rag.schemas import (
    Assumption,
    CitationReport,
    Confidence,
    Estimate,
    LineCitation,
    RetrievedChunk,
    SourceCitation,
    TaskItem,
    VerifyReport,
    WorkModule,
)
from app.generation.rag.validation import build_citation_report, check_coherence, fabricated_source_ids

logger = structlog.get_logger(__name__)

AssemblyStatus = Literal["complete", "partial", "insufficient"]
_ONE_DECIMAL = Decimal("0.1")
_HOURS_LINE = re.compile(r"^.*estimated\s+hours\D{0,5}\d+(?:[.,]\d+)?.*$", re.IGNORECASE | re.MULTILINE)
_COMPONENT_LINE = re.compile(r"^Component:.*$", re.MULTILINE)
_FIGURE = re.compile(r"\d+(?:[.,]\d+)?")
MAX_EVIDENCE_CHARS = 300
MAX_NARRATIVE_CHARS = 1000


class EstimateAssemblyError(Exception):
    """The run cannot be turned into an estimate. `code` is machine-readable; nothing here carries transcript text."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


@dataclass(frozen=True)
class AssembledComponent:
    id: str
    name: str
    description: str
    unbudgeted: bool
    reference_count: int
    source_ids: tuple[int, ...]
    estimated_hours: float | None  # median x 1.15, one decimal (from the calculator)
    engineer_days: float | None  # exact hours / HOURS_PER_DAY, floored to one decimal


@dataclass(frozen=True)
class AssembledEstimate:
    estimate: Estimate
    status: AssemblyStatus
    components: tuple[AssembledComponent, ...]
    calculation: CalculationResult
    scope: ScopeReport
    reference_chunks: tuple[RetrievedChunk, ...]
    narrative_discrepancies: tuple[str, ...]


def entry_to_chunk(entry: LedgerEntry) -> RetrievedChunk:
    """The ledger entry as the chunk the gate understands; `estimated_hours` carries the canonical hours."""
    return RetrievedChunk(
        id=entry.source_id,
        content=entry.content,
        sector=entry.sector,
        project_year=entry.project_year,
        chunk_type="budget_component",
        distance=entry.distance,
        budget_id=entry.budget_id,
        document_id=entry.document_id,
        collection="budget",
        relevance_score=entry.relevance_score,
        estimated_hours=entry.hours,
    )


def _days(exact_hours: Decimal) -> float:
    """Days floored to one decimal, so a line never claims more than the evidence supports (see the gate anchor)."""
    return float((exact_hours / Decimal(int(HOURS_PER_DAY))).quantize(_ONE_DECIMAL, rounding=ROUND_FLOOR))


def _evidence(chunk: RetrievedChunk) -> str:
    """A LITERAL fragment of the chunk: the hours line when it has one, else its component line, else its start."""
    for pattern in (_HOURS_LINE, _COMPONENT_LINE):
        match = pattern.search(chunk.content)
        if match and match.group(0).strip():
            return match.group(0).strip()[:MAX_EVIDENCE_CHARS]
    return chunk.content.strip()[:MAX_EVIDENCE_CHARS]


def _narrative_discrepancies(text: str, allowed: Sequence[float]) -> tuple[str, ...]:
    """Large or decimal figures in the narrative that match no calculated value (heuristic, for reporting only)."""
    found: list[str] = []
    for token in _FIGURE.findall(text):
        value = float(token.replace(",", "."))
        magnitude = "." in token or "," in token or len(token) >= 3
        if not magnitude or (1900 <= value <= 2100 and token.isdigit()):
            continue
        if not any(abs(value - ref) <= 0.051 for ref in allowed) and token not in found:
            found.append(token)
    return tuple(found)


def _confidence(components: Sequence[AssembledComponent]) -> Confidence:
    """Provisional, capped below `high` because relevance of the references is not verified here."""
    budgeted = [c for c in components if not c.unbudgeted]
    if not budgeted:
        return "insufficient"
    if len(budgeted) < len(components):
        return "low"
    return "medium" if all(c.reference_count >= 2 for c in budgeted) else "low"


def assemble_estimate(run: AgentRunResult, manifest: ComponentManifest) -> AssembledEstimate:
    if run.stopped_reason != "completed":
        raise EstimateAssemblyError("run_not_successful", f"the run ended with '{run.stopped_reason}'")
    if run.manifest is None or run.manifest != manifest:
        raise EstimateAssemblyError("manifest_not_used", "the run was not executed with this component manifest")
    status = calculation_status(run.trace)
    if status != "current" or run.calculation is None:
        raise EstimateAssemblyError(f"calculation_{status}", "the last calculation cannot be accepted")
    scope = validate_scope(manifest, run.calculation, run.searched_components)
    if not scope.consistent:
        raise EstimateAssemblyError("scope_violation", "the calculation has unknown or duplicated components")
    if scope.unbudgeted_without_search:
        raise EstimateAssemblyError(
            "unbudgeted_without_search", "a component was reported without references but was never searched"
        )

    by_name = {normalize_name(c["name"]): c for c in run.calculation["components"]}
    ledger = run.ledger
    inputs: list[CalculationComponent] = []
    for component in manifest.components:
        entry = by_name.get(normalize_name(component.name))
        ids = tuple(entry["source_ids"]) if entry else ()
        entries = [ledger.get(i) for i in ids]
        amounts = [e.hours if e is not None else -1 for e in entries]
        if ledger.verify_component(component.name, amounts, ids):
            raise EstimateAssemblyError("unverified_references", "a cited reference does not match the ledger")
        inputs.append(CalculationComponent(component.name, tuple(e.hours for e in entries), ids))
    recalculated = calculate(inputs)

    # The recalculation must reproduce what the tool returned; otherwise the state of the run is not trustworthy.
    for item in run.calculation["components"]:
        mine = next(c for c in recalculated.components if normalize_name(c.name) == normalize_name(item["name"]))
        if mine.estimated_hours != item["estimated_hours"] or mine.unbudgeted != item["unbudgeted"]:
            raise EstimateAssemblyError("calculation_mismatch", "the recalculation differs from calculate_estimate")
    if recalculated.known_subtotal_hours != run.calculation["total_hours"]:
        raise EstimateAssemblyError("calculation_mismatch", "the recalculated total differs from calculate_estimate")

    return _finalize(manifest, recalculated, ledger, run.final_text, scope)


def _finalize(
    manifest: ComponentManifest, recalculated: CalculationResult, ledger, narrative: str, scope: ScopeReport
) -> AssembledEstimate:
    """Shared tail of the assembly: from a verified deterministic calculation to the `Estimate` contract."""
    components = tuple(
        AssembledComponent(
            id=planned.id,
            name=planned.name,
            description=planned.description,
            unbudgeted=est.unbudgeted,
            reference_count=est.reference_count,
            source_ids=est.source_ids,
            estimated_hours=est.estimated_hours,
            engineer_days=None if est.exact_hours is None else _days(est.exact_hours),
        )
        for planned, est in zip(manifest.components, recalculated.components, strict=True)
    )
    chunks = {i: entry_to_chunk(ledger.get(i)) for c in components for i in c.source_ids if ledger.get(i) is not None}
    kept = tuple(chunks[i] for i in sorted(chunks))
    allowed = _allowed_figures(recalculated, components, ledger)
    discrepancies = _narrative_discrepancies(narrative, allowed)
    if discrepancies:
        logger.warning("agent_narrative_figures_discarded", count=len(discrepancies))

    budgeted = [c for c in components if not c.unbudgeted]
    if not budgeted:
        names = ", ".join(c.name for c in components)
        estimate = insufficient_estimate(
            f"No usable historical references were found for any planned component ({names}); their effort is unknown."
        )
        return AssembledEstimate(estimate, "insufficient", components, recalculated, scope, (), discrepancies)

    estimate_status: AssemblyStatus = "complete" if len(budgeted) == len(components) else "partial"
    estimate = _build_estimate(
        estimate_status, manifest, components, chunks, recalculated, narrative, discrepancies
    )
    return AssembledEstimate(estimate, estimate_status, components, recalculated, scope, kept, discrepancies)


def assemble_from_selection(
    manifest: ComponentManifest,
    ledger,
    selection: Mapping[str, Sequence[int]],
    *,
    searched: Iterable[str],
    narrative: str = "",
) -> AssembledEstimate:
    """Shared assembly primitive (Sessions 12 and 13): an explicit selection of ledger ids per component.

    The selection is evidence, not figures: it is verified against the ledger (`verify_request`: retrieved in this run,
    associated with the component, no duplicates or aliases, never shared between components) and the hours are
    recalculated here with the pure calculator. No `AgentRunResult`, trace or termination state is needed or invented.
    A planned component without selected ids is an unbudgeted line (effort unknown, not zero), and one that was never
    searched cannot be reported as unbudgeted."""
    rows: list[tuple[str, list[float], list[int]]] = []
    for component in manifest.components:
        ids = [int(i) for i in selection.get(component.name, ())]
        amounts = [e.hours if (e := ledger.get(i)) is not None else -1.0 for i in ids]
        rows.append((component.name, amounts, ids))
    if ledger.verify_request(rows):
        raise EstimateAssemblyError("unverified_references", "a selected reference does not match the ledger")
    recalculated = calculate(
        [
            CalculationComponent(name, tuple(amounts), tuple(ids))
            for name, amounts, ids in rows
        ]
    )
    scope = validate_scope(manifest, recalculated.to_dict(), searched)
    if scope.unbudgeted_without_search:
        raise EstimateAssemblyError(
            "unbudgeted_without_search", "a component was reported without references but was never searched"
        )
    return _finalize(manifest, recalculated, ledger, narrative, scope)


def _allowed_figures(result: CalculationResult, components: Sequence[AssembledComponent], ledger) -> list[float]:
    values: list[float] = [15.0, 0.15, float(HOURS_PER_DAY)]
    for c in result.components:
        values.extend(v for v in (c.median_hours, c.estimated_hours) if v is not None)
    if result.known_subtotal_hours is not None:
        values.append(result.known_subtotal_hours)
        values.append(round(result.known_subtotal_hours / HOURS_PER_DAY, 1))
    values.extend(c.engineer_days for c in components if c.engineer_days is not None)
    values.extend(e.hours for e in ledger.entries())
    return values


def _build_estimate(
    status: AssemblyStatus,
    manifest: ComponentManifest,
    components: Sequence[AssembledComponent],
    chunks: dict[int, RetrievedChunk],
    result: CalculationResult,
    narrative: str,
    discrepancies: tuple[str, ...],
) -> Estimate:
    modules: list[WorkModule] = []
    assumptions: list[Assumption] = []
    for component in components:
        if component.unbudgeted:
            task = TaskItem(name=component.name, description=component.description, grounded=False)
            assumptions.append(
                Assumption(
                    description=f"No usable historical reference was cited for '{component.name}'.",
                    impact="high",
                    rationale="Its effort is unknown (not zero) and is not included in total_engineer_days.",
                )
            )
        else:
            citations = []
            for i in component.source_ids:
                evidence = _evidence(chunks[i])
                if not evidence:
                    raise EstimateAssemblyError("no_evidence", "a cited reference has no text to quote as evidence")
                citations.append(LineCitation(chunk_id=i, document_id=chunks[i].document_id, evidence=evidence))
            task = TaskItem(
                name=component.name,
                description=component.description,
                engineer_days=component.engineer_days,
                grounded=True,
                sources=citations,
            )
        modules.append(WorkModule(name=component.name, description=component.description, tasks=[task]))
    assumptions.append(
        Assumption(
            description="A fixed 15% contingency is applied once to the median of each component's references.",
            impact="medium",
            rationale="Deterministic policy of the estimator; the references' applicability is the model's judgment.",
        )
    )
    cited = {i for c in components for i in c.source_ids}
    sources = [
        SourceCitation(
            source_id=i,
            relevance="supporting",
            used_for=(
                f"Historical reference of {chunks[i].budget_id or 'a past budget'} ({chunks[i].estimated_hours:g} h)."
            ),
        )
        for i in sorted(cited)
    ]
    total = round(sum(c.engineer_days for c in components if c.engineer_days is not None), 1)
    reasoning = (
        f"Hours are the median of the cited historical references of each component plus a fixed 15% contingency, "
        f"converted to engineer-days of {HOURS_PER_DAY:g} h. {len(components)} planned components, "
        f"{sum(1 for c in components if not c.unbudgeted)} with references."
    )
    if status == "partial":
        names = ", ".join(c.name for c in components if c.unbudgeted)
        reasoning += (
            f" PARTIAL: total_engineer_days is a KNOWN SUBTOTAL, not the total of the project; unbudgeted "
            f"(effort unknown, not zero): {names}."
        )
    if narrative.strip() and not discrepancies:
        reasoning += f" Model summary (not a source of figures): {narrative.strip()[:MAX_NARRATIVE_CHARS]}"
    elif discrepancies:
        reasoning += " The model's own summary was discarded because its figures do not match the calculation."
    return Estimate(
        total_engineer_days=total,
        modules=modules,
        sources=sources,
        assumptions=assumptions,
        confidence=_confidence(components),
        reasoning=reasoning,
    )


# --- quality control (reuses the S9-S11 checks; thresholds untouched) --------------------------------------------


@dataclass(frozen=True)
class QualityReport:
    accepted: bool
    reasons: tuple[str, ...]
    estimate: Estimate  # possibly with confidence lowered by the gate, exactly like the RAG pipeline does
    citation_report: CitationReport
    gate_report: VerifyReport | None
    abstention: bool


async def review_assembled(
    assembled: AssembledEstimate,
    *,
    tolerance: float,
    generate=None,
    use_judge: bool = False,
    judge_model: str | None = None,
) -> QualityReport:
    """Existing validators over the assembled estimate. Fake judges only prove control flow, never semantic quality."""
    estimate = assembled.estimate
    kept = list(assembled.reference_chunks)
    ids = {chunk.id for chunk in kept}
    reasons: list[str] = []
    fabricated = fabricated_source_ids(estimate, ids)
    if fabricated:
        reasons.append(f"cited ids outside the evidence: {fabricated}")
    if not check_coherence(estimate):
        reasons.append("the estimate is not coherent (insufficient shape)")
    report = build_citation_report(estimate, ids)
    if report.totals.dangling:
        reasons.append("some line cites a chunk that was not retrieved")
    by_id = {chunk.id: chunk for chunk in kept}
    for module in estimate.modules:
        for task in module.tasks:
            for source in task.sources:
                chunk = by_id.get(source.chunk_id)
                if chunk is None or source.evidence not in chunk.content:
                    reasons.append(f"evidence of line '{task.name}' is not a literal fragment of its chunk")
    gate: VerifyReport | None = None
    if estimate.modules:
        try:
            gate = await run_gate(
                estimate, kept, generate=generate, tolerance=tolerance, use_judge=use_judge, judge_model=judge_model
            )
        except Exception as exc:  # noqa: BLE001  (same policy as the RAG: a failed judge falls back to the anchor)
            logger.warning("agent_gate_judge_failed", error_type=type(exc).__name__)
            gate = await run_gate(estimate, kept, generate=None, tolerance=tolerance, use_judge=False)
        if gate.totals.degraded and estimate.confidence in ("high", "medium"):
            estimate = estimate.model_copy(update={"confidence": "low"})
    return QualityReport(
        accepted=not reasons,
        reasons=tuple(reasons),
        estimate=estimate,
        citation_report=report,
        gate_report=gate,
        abstention=estimate.confidence == "insufficient",
    )


__all__ = [
    "AssembledComponent",
    "AssembledEstimate",
    "EstimateAssemblyError",
    "ManifestComponent",
    "QualityReport",
    "assemble_estimate",
    "assemble_from_selection",
    "entry_to_chunk",
    "review_assembled",
]
