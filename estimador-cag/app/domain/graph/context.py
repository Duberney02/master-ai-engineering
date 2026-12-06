"""Per-execution context of the LangGraph workflow (Session 13).

Everything that must NOT be persisted in the checkpoints lives here: the classification the conductor already obtained
(single extraction), the reference ledger of THIS run, the usage recorders and the sinks for the assembled estimate. A
new instance is created for every effective execution (never shared) and travels in the run `config`, never in the
state. A context cannot be restored from a checkpoint: there is no automatic resumption.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.domain.agent_estimate import AssembledEstimate, QualityReport
from app.foundation.llm.structured import Generator
from app.generation.agentic.complexity_router import RouterOutcome
from app.generation.agentic.reference_ledger import ReferenceLedger

CONTEXT_KEY = "run_context"


@dataclass(frozen=True)
class QualityParams:
    tolerance: float
    use_judge: bool
    judge_model: str | None


@dataclass
class RunContext:
    routed: RouterOutcome
    thread_id: str
    request_id: str | None
    selection_generate: Generator
    validation_generate: Generator
    quality: QualityParams
    ledger: ReferenceLedger = field(default_factory=ReferenceLedger)
    searched: list[str] = field(default_factory=list)
    search_calls: int = 0
    assembled: AssembledEstimate | None = None
    report: QualityReport | None = None
