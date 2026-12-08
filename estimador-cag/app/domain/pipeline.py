"""Pipeline de estimación estructurada.

Coordina, en orden: guardrails de entrada, caché exacta, caché semántica, renderizado del
prompt, generación tipada con validación y corrección automática, filtro de fuera de alcance
y almacenamiento en ambas cachés. Se inyecta en los routers con `Depends(get_pipeline)`.
"""

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import structlog
from fastapi import HTTPException

from app.config import Settings
from app.domain.adaptive_estimation import (
    AdaptiveEstimationConductor,
    ensure_connected,
    make_adaptive_result_key,
    within_deadline,
)
from app.domain.schemas import CacheSource, CallMetrics, EstimationRequest, EstimationResult, StreamUsage
from app.domain.validation import (
    ResultValidationError,
    apply_out_of_scope_filter,
    correction_message,
    validate_result,
    validate_text,
)
from app.foundation.guardrails.input import InputGuardrails
from app.foundation.llm import lifecycle
from app.foundation.llm.runtime_config import effective_settings, provider_for_model, request_settings
from app.foundation.llm.service import generate_from_prompts
from app.foundation.llm.wrapper import (
    Completion,
    generation_extras,
    generation_identity,
    openai_request_options,
    total_cost,
)
from app.foundation.prompts.loader import available_versions, render_estimation_prompt
from app.generation.cag.exact import CachedEstimation, EstimationCache, make_result_key
from app.generation.cag.semantic import SemanticCache

logger = structlog.get_logger(__name__)

# Máximo de caracteres de la respuesta inválida que se devuelven al modelo al pedir la corrección.
_PREVIOUS_ANSWER_LIMIT = 6000

Generator = Callable[[str, str], Awaitable[Completion]]


def _is_valid_text(text: str) -> bool:
    """Criterio de aceptación para la caché de completions: el texto supera la validación de negocio."""
    try:
        validate_text(text)
    except ResultValidationError:
        return False
    return True


@dataclass
class PipelineOutcome:
    result: EstimationResult
    prompt_version: str
    cached: bool
    cache_source: CacheSource = "none"
    model: str = ""
    provider: str = ""
    finish_reason: str = "stop"
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: int = 0
    attempts: int = 0
    completion_cache_hit: bool = False
    estimated_cost_usd: float | None = 0.0
    request_cost_usd: float | None = 0.0

    def metrics(self) -> CallMetrics:
        return CallMetrics(
            model=self.model,
            provider=self.provider,
            finish_reason=self.finish_reason,
            usage=StreamUsage(
                input_tokens=self.input_tokens,
                output_tokens=self.output_tokens,
                total_tokens=self.input_tokens + self.output_tokens,
            ),
            latency_ms=self.latency_ms,
            cache_hit=self.cached or self.completion_cache_hit,
            estimated_cost_usd=self.estimated_cost_usd,
            request_cost_usd=self.request_cost_usd,
        )


class EstimationPipeline:
    def __init__(
        self,
        settings: Settings,
        *,
        guardrails: InputGuardrails | None = None,
        exact_cache: EstimationCache | None = None,
        semantic_cache: SemanticCache | None = None,
        generate: Generator | None = None,
        adaptive: AdaptiveEstimationConductor | None = None,
    ):
        self.settings = settings
        self._adaptive = adaptive
        # Deadline taken by `check_input` at the entry of a streamed request, handed to the `run` that follows (one
        # pipeline instance serves one request).
        self._entry_deadline: float | None = None
        self.guardrails = guardrails or InputGuardrails(settings)
        self.exact_cache = exact_cache or EstimationCache(settings)
        self.semantic_cache = semantic_cache or SemanticCache(settings)
        self._generate = generate

    @staticmethod
    def validate_version(prompt_version: str) -> None:
        if prompt_version not in available_versions():
            raise HTTPException(
                status_code=422,
                detail=f"Unknown prompt_version. Available: {', '.join(available_versions())}",
            )

    async def check_input(self, request: EstimationRequest, prompt_version: str) -> None:
        """Versión y guardrails; el stream lo ejecuta antes de abrir la respuesta.

        Con el conductor adaptativo los guardrails (incluida la moderación, que llama a la red) cuentan dentro del
        plazo de
        la solicitud, que empieza aquí; `run` lo reutiliza sin reiniciarlo."""
        self.validate_version(prompt_version)
        if self._adaptive is None:
            await self.guardrails.check(request)
            return
        # The signature is unchanged on purpose (subclasses and test doubles override it): the deadline travels in the
        # instance, taken now for a streamed request or handed over by `run`.
        deadline_at = self._entry_deadline or self._adaptive.start_deadline()
        self._entry_deadline = deadline_at
        await within_deadline(self.guardrails.check(request), deadline_at)

    async def run(
        self, request: EstimationRequest, prompt_version: str, *, input_checked: bool = False
    ) -> PipelineOutcome:
        started = time.monotonic()
        # One budget from the entry of the request: guardrails and cache lookups count too (adaptive path only).
        deadline_at = None
        if self._adaptive is not None:
            # A streamed request already took its deadline in `check_input`: reuse it, never restart it.
            deadline_at = (self._entry_deadline if input_checked else None) or self._adaptive.start_deadline()
            self._entry_deadline = None
        if not input_checked:
            self._entry_deadline = deadline_at
            await self.check_input(request, prompt_version)
            self._entry_deadline = None

        # Los modelos en runtime se resuelven una vez por solicitud: la clave y la caché semántica usan el mismo modelo.
        if self._adaptive is not None and self.settings.langgraph_orchestration_enabled:
            resolved = await within_deadline(effective_settings(self.settings), deadline_at)
            async with request_settings(self.settings, resolved):
                return await self._run_resolved(request, prompt_version, started, deadline_at, resolved)
        settings = await effective_settings(self.settings)
        return await self._run_resolved(request, prompt_version, started, deadline_at, settings)

    async def _run_resolved(self, request, prompt_version, started, deadline_at, settings) -> PipelineOutcome:
        if self._adaptive is not None:
            adaptive_outcome = await self._run_adaptive(request, prompt_version, started, deadline_at)
            if adaptive_outcome is not None:
                return adaptive_outcome
        model = settings.effective_model()
        # El proveedor sale del MISMO destino que ejecuta el wrapper (un GPT bajo LLM_PROVIDER=anthropic es OpenAI).
        provider = provider_for_model(model, settings.llm_provider)
        identity = generation_identity(settings, model)
        # Destino efectivo retirado o incompatible: falla antes de leer cualquier caché de generación.
        params = openai_request_options(settings) if provider == "openai" else ()
        lifecycle.ensure_usable(provider, model, "text", params)
        key = make_result_key(request, prompt_version, provider, model, generation_extras(settings, model))
        raw = await self.exact_cache.get(key)
        entry = self._valid(CachedEstimation.parse(raw) if raw is not None else None, settings, identity)
        if entry is not None:
            logger.info("estimation_cache_hit", layer="exact", prompt_version=prompt_version)
            return self._cached(entry, prompt_version, started, "exact")

        entry = self._valid(await self.semantic_cache.lookup(request, prompt_version, identity), settings, identity)
        if entry is not None:
            await self.exact_cache.set(key, entry.cache_payload())
            return self._cached(entry, prompt_version, started, "semantic")

        outcome = await self._generate_validated(request, prompt_version, started, settings)
        entry = CachedEstimation(
            result=outcome.result, model=outcome.model, provider=outcome.provider, identity=identity
        )
        await self.exact_cache.set(key, entry.cache_payload())
        if identity == model:
            await self.semantic_cache.store(request, prompt_version, entry)
        else:  # opciones o fallback no históricos: la entrada se guarda bajo la misma identidad con la que se consulta
            await self.semantic_cache.store(request, prompt_version, entry, identity)
        return outcome

    async def _run_adaptive(
        self, request: EstimationRequest, prompt_version: str, started: float, deadline_at: float | None = None
    ) -> PipelineOutcome | None:
        """Adaptive conductor (Session 12) for ELIGIBLE requests; `None` means "follow the historical path".

        Guardrails already ran. The cache space is its own (configuration namespace in the key; there is no semantic
        layer), a hit runs no classification or loop, and only complete, non-abstaining results are stored.
        A failure is never turned into the historical path."""
        conductor = self._adaptive
        eligibility = conductor.check_eligibility(
            description_chars=len(request.description),
            has_reference_projects=bool(request.reference_projects),
            detail_level=request.detail_level,
            output_format=request.output_format,
        )
        if not eligibility.eligible:
            conductor.record_legacy(eligibility.reason)
            return None
        async with conductor.retrieval_snapshot(deadline_at):
            return await self._run_adaptive_eligible(request, prompt_version, started, deadline_at)

    async def _run_adaptive_eligible(
        self, request: EstimationRequest, prompt_version: str, started: float, deadline_at: float | None
    ) -> PipelineOutcome:
        conductor = self._adaptive
        active = self.settings.langgraph_orchestration_enabled
        namespace, key, entry = await within_deadline(
            self._read_adaptive_cache(request, prompt_version, active), deadline_at if active else None
        )
        if entry is not None:
            conductor.record_cache_hit("exact", strategy=entry.strategy)
            return self._cached(entry, prompt_version, started, "exact")
        # The semantic cache is deliberately NOT used on the adaptive path: a high similarity between two descriptions
        # does not guarantee the same scope (one more or one fewer component, another integration), and the lookup would
        # run before the router could see the scope. Only the exact cache (full-request key) serves adaptive results.

        run = await conductor.run(request.description, project=True, deadline_at=deadline_at)
        outcome = PipelineOutcome(
            result=run.result,
            prompt_version=prompt_version,
            cached=False,
            model=run.model,
            provider=run.provider,
            input_tokens=run.input_tokens,
            output_tokens=run.output_tokens,
            latency_ms=int((time.monotonic() - started) * 1000),
            attempts=sum(stage.calls for stage in run.usage_by_stage),
            completion_cache_hit=False,
            estimated_cost_usd=run.cost_usd,
            request_cost_usd=run.cost_usd,
        )
        if run.cacheable and (not active or run.provenance is not None):
            ensure_connected()
            entry = CachedEstimation(
                result=run.result,
                model=f"adaptive:{namespace[:16]}",
                provider=run.provider,
                strategy=run.strategy,
                executed_model=run.model,
                provenance=run.provenance,
            )
            await self.exact_cache.set(key, entry.cache_payload())
        return outcome

    async def _read_adaptive_cache(self, request, prompt_version, active):
        namespace = await self._adaptive.namespace()
        key = make_adaptive_result_key(request, prompt_version, namespace)
        raw = await self.exact_cache.get(key)
        entry = CachedEstimation.parse(raw) if raw is not None else None
        if not active:
            return namespace, key, self._valid(entry, self.settings)
        if entry is not None:
            try:
                validate_result(entry.result)
            except ResultValidationError:
                entry = None
        if entry is not None and not await self._adaptive.usable_result(entry.strategy, entry.provenance):
            entry = None
        return namespace, key, entry

    def _valid(
        self, entry: CachedEstimation | None, settings: Settings, identity: str | None = None
    ) -> CachedEstimation | None:
        """Un resultado cacheado que ya no cumple las reglas de negocio, o cuyo origen (modelo que lo generó) está
        retirado o es incompatible con las opciones vigentes, cuenta como fallo."""
        if entry is None:
            return None
        if identity is not None and entry.identity != identity:
            # CAG: sin identidad de generación verificable (entrada histórica) o de otra configuración: no se reutiliza.
            logger.info("cached_estimation_identity_mismatch", stamped=bool(entry.identity))
            return None
        # Entradas CAG: generadas con Chat Completions y las opciones vigentes. Entradas adaptativas (`executed_model`):
        # se desconoce el endpoint del modelo ejecutado, así que solo se exige que no esté retirado.
        chat = entry.provider == "openai" and not entry.executed_model
        params = openai_request_options(settings) if chat else {}
        for name in (entry.model, entry.executed_model):
            if name and lifecycle.problem(entry.provider, name, "text", params):
                logger.warning("cached_estimation_origin_unusable", model=name)
                return None
        try:
            validate_result(entry.result)
        except ResultValidationError:
            logger.warning("cached_estimation_invalid")
            return None
        return entry

    @staticmethod
    def _cached(entry: CachedEstimation, prompt_version: str, started: float, source: CacheSource) -> PipelineOutcome:
        return PipelineOutcome(
            result=entry.result,
            prompt_version=prompt_version,
            cached=True,
            cache_source=source,
            model=entry.executed_model or entry.model,
            provider=entry.provider,
            latency_ms=int((time.monotonic() - started) * 1000),
        )

    async def _complete(self, settings: Settings, system: str, user: str) -> Completion:
        """Generador por defecto: solo cachea completions válidas (validar antes de cachear), de modo
        que el reintento de corrección no reciba de la caché la misma respuesta inválida."""
        if self._generate is not None:
            return await self._generate(system, user)
        return await generate_from_prompts(system, user, accept=_is_valid_text, settings=settings)

    async def _generate_validated(
        self, request: EstimationRequest, prompt_version: str, started: float, settings: Settings
    ) -> PipelineOutcome:
        system, user = render_estimation_prompt(request, version=prompt_version)
        max_attempts = self.settings.validation_max_attempts
        completions: list[Completion] = []
        message = user
        for attempt in range(1, max_attempts + 1):
            completion = await self._complete(settings, system, message)
            completions.append(completion)
            try:
                result = apply_out_of_scope_filter(validate_text(completion.text))
            except ResultValidationError as exc:
                logger.warning(
                    "estimation_validation_failed",
                    attempt=attempt,
                    max_attempts=max_attempts,
                    prompt_version=prompt_version,
                    error=str(exc),
                )
                message = (
                    f"{user}\n\nRespuesta anterior:\n{completion.text[:_PREVIOUS_ANSWER_LIMIT]}\n\n"
                    f"{correction_message(str(exc))}"
                )
                continue
            return self._outcome(result, prompt_version, completions, started)
        logger.error("estimation_validation_exhausted", attempts=max_attempts, prompt_version=prompt_version)
        raise HTTPException(status_code=502, detail="LLM returned an invalid estimation")

    @staticmethod
    def _outcome(
        result: EstimationResult, prompt_version: str, completions: list[Completion], started: float
    ) -> PipelineOutcome:
        last = completions[-1]
        return PipelineOutcome(
            result=result,
            prompt_version=prompt_version,
            cached=False,
            model=last.model,
            provider=last.provider,
            finish_reason=last.finish_reason,
            input_tokens=sum(c.input_tokens for c in completions),
            output_tokens=sum(c.output_tokens for c in completions),
            latency_ms=int((time.monotonic() - started) * 1000),
            attempts=len(completions),
            completion_cache_hit=all(c.cache_hit for c in completions),
            estimated_cost_usd=total_cost([c.estimated_cost_usd for c in completions]),
            request_cost_usd=total_cost([c.request_cost_usd for c in completions]),
        )
