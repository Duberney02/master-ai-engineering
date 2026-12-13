"""Clasificación única, mapa de esfuerzo y etapa de estructura de Refined (B02, R03, SR-D04).

* `classify_transcript` hace UNA clasificación lógica con salida estructurada: complejidad `low`/`medium`/`high` y
  brief reformulado convertible a `EstimationQuery`. El grafo la entrega a estructura mediante `Command`; estructura no
  vuelve a clasificar ni a reformular.
* `EffortMap` traduce la complejidad en el `reasoning_effort` que recibe la etapa de estructura. El adaptador lo
  aplica al destino efectivo y F10 lo valida ANTES de leer la caché de generación o despachar: una combinación
  incompatible falla con `ModelUnavailable` sin sustituir el modelo.
* `make_structure_step` reutiliza la generación histórica de módulos y tareas sin horas (`generate_structure`).

Errores saneados: `RefinedGenerationError` no conserva el texto del proveedor ni de la transcripción.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from pydantic import BaseModel, ConfigDict

from app.config import ReasoningEffortSetting
from app.domain.refined.state import Complexity
from app.foundation.llm.lifecycle import ModelUnavailable
from app.foundation.llm.structured import Generator, generate_structured
from app.foundation.prompts.loader import render_rag_template
from app.generation.rag.errors import GenerationError
from app.generation.rag.schemas import EstimationQuery, StructureResult
from app.generation.rag.structure import generate_structure

_CLASSIFICATION_MAX_TOKENS = 1000


class RefinedGenerationError(RuntimeError):
    """Fallo saneado de una etapa generativa de Refined. `kind` es legible por máquina y sin contenido."""

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


class RefinedClassification(BaseModel):
    """Salida estructurada de la clasificación: complejidad y brief tipado (sin campos extra)."""

    model_config = ConfigDict(extra="forbid")

    complexity: Complexity
    brief: EstimationQuery


class EffortMap(BaseModel):
    """Esfuerzo de razonamiento de la etapa de estructura por complejidad. Valores validados contra la configuración."""

    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    low: ReasoningEffortSetting = "low"
    medium: ReasoningEffortSetting = "medium"
    high: ReasoningEffortSetting = "high"

    def effort_for(self, complexity: Complexity) -> ReasoningEffortSetting:
        return getattr(self, complexity)


ClassifyStep = Callable[[str], Awaitable[RefinedClassification]]
StructureStep = Callable[[EstimationQuery, ReasoningEffortSetting], Awaitable[StructureResult]]


def build_classification_messages(transcript: str) -> list[dict[str, str]]:
    system = render_rag_template("refined_classification", "system", {})
    user = render_rag_template("refined_classification", "user", {"transcript": transcript})
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


async def classify_transcript(
    transcript: str, *, generate: Generator, model: str | None = None
) -> RefinedClassification:
    """Una clasificación estructurada (con la corrección en conversación de `generate_structured`)."""
    options: dict = {"max_tokens": _CLASSIFICATION_MAX_TOKENS}
    if model:
        options["model"] = model
    try:
        classification, _ = await generate_structured(
            generate, build_classification_messages(transcript), RefinedClassification, **options
        )
    except ModelUnavailable:
        raise
    except Exception as exc:
        raise RefinedGenerationError("classification_failed") from exc
    return classification


def make_classify_step(generate: Generator, model: str | None = None) -> ClassifyStep:
    async def classify(transcript: str) -> RefinedClassification:
        return await classify_transcript(transcript, generate=generate, model=model)

    return classify


def make_structure_step(generate: Generator, model: str | None = None) -> StructureStep:
    """Estructura histórica con el esfuerzo resuelto por complejidad. F10 se propaga como `ModelUnavailable`."""

    async def structure(query: EstimationQuery, reasoning_effort: ReasoningEffortSetting) -> StructureResult:
        try:
            return await generate_structure(query, generate=generate, model=model, reasoning_effort=reasoning_effort)
        except GenerationError as exc:
            if isinstance(exc.__cause__, ModelUnavailable):
                raise exc.__cause__ from None
            raise RefinedGenerationError("structure_failed") from exc

    return structure
