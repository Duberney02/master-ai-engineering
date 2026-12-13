"""Proposal Agent sobre la revisión validada (B04, R08, SR-D10, SR-D11).

`ProposalService` es la operación única que comparten el nodo `proposal` del grafo y la petición explícita posterior
(endpoint de B05). Antes de cualquier despacho comprueba, en este orden:

1. Habilitación de propuestas (apagada por defecto): sin ella, `ProposalDisabled`.
2. Revisión persistida validada: Gate 2 consumido con `validated=true`, resultado `validated` y ejecución
   `completed`. Una revisión pendiente o rechazada da `ProposalNotAllowed` (409 en B05), sin generar.
3. Informe coherente con la revisión: misma revisión, indicadores recalculados idénticos a los persistidos y totales
   finitos. Si no, `ProposalNotAllowed` (`report_inconsistent` o `non_finite_totals`).
4. Una sola generación por (workflow, revisión): una propuesta confirmada se reutiliza; un intento en curso, incierto
   o rechazado no origina un segundo despacho (`ProposalUnavailable`).

Cifras, alcance y referencias de la propuesta se construyen y renderizan en código desde la revisión
(`ProposalBasis`, `render_proposal`). El LLM no escribe texto libre (A01-R1): solo devuelve referencias tipadas a
líneas existentes con un rasgo de un conjunto cerrado y supuestos de un conjunto cerrado, y cada uno debe ser cierto en
la base. Una posición fuera de alcance, una referencia repetida o un rasgo falso rechaza la propuesta completa
(`rejected`); no hay texto en el que añadir alcance, cifras o referencias. El almacenamiento es un protocolo:
`InMemoryProposalStore` para B04 y las pruebas; la reserva durable en PostgreSQL corresponde a B05.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable, Mapping
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, StrictInt, ValidationError

from app.domain.refined.analysis import ReliabilityReport, build_reliability_report, format_number
from app.domain.refined.review import HoursSource, ReviewMetrics, ReviewTask
from app.domain.refined.state import FinalDecision, RefinedStateError, canonical_workflow_id
from app.foundation.llm.lifecycle import ModelUnavailable
from app.foundation.llm.structured import Generator, generate_structured
from app.foundation.prompts.loader import render_rag_template

_PROPOSAL_MAX_TOKENS = 2500

RecordStatus = Literal["in_progress", "completed", "uncertain", "rejected"]


class ProposalError(RuntimeError):
    """Base saneada: `status` y `kind` legibles por máquina, sin contenido."""

    status = "failed"

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


class ProposalDisabled(ProposalError):
    status = "disabled"


class ProposalNotAllowed(ProposalError):
    status = "not_allowed"


class ProposalUnavailable(ProposalError):
    """Ya hubo un intento para esta revisión (en curso, incierto o rechazado): no se despacha otro."""

    status = "unavailable"


class ProposalRejected(ProposalError):
    status = "rejected"


class ProposalGenerationFailed(ProposalError):
    status = "uncertain"


class ProposalBlocked(ProposalError):
    """F10 rechazó el destino antes de despachar: no hubo tráfico y la reserva se libera."""

    status = "blocked"


# ----------------------------------------------------------------------------------------------------------------
# Base de la propuesta (solo código) y narrativa (LLM)
# ----------------------------------------------------------------------------------------------------------------


class ProposalReference(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    source_id: int
    budget_id: str | None = None


class ProposalLine(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    position: StrictInt = Field(ge=0)
    module: str
    task: str
    hours: float | None
    hours_source: HoursSource
    has_analog: bool
    references: list[ProposalReference]


class ProposalBasis(BaseModel):
    """Alcance y cifras de la revisión validada. Es lo único que ve el Proposal Agent y lo único citable."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    workflow_id: str
    revision: StrictInt = Field(ge=0)
    lines: list[ProposalLine]
    task_count: int
    total_hours: float
    derived_total_hours: float
    manual_total_hours: float
    unestimated_count: int
    backed_ratio: float

    def fingerprint(self) -> str:
        canonical = json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


LineEmphasis = Literal["historical_backing", "manual_estimate", "pending_estimate", "multiple_references"]
AssumptionKind = Literal[
    "scope_limited_to_lines", "manual_hours_consultant", "derived_hours_historical", "unestimated_excluded"
]


class LineNote(BaseModel):
    """Referencia tipada a una línea existente de la base y al rasgo que el agente quiere destacar."""

    model_config = ConfigDict(extra="forbid")

    position: StrictInt = Field(ge=0)
    emphasis: LineEmphasis


class ProposalNarrative(BaseModel):
    """Salida estructurada del Proposal Agent (A01-R1): solo referencias tipadas a líneas y supuestos de un conjunto
    cerrado. No admite texto libre ni campos numéricos; título, cifras, alcance y referencias se renderizan en código
    desde la base."""

    model_config = ConfigDict(extra="forbid")

    line_notes: list[LineNote] = Field(default_factory=list, max_length=150)
    assumptions: list[AssumptionKind] = Field(min_length=1, max_length=4)


class ProposalDocument(BaseModel):
    """Propuesta renderizada en código desde `ProposalBasis` y las referencias tipadas verificadas."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    title: str
    summary: str
    scope: list[str]
    highlights: list[str]
    assumptions: list[str]


class Proposal(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    basis: ProposalBasis
    basis_sha256: str
    narrative: ProposalNarrative
    document: ProposalDocument


ProposalStep = Callable[[ProposalBasis], Awaitable[ProposalNarrative]]


def _review_rows(raw_rows: list[dict]) -> list[ReviewTask]:
    computed = set(ReviewTask.model_computed_fields)
    return [ReviewTask.model_validate({k: v for k, v in row.items() if k not in computed}) for row in raw_rows]


def validated_basis(state: Mapping) -> ProposalBasis:
    """Base de la propuesta desde la revisión persistida. Lanza `ProposalNotAllowed` sin efectos."""
    raw_decision = state.get("final_decision")
    try:
        decision_validated = bool(raw_decision) and FinalDecision.model_validate(raw_decision).validated
    except ValidationError as exc:
        raise ProposalNotAllowed("review_not_validated") from exc
    if not decision_validated or state.get("outcome") != "validated" or state.get("execution_status") != "completed":
        raise ProposalNotAllowed("review_not_validated")
    try:
        workflow_id = canonical_workflow_id(state["workflow_id"])
        revision = state["revision"]
        rows = _review_rows(state.get("review_tasks") or [])
        stored_metrics = ReviewMetrics.model_validate(state.get("review_metrics"))
        stored_report = ReliabilityReport.model_validate(state.get("reliability_report"))
    except (KeyError, TypeError, ValidationError, RefinedStateError) as exc:
        raise ProposalNotAllowed("report_inconsistent") from exc
    try:
        report = build_reliability_report(rows, revision=revision)
    except RefinedStateError as exc:
        raise ProposalNotAllowed("non_finite_totals") from exc
    if stored_report != report or stored_metrics != report.metrics:
        raise ProposalNotAllowed("report_inconsistent")
    metrics = report.metrics
    return ProposalBasis(
        workflow_id=workflow_id,
        revision=revision,
        lines=[
            ProposalLine(
                position=row.position,
                module=row.module,
                task=row.task,
                hours=row.effective_hours,
                hours_source=row.hours_source,
                has_analog=row.has_match,
                references=[
                    ProposalReference(source_id=ref.source_id, budget_id=ref.budget_id) for ref in row.references
                ],
            )
            for row in sorted(rows, key=lambda item: item.position)
        ],
        task_count=metrics.task_count,
        total_hours=metrics.total_hours,
        derived_total_hours=metrics.derived_total_hours,
        manual_total_hours=metrics.manual_total_hours,
        unestimated_count=metrics.unestimated_count,
        backed_ratio=metrics.backed_ratio,
    )


def _emphasis_holds(emphasis: str, line: ProposalLine) -> bool:
    if emphasis == "historical_backing":
        return line.has_analog and line.hours_source == "derived" and bool(line.references)
    if emphasis == "manual_estimate":
        return line.hours_source == "manual"
    if emphasis == "pending_estimate":
        return line.hours is None
    return len(line.references) >= 2  # multiple_references


def _assumption_holds(kind: str, basis: ProposalBasis) -> bool:
    if kind == "manual_hours_consultant":
        return any(line.hours_source == "manual" for line in basis.lines)
    if kind == "derived_hours_historical":
        return any(line.hours_source == "derived" for line in basis.lines)
    if kind == "unestimated_excluded":
        return basis.unestimated_count > 0
    return True  # scope_limited_to_lines


def verify_proposal_narrative(narrative: ProposalNarrative, basis: ProposalBasis) -> str | None:
    """Motivo de rechazo (`out_of_scope_line`, `duplicate_note`, `emphasis_mismatch`, `duplicate_assumption`,
    `assumption_mismatch`) o `None` si cada referencia apunta a una línea existente y el rasgo citado es cierto en la
    base."""
    lines = {line.position: line for line in basis.lines}
    keys = [(note.position, note.emphasis) for note in narrative.line_notes]
    if {position for position, _ in keys} - set(lines):
        return "out_of_scope_line"
    if len(set(keys)) != len(keys):
        return "duplicate_note"
    if not all(_emphasis_holds(emphasis, lines[position]) for position, emphasis in keys):
        return "emphasis_mismatch"
    if len(set(narrative.assumptions)) != len(narrative.assumptions):
        return "duplicate_assumption"
    if not all(_assumption_holds(kind, basis) for kind in narrative.assumptions):
        return "assumption_mismatch"
    return None


_SOURCE_TEXT = {"derived": "derivadas de referencias", "manual": "estimación manual", "none": "pendiente de estimar"}
_ASSUMPTION_TEXT = {
    "scope_limited_to_lines": "El alcance se limita a las {n} líneas validadas; cualquier otra tarea queda excluida.",
    "manual_hours_consultant": "Las {manual} h manuales son estimaciones aportadas por el consultor.",
    "derived_hours_historical": "Las {derived} h derivadas proceden de presupuestos históricos comparables.",
    "unestimated_excluded": "Las {pending} líneas sin horas quedan fuera del total hasta estimarlas.",
}


def _refs_text(line: ProposalLine) -> str:
    if not line.references:
        return "sin referencias"
    return ", ".join(ref.budget_id or f"referencia {ref.source_id}" for ref in line.references)


def _line_label(line: ProposalLine) -> str:
    return f"{line.module} / {line.task}"


def _highlight(emphasis: str, line: ProposalLine) -> str:
    if emphasis == "historical_backing":
        return f"{_line_label(line)}: {format_number(line.hours)} h respaldadas por {_refs_text(line)}."
    if emphasis == "manual_estimate":
        return f"{_line_label(line)}: {format_number(line.hours)} h de estimación manual del consultor."
    if emphasis == "pending_estimate":
        return f"{_line_label(line)}: pendiente de estimar."
    return f"{_line_label(line)}: {len(line.references)} referencias históricas ({_refs_text(line)})."


def render_proposal(narrative: ProposalNarrative, basis: ProposalBasis) -> ProposalDocument:
    """Documento determinista: todo número, nombre de línea y referencia procede de `basis`. Exige una narrativa ya
    verificada contra la base."""
    lines = {line.position: line for line in basis.lines}
    values = {
        "n": basis.task_count,
        "manual": format_number(basis.manual_total_hours),
        "derived": format_number(basis.derived_total_hours),
        "pending": basis.unestimated_count,
    }
    return ProposalDocument(
        title=f"Propuesta de la estimación validada (revisión {basis.revision})",
        summary=(
            f"Alcance validado de {basis.task_count} líneas con {format_number(basis.total_hours)} h en total: "
            f"{format_number(basis.derived_total_hours)} h derivadas y {format_number(basis.manual_total_hours)} h "
            f"manuales; {basis.unestimated_count} líneas sin estimar. Ratio respaldado "
            f"{format_number(basis.backed_ratio)}."
        ),
        scope=[
            f"{_line_label(line)}: {format_number(line.hours)} h ({_SOURCE_TEXT[line.hours_source]}; "
            f"{_refs_text(line)})."
            for line in basis.lines
        ],
        highlights=[_highlight(note.emphasis, lines[note.position]) for note in narrative.line_notes],
        assumptions=[_ASSUMPTION_TEXT[kind].format(**values) for kind in narrative.assumptions],
    )


# ----------------------------------------------------------------------------------------------------------------
# Almacenamiento (protocolo) y servicio
# ----------------------------------------------------------------------------------------------------------------


class ProposalRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    status: RecordStatus
    proposal: dict | None = None
    kind: str | None = None


class ProposalStore(Protocol):
    async def get(self, workflow_id: str, revision: int) -> ProposalRecord | None: ...

    async def reserve(self, workflow_id: str, revision: int) -> bool:
        """Reserva atómica de la única generación de la revisión. `False` si ya existe un registro."""
        ...

    async def complete(self, workflow_id: str, revision: int, proposal: Proposal) -> None: ...

    async def fail(self, workflow_id: str, revision: int, status: RecordStatus, kind: str) -> None: ...

    async def release(self, workflow_id: str, revision: int) -> None:
        """Libera una reserva cuyo intento consta como NO despachado."""
        ...


class InMemoryProposalStore:
    """Almacenamiento simulado (B04 y pruebas). Reserva atómica dentro del event loop."""

    def __init__(self) -> None:
        self._records: dict[tuple[str, int], ProposalRecord] = {}
        self._lock = asyncio.Lock()

    async def get(self, workflow_id: str, revision: int) -> ProposalRecord | None:
        return self._records.get((workflow_id, revision))

    async def reserve(self, workflow_id: str, revision: int) -> bool:
        async with self._lock:
            if (workflow_id, revision) in self._records:
                return False
            self._records[(workflow_id, revision)] = ProposalRecord(status="in_progress")
            return True

    async def complete(self, workflow_id: str, revision: int, proposal: Proposal) -> None:
        self._records[(workflow_id, revision)] = ProposalRecord(
            status="completed", proposal=proposal.model_dump(mode="json")
        )

    async def fail(self, workflow_id: str, revision: int, status: RecordStatus, kind: str) -> None:
        self._records[(workflow_id, revision)] = ProposalRecord(status=status, kind=kind)

    async def release(self, workflow_id: str, revision: int) -> None:
        async with self._lock:
            record = self._records.get((workflow_id, revision))
            if record is not None and record.status == "in_progress":
                del self._records[(workflow_id, revision)]


class ProposalService:
    def __init__(self, *, enabled: bool, generate: ProposalStep, store: ProposalStore) -> None:
        self.enabled = enabled
        self._generate = generate
        self._store = store

    async def _reuse(self, basis: ProposalBasis) -> Proposal | None:
        record = await self._store.get(basis.workflow_id, basis.revision)
        if record is None:
            return None
        if record.status == "completed" and record.proposal is not None:
            proposal = Proposal.model_validate(record.proposal)
            if (
                proposal.basis_sha256 != basis.fingerprint()
                or proposal.basis != basis
                or verify_proposal_narrative(proposal.narrative, basis) is not None
                or proposal.document != render_proposal(proposal.narrative, basis)
            ):
                raise ProposalNotAllowed("report_inconsistent")
            return proposal
        raise ProposalUnavailable(record.status)

    async def request(self, state: Mapping) -> Proposal:
        """Propuesta de la última revisión validada: reutiliza la confirmada o genera UNA vez."""
        if not self.enabled:
            raise ProposalDisabled("proposals_disabled")
        basis = validated_basis(state)
        if (stored := await self._reuse(basis)) is not None:
            return stored
        if not await self._store.reserve(basis.workflow_id, basis.revision):
            # Otro consumidor reservó entre la lectura y la reserva: se reutiliza su resultado o se rehúsa.
            if (stored := await self._reuse(basis)) is not None:
                return stored
            raise ProposalUnavailable("in_progress")
        try:
            narrative = await self._generate(basis)
        except ModelUnavailable as exc:
            await self._store.release(basis.workflow_id, basis.revision)
            raise ProposalBlocked("model_unavailable") from exc
        except (Exception, asyncio.CancelledError) as exc:
            # Respuesta perdida o fallo del proveedor: el intento queda incierto y no se vuelve a despachar.
            await self._store.fail(basis.workflow_id, basis.revision, "uncertain", "generation_failed")
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise ProposalGenerationFailed("generation_failed") from exc
        reason = verify_proposal_narrative(narrative, basis)
        if reason is not None:
            await self._store.fail(basis.workflow_id, basis.revision, "rejected", reason)
            raise ProposalRejected(reason)
        proposal = Proposal(
            basis=basis,
            basis_sha256=basis.fingerprint(),
            narrative=narrative,
            document=render_proposal(narrative, basis),
        )
        await self._store.complete(basis.workflow_id, basis.revision, proposal)
        return proposal


def build_proposal_messages(basis: ProposalBasis) -> list[dict[str, str]]:
    data = json.dumps(basis.model_dump(mode="json"), ensure_ascii=False, sort_keys=True)
    system = render_rag_template("refined_proposal", "system", {})
    user = render_rag_template("refined_proposal", "user", {"basis": data})
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def make_proposal_step(generate: Generator, model: str | None = None) -> ProposalStep:
    async def propose(basis: ProposalBasis) -> ProposalNarrative:
        options: dict = {"max_tokens": _PROPOSAL_MAX_TOKENS}
        if model:
            options["model"] = model
        try:
            narrative, _ = await generate_structured(
                generate, build_proposal_messages(basis), ProposalNarrative, **options
            )
        except ModelUnavailable:
            raise
        except Exception as exc:
            raise RuntimeError("proposal_generation_failed") from exc
        return narrative

    return propose
