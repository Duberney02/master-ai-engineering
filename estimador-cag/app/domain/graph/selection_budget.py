"""Presupuesto de la selección estructurada según la base de T5."""

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Mapping

from app.config import ModelPrice, Settings
from app.foundation.llm import lifecycle
from app.foundation.llm.attempt import AttemptObserver, current_attempt
from app.foundation.llm.pricing import resolve_price, token_cost_usd
from app.foundation.llm.runtime_config import provider_for_model
from app.foundation.llm.structured import Generator
from app.foundation.llm.wrapper import (
    Completion,
    CompletionCachePolicy,
    completion_cache_policy,
    openai_output_options,
    openai_request_options,
)
from app.generation.agentic.reference_selection import SELECTION_MAX_TOKENS

CORRECTION_LIMIT = 6000


class SelectionRejected(Exception):
    def __init__(self, kind: str):
        super().__init__(kind)
        self.kind = kind


@dataclass(frozen=True)
class BoundBasis:
    provider: str
    model: str
    message_framing: int = 3
    request_framing: int = 3

    def input_tokens(self, messages: list[dict[str, str]]) -> int:
        roles = tuple(message.get("role") for message in messages)
        if roles not in (("system", "user"), ("system", "user", "assistant", "user")):
            raise SelectionRejected("budget_unknown_bound")
        if any(set(message) != {"role", "content"} or not isinstance(message["content"], str) for message in messages):
            raise SelectionRejected("budget_unknown_bound")
        if any(len(message["content"]) > CORRECTION_LIMIT for message in messages[2:]):
            raise SelectionRejected("budget_unknown_bound")
        try:
            return self.request_framing + sum(
                self.message_framing + len(message["role"].encode()) + len(message["content"].encode())
                for message in messages
            )
        except UnicodeEncodeError:
            raise SelectionRejected("budget_unknown_bound") from None

    @property
    def correction_tokens(self) -> int:
        return 2 * self.message_framing + len("assistant") + len("user") + 2 * 4 * CORRECTION_LIMIT


_BASIS = BoundBasis("openai", "gpt-4o-mini")


@dataclass(frozen=True)
class SelectionTarget:
    provider: str
    model: str
    params: Mapping[str, object]
    price: ModelPrice | None
    basis: BoundBasis | None

    @classmethod
    def resolve(cls, settings: Settings) -> "SelectionTarget":
        model = settings.generation_model or settings.effective_model()
        provider = provider_for_model(model, settings.llm_provider)
        params = {}
        if provider == "openai":
            params = {**openai_request_options(settings), **openai_output_options(SELECTION_MAX_TOKENS, False)}
        basis = _BASIS if (provider, model) == (_BASIS.provider, _BASIS.model) else None
        return cls(provider, model, MappingProxyType(params), resolve_price(settings, model), basis)

    def validate(self) -> None:
        if lifecycle.problem(self.provider, self.model, "text", self.params):
            raise SelectionRejected("selection_target_unusable")
        if self.price is None:
            raise SelectionRejected("budget_unknown_price")
        if self.basis is None:
            raise SelectionRejected("budget_unknown_bound")

    def identity(self) -> dict:
        return {
            "provider": self.provider, "model": self.model, "params": dict(self.params),
            "price": self.price.model_dump() if self.price else None,
            "basis": self.basis.model if self.basis else None,
        }


@dataclass
class SelectionUsage:
    target: SelectionTarget
    calls: int = 0
    local_hits: int = 0
    unknown_calls: int = 0
    observed_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    reasoning_tokens: int = 0
    historical_tokens: int = 0
    estimated_inputs: list[int] = field(default_factory=list)
    subtotal: float = 0.0
    reported_model: str | None = None

    def guarded(self, generate: Generator, *, max_total_tokens: int, max_cost_usd: float) -> Generator:
        basis = self.target.basis
        output = SELECTION_MAX_TOKENS

        def exceeds_budget(tokens: int, cost: float) -> bool:
            return tokens > max_total_tokens or cost > max_cost_usd

        def check(tokens: int, cost: float) -> None:
            if exceeds_budget(tokens, cost):
                raise SelectionRejected("budget_limit_exceeded")

        def price(input_tokens: int, output_tokens: int, cached_tokens: int = 0) -> float:
            return token_cost_usd(self.target.price, input_tokens, output_tokens, cached_tokens)

        async def attempt(messages, accept=None, **options) -> Completion:
            if basis is None:
                raise SelectionRejected("budget_unknown_bound")
            active_input = basis.input_tokens(messages)
            self.estimated_inputs.append(active_input)
            if len(self.estimated_inputs) == 1:
                worst_input = 2 * active_input + basis.correction_tokens
                check(worst_input + 2 * output, price(worst_input, 2 * output))
            check(self.input_tokens + self.output_tokens + active_input + output,
                  self.subtotal + price(active_input, output))
            if self.unknown_calls:
                raise SelectionRejected("budget_unknown_consumption")
            observer = AttemptObserver()

            def allow_write() -> bool:
                input_tokens, output_tokens = observer.input_tokens, observer.output_tokens
                if not observer.dispatched or input_tokens is None or output_tokens is None:
                    return False
                return not exceeds_budget(
                    self.input_tokens + self.output_tokens + input_tokens + output_tokens,
                    self.subtotal + price(input_tokens, output_tokens, observer.cached_tokens),
                )

            # La clave previa no acredita una decisión económica. Solo reutilizamos completions
            # escritas tras comprobar el consumo acumulado y observado de la selección.
            cache_token = completion_cache_policy.set(
                CompletionCachePolicy("langgraph-selection-budget-v1", allow_write)
            )
            token = current_attempt.set(observer)
            completion = None
            try:
                completion = await generate(messages, accept=accept, **options)
            finally:
                current_attempt.reset(token)
                completion_cache_policy.reset(cache_token)
                if observer.dispatched:
                    self.calls += 1
                    if observer.input_tokens is None or observer.output_tokens is None:
                        self.unknown_calls += 1
                    else:
                        self.observed_calls += 1
                        self.input_tokens += observer.input_tokens
                        self.output_tokens += observer.output_tokens
                        self.reasoning_tokens += observer.reasoning_tokens
                        self.cached_tokens += observer.cached_tokens
                        self.reported_model = observer.reported_model
                        self.subtotal += price(observer.input_tokens, observer.output_tokens, observer.cached_tokens)
                elif completion is not None and completion.cache_hit:
                    self.local_hits += 1
                    self.historical_tokens += completion.input_tokens + completion.output_tokens
                    self.reported_model = completion.model
            if completion is None or self.unknown_calls:
                raise SelectionRejected("budget_unknown_consumption")
            check(self.input_tokens + self.output_tokens, self.subtotal)
            return completion

        return attempt
