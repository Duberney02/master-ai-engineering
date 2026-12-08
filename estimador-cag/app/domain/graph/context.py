"""Per-execution context of the LangGraph workflow (Session 13).

Everything that must NOT be persisted in the checkpoints lives here: the classification the conductor already obtained
(single extraction), the reference ledger of THIS run, the usage recorders and the sinks for the assembled estimate. A
new instance is created for every effective execution (never shared) and travels in the run `config`, never in the
state. A context cannot be restored from a checkpoint: there is no automatic resumption.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from app.config import Settings
from app.domain.agent_estimate import AssembledEstimate, QualityReport
from app.domain.graph.selection_budget import SelectionUsage
from app.foundation.llm.attempt import AttemptObserver, current_attempt
from app.foundation.llm.pricing import resolve_price, token_cost_usd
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
class JudgeUsage:
    settings: Settings
    model: str
    calls: int = 0
    sent: int = 0
    observed: int = 0
    unknown: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    cached_tokens: int = 0
    subtotal: float | None = None
    unknown_price: bool = False

    def observing(self, generate: Generator) -> Generator:
        async def observed(*args, **options):
            self.calls += 1
            observer = AttemptObserver()
            marker = current_attempt.set(observer)
            try:
                return await generate(*args, **options)
            finally:
                current_attempt.reset(marker)
                if observer.requested_model:
                    self.model = observer.requested_model
                # Cada envío del adaptador cuenta por separado: con fallback, el primario enviado (con o sin usage)
                # se agrega junto al destino que respondió (H4).
                for attempt in observer.records():
                    self.sent += 1
                    if attempt.input_tokens is None or attempt.output_tokens is None:
                        self.unknown += 1
                        continue
                    self.observed += 1
                    self.input_tokens += attempt.input_tokens
                    self.output_tokens += attempt.output_tokens
                    self.reasoning_tokens += attempt.reasoning_tokens
                    self.cached_tokens += attempt.cached_tokens
                    price = (resolve_price(self.settings, attempt.reported_model)
                             or resolve_price(self.settings, attempt.requested_model))
                    cost = token_cost_usd(price, attempt.input_tokens, attempt.output_tokens, attempt.cached_tokens)
                    if cost is None:
                        self.unknown_price = True
                    else:
                        self.subtotal = (self.subtotal or 0.0) + cost

        return observed


@dataclass
class RunContext:
    routed: RouterOutcome
    thread_id: str
    request_id: str | None
    selection_generate: Generator
    validation_generate: Generator
    quality: QualityParams
    selection_usage: SelectionUsage
    on_search: Callable[[int], None]
    judge_usage: JudgeUsage | None = None
    ledger: ReferenceLedger = field(default_factory=ReferenceLedger)
    searched: list[str] = field(default_factory=list)
    search_calls: int = 0
    assembled: AssembledEstimate | None = None
    report: QualityReport | None = None
