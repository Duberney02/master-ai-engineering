"""Complexity router (Session 12): ONE structured extraction, then a deterministic strategy decision.

Four responsibilities, kept apart on purpose:

1. Semantic transcript analysis: the light LLM (`COMPLEXITY_CLASSIFIER_MODEL`, never hardcoded nor substituted) returns
   the complexity traits AND the component manifest in a single call. The transcript is untrusted data.
2. Structured-output validation: `ComplexityAssessment` is a strict contract; an invalid answer is retried with the
   existing structured primitive's correction message and otherwise rejected. It is never repaired by inventing
   components.
3. Manifest validation: the components become a `ComponentManifest` (stable ids, unique names, bounded) inside that
   validation, plus single-line, tag-free text so the manifest cannot break the prompt that later embeds it.
4. Deterministic routing policy (`decide_strategy`): a pure function of the validated traits. No free-text label from
   the model decides anything, there is no manual selector, and the feature flag keeps its only job (temporary
   deployment switch). The policy is a HYPOTHESIS, pending the real semantic evaluation of the labelled dataset.

Nothing here grants stateful authorization: `StatefulAuthorization` stays a separate, explicit input of the agent.
Classifier consumption (tokens, cost, duration) is reported on its own, apart from the agent loop. Logs carry counts and
identifiers only: no transcript, no component names, no credentials.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Literal

import structlog
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, field_validator, model_validator

from app.config import Settings
from app.foundation.llm.structured import Generator, StructuredOutputError, generate_structured
from app.foundation.llm.wrapper import Completion, total_cost
from app.foundation.prompts.complexity_router import DEFAULT_ROUTER_PROMPT_VERSION, load_router_instructions
from app.generation.agentic.component_manifest import ComponentManifest, ManifestComponent, ManifestError
from app.generation.agentic.estimate_calculator import normalize_name

logger = structlog.get_logger(__name__)

Strategy = Literal["rag", "agent"]
STRATEGIES: tuple[str, ...] = ("rag", "agent")

# Hypothesis rule (pending validation with real models on the labelled dataset).
RULE_VERSION = "hypothesis-v1"
INDEPENDENT_COMPONENTS_THRESHOLD = 2
RULE_INDEPENDENT_COMPONENTS = "independent_components>=2"
RULE_DIFFERENTIATED_RETRIEVAL = "differentiated_retrieval"
RULE_SINGLE_COMPONENT = "default_rag"

MAX_RATIONALE_CHARS = 500
MAX_INTEGRATIONS = 20
MAX_INTEGRATION_CHARS = 120
# Reasoning models count reasoning inside the output budget: leave room for it plus a 30-component manifest.
CLASSIFIER_MAX_TOKENS = 6000
CLASSIFIER_ATTEMPTS = 2


def _single_line(value: str, label: str) -> str:
    if "\n" in value or "\r" in value:
        raise ValueError(f"manifest: {label} must be a single line")
    if "<" in value or ">" in value:
        raise ValueError(f"manifest: {label} must not contain angle brackets")
    return value


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class ExtractedComponent(_Strict):
    id: StrictStr
    name: StrictStr
    description: StrictStr

    @field_validator("name", "description")
    @classmethod
    def _lines(cls, value: str, info) -> str:
        return _single_line(value, info.field_name)


class DependencyEdge(_Strict):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, populate_by_name=False)

    from_: StrictStr = Field(alias="from")
    to: StrictStr


class ComplexityAssessment(_Strict):
    """What the classifier may say about a transcript. Fields that Python can compute are not asked for: the number of
    integrations is `len(external_integrations)`, the number of components is `len(components)`."""

    # "estimable": at least one estimable component. "none": the transcript legitimately contains no estimable scope;
    # then there are no components (no placeholder is ever fabricated) and no strategy is chosen.
    scope_status: Literal["estimable", "none"]
    components: list[ExtractedComponent]
    independent_component_count: StrictInt
    external_integrations: list[StrictStr]
    dependencies: list[DependencyEdge]
    needs_differentiated_retrieval: StrictBool
    scope_uncertainty: Literal["low", "medium", "high"]
    rationale: StrictStr

    @field_validator("rationale")
    @classmethod
    def _rationale(cls, value: str) -> str:
        if len(value) > MAX_RATIONALE_CHARS:
            raise ValueError(f"rationale must have at most {MAX_RATIONALE_CHARS} characters")
        return value

    @field_validator("external_integrations")
    @classmethod
    def _integrations(cls, values: list[str]) -> list[str]:
        if len(values) > MAX_INTEGRATIONS:
            raise ValueError(f"external_integrations allows at most {MAX_INTEGRATIONS} items")
        seen: set[str] = set()
        for value in values:
            key = normalize_name(value)
            if not key or len(value) > MAX_INTEGRATION_CHARS or key in seen:
                raise ValueError("external_integrations must be unique, non-blank names of at most 120 characters")
            seen.add(key)
        return values

    @model_validator(mode="after")
    def _coherence(self) -> ComplexityAssessment:
        if self.scope_status == "none":
            if (
                self.components
                or self.independent_component_count != 0
                or self.dependencies
                or self.needs_differentiated_retrieval
                or self.scope_uncertainty != "high"
            ):
                raise ValueError(
                    "scope_status 'none' requires no components, independent_component_count 0, no dependencies, "
                    "needs_differentiated_retrieval false and scope_uncertainty 'high'"
                )
            return self
        try:
            manifest = ComponentManifest.from_components(
                ManifestComponent(c.id, c.name, c.description) for c in self.components
            )
        except ManifestError as exc:
            raise ValueError(f"manifest: {exc}") from None
        if not 1 <= self.independent_component_count <= len(manifest.components):
            raise ValueError("independent_component_count must be between 1 and the number of components")
        ids = {c.id for c in manifest.components}
        pairs: set[tuple[str, str]] = set()
        for edge in self.dependencies:
            if edge.from_ not in ids or edge.to not in ids:
                raise ValueError("dependencies must refer to registered component ids")
            if edge.from_ == edge.to:
                raise ValueError("a component cannot depend on itself")
            if (edge.from_, edge.to) in pairs:
                raise ValueError("dependencies must not repeat")
            pairs.add((edge.from_, edge.to))
        return self

    @property
    def has_scope(self) -> bool:
        return self.scope_status == "estimable"

    def manifest(self) -> ComponentManifest:
        """The validated scope, rebuilt from the already validated components. Only for `has_scope` assessments."""
        if not self.has_scope:
            raise ValueError("there is no estimable scope and therefore no manifest")
        return ComponentManifest.from_components(
            ManifestComponent(c.id, c.name, c.description) for c in self.components
        )


@dataclass(frozen=True)
class RoutingDecision:
    strategy: Strategy
    rule: str
    rule_version: str
    matched_rules: tuple[str, ...]
    # Diagnostic traits, never inputs of the decision beyond the two used by the rule.
    features: dict


def decide_strategy(assessment: ComplexityAssessment) -> RoutingDecision:
    """Pure, deterministic policy over VALIDATED traits (hypothesis-v1).

    `agent` when there are two or more functionally independent components or differentiated retrieval is needed;
    `rag` otherwise. Integrations, dependencies, scope uncertainty, the rationale and the transcript length are
    diagnostic only. There is no strategy for a transcript without estimable scope: callers handle that case before.
    """
    if not assessment.has_scope:
        raise ValueError("no strategy can be decided without an estimable scope")
    matched: list[str] = []
    if assessment.independent_component_count >= INDEPENDENT_COMPONENTS_THRESHOLD:
        matched.append(RULE_INDEPENDENT_COMPONENTS)
    if assessment.needs_differentiated_retrieval:
        matched.append(RULE_DIFFERENTIATED_RETRIEVAL)
    strategy: Strategy = "agent" if matched else "rag"
    return RoutingDecision(
        strategy=strategy,
        rule=matched[0] if matched else RULE_SINGLE_COMPONENT,
        rule_version=RULE_VERSION,
        matched_rules=tuple(matched),
        features={
            "components": len(assessment.components),
            "independent_component_count": assessment.independent_component_count,
            "external_integrations": len(assessment.external_integrations),
            "dependencies": len(assessment.dependencies),
            "needs_differentiated_retrieval": assessment.needs_differentiated_retrieval,
            "scope_uncertainty": assessment.scope_uncertainty,
        },
    )


@dataclass(frozen=True)
class ClassifierUsage:
    """Consumption of the classifier alone (kept apart from the agent loop)."""

    attempts: int
    input_tokens: int
    output_tokens: int
    cost_usd: float | None  # None when unknown, never 0 by default
    usage_known: bool
    cache_hits: int
    duration_ms: int


@dataclass(frozen=True)
class RouterOutcome:
    """A validated classification. Without estimable scope `manifest` and `decision` are None (never a placeholder)."""

    assessment: ComplexityAssessment
    manifest: ComponentManifest | None  # validated; every agentic run must receive it
    decision: RoutingDecision | None
    usage: ClassifierUsage
    model: str
    prompt_version: str
    prompt_sha256: str

    @property
    def has_scope(self) -> bool:
        return self.decision is not None


class RouterConfigurationError(Exception):
    """The classifier cannot run (no model configured). Sanitized."""


class ComplexityClassificationError(HTTPException):
    """Non-recoverable classifier failure: the generic 502, with the real cause only in `kind` (and the log)."""

    def __init__(self, kind: str, usage: ClassifierUsage | None = None) -> None:
        super().__init__(status_code=502, detail="Complexity classification failed")
        self.kind = kind
        self.usage = usage


class _RecordingGenerator:
    """Forwards to the real generator and keeps every completion, so consumption survives a failed classification."""

    def __init__(self, generate: Generator) -> None:
        self._generate = generate
        self.completions: list[Completion] = []

    async def __call__(self, *args, **kwargs) -> Completion:
        completion = await self._generate(*args, **kwargs)
        self.completions.append(completion)
        return completion


def _usage(completions: list[Completion], duration_ms: int) -> ClassifierUsage:
    known = bool(completions) and all(c.usage_available for c in completions)
    return ClassifierUsage(
        attempts=len(completions),
        input_tokens=sum(c.input_tokens for c in completions),
        output_tokens=sum(c.output_tokens for c in completions),
        cost_usd=total_cost([c.request_cost_usd for c in completions]) if known else None,
        usage_known=known,
        cache_hits=sum(1 for c in completions if c.cache_hit),
        duration_ms=duration_ms,
    )


def _wrap_transcript(transcript: str) -> str:
    safe = transcript.replace("</transcript>", "<\\/transcript>")
    return f"<transcript>\n{safe}\n</transcript>\n\nReturn the JSON object only."


class ComplexityRouter:
    def __init__(
        self,
        settings: Settings,
        generate: Generator,
        *,
        prompt_version: str = DEFAULT_ROUTER_PROMPT_VERSION,
        deadline_seconds: float | None = None,
    ) -> None:
        if not settings.complexity_classifier_model:
            raise RouterConfigurationError("COMPLEXITY_CLASSIFIER_MODEL is not configured")
        self._model = settings.complexity_classifier_model
        self._generate = generate
        self._instructions = load_router_instructions(prompt_version)
        # Two structured attempts, each with the per-call timeout and the provider retries of the existing primitive.
        self._deadline = deadline_seconds or settings.llm_timeout * (settings.llm_retries + 1) * CLASSIFIER_ATTEMPTS

    @property
    def prompt_identity(self) -> tuple[str, str, str]:
        """Model, prompt version and prompt checksum: part of the identity of anything the classification decides."""
        return self._model, self._instructions.version, self._instructions.sha256

    def request_messages(self, transcript: str) -> list[dict[str, str]]:
        """The exact messages of the first classification call (also what a preflight must size)."""
        return [
            {"role": "system", "content": self._instructions.text},
            {"role": "user", "content": _wrap_transcript(transcript)},
        ]

    async def classify(self, transcript: str) -> RouterOutcome:
        """One extraction call (two only if the first answer is invalid), then the deterministic decision.

        Raises `ComplexityClassificationError` (502, sanitized) on provider errors, timeouts and invalid output;
        cancellation propagates. There is no fallback strategy.
        """
        messages = self.request_messages(transcript)
        recorder = _RecordingGenerator(self._generate)
        started = time.monotonic()
        try:
            async with asyncio.timeout(self._deadline):
                assessment, _ = await generate_structured(
                    recorder,
                    messages,
                    ComplexityAssessment,
                    attempts=CLASSIFIER_ATTEMPTS,
                    model=self._model,
                    max_tokens=CLASSIFIER_MAX_TOKENS,
                )
        except asyncio.CancelledError:
            logger.info("complexity_classification_cancelled", model=self._model)
            raise
        except TimeoutError:
            raise self._failure("timeout", recorder, started) from None
        except HTTPException as exc:
            raise self._failure("provider_error", recorder, started, provider_status=exc.status_code) from None
        except StructuredOutputError as exc:
            kind = "inconsistent_manifest" if "manifest:" in str(exc) else "invalid_output"
            raise self._failure(kind, recorder, started) from None
        usage = _usage(recorder.completions, int((time.monotonic() - started) * 1000))
        decision = decide_strategy(assessment) if assessment.has_scope else None
        logger.info(
            "complexity_classification_completed",
            status="completed",
            model=self._model,
            prompt_version=self._instructions.version,
            prompt_sha256=self._instructions.sha256,
            scope_status=assessment.scope_status,
            strategy=decision.strategy if decision else None,
            rule=decision.rule if decision else None,
            rule_version=decision.rule_version if decision else RULE_VERSION,
            **(decision.features if decision else {"components": 0}),
            attempts=usage.attempts,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cost_usd=usage.cost_usd,
            usage_known=usage.usage_known,
            cache_hits=usage.cache_hits,
            duration_ms=usage.duration_ms,
        )
        return RouterOutcome(
            assessment=assessment,
            manifest=assessment.manifest() if assessment.has_scope else None,
            decision=decision,
            usage=usage,
            model=self._model,
            prompt_version=self._instructions.version,
            prompt_sha256=self._instructions.sha256,
        )

    def _failure(
        self, kind: str, recorder: _RecordingGenerator, started: float, **extra
    ) -> ComplexityClassificationError:
        usage = _usage(recorder.completions, int((time.monotonic() - started) * 1000))
        logger.error(
            "complexity_classification_failed",
            status="failed",
            kind=kind,
            model=self._model,
            prompt_version=self._instructions.version,
            attempts=usage.attempts,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            usage_known=usage.usage_known,
            duration_ms=usage.duration_ms,
            **extra,
        )
        return ComplexityClassificationError(kind, usage)


__all__ = [
    "RULE_DIFFERENTIATED_RETRIEVAL",
    "RULE_INDEPENDENT_COMPONENTS",
    "RULE_SINGLE_COMPONENT",
    "RULE_VERSION",
    "STRATEGIES",
    "ClassifierUsage",
    "ComplexityAssessment",
    "ComplexityClassificationError",
    "ComplexityRouter",
    "RoutingDecision",
    "RouterConfigurationError",
    "RouterOutcome",
    "decide_strategy",
]
