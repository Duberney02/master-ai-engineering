"""Caché exacta de resultados validados: clave SHA-256 de solicitud, versión de prompt, proveedor y modelo."""

import structlog
from pydantic import BaseModel, ValidationError, field_serializer

from app.domain.schemas.adaptive_cache import AdaptiveProvenance
from app.domain.schemas.project_estimation import EstimationRequest, EstimationResult
from app.foundation.llm.cache import EstimationCache, digest, make_key

logger = structlog.get_logger(__name__)


def make_result_key(
    request: EstimationRequest, prompt_version: str, provider: str, model: str, options: dict | None = None
) -> str:
    """Clave de la caché exacta de resultados validados (distinta de la de completions).

    `options` son los parámetros efectivos que NO son los históricos (`LLM_SEND_TEMPERATURE=false`,
    `LLM_REASONING_EFFORT`): solo entran en la clave cuando existen, de modo que la clave histórica no cambia."""
    payload = {
        "request": request.model_dump(mode="json"),
        "prompt_version": prompt_version,
        "provider": provider,
        "model": model,
    }
    if options:
        payload["options"] = options
    return "estimation:v2:" + digest(payload)


class CachedEstimation(BaseModel):
    """Resultado validado que comparten la caché exacta y la semántica."""

    result: EstimationResult
    model: str = ""
    provider: str = ""
    # Adaptive entries only (empty for the CAG path): the strategy that produced it and the model that executed it
    # (`model` then carries the adaptive cache namespace tag, so entries of different configurations never mix).
    strategy: str = ""
    executed_model: str = ""
    # CAG entries: identity of the generation that produced it (model + non-historical options + fallback). Entries
    # written before this field existed have none: their configuration cannot be verified, so they are not reused.
    identity: str = ""
    provenance: object | None = None

    @field_serializer("provenance")
    def _serialize_provenance(self, value):
        return value.model_dump(mode="json") if isinstance(value, AdaptiveProvenance) else value

    def cache_payload(self) -> dict:
        return self.model_dump(mode="json", exclude={"provenance"} if self.provenance is None else None)

    @classmethod
    def parse(cls, raw: object) -> "CachedEstimation | None":
        try:
            return cls.model_validate(raw)
        except ValidationError:
            logger.warning("cache_payload_invalid")
            return None


__all__ = ["CachedEstimation", "EstimationCache", "make_key", "make_result_key"]
