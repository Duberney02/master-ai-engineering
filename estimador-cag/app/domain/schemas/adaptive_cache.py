"""Procedencia interna de resultados adaptativos con identidad s13-v2."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.foundation.llm.wrapper import Completion


class GenerationDestination(BaseModel):
    provider: Literal["openai", "anthropic"]
    model: str = Field(min_length=1)
    options: dict[str, bool | int | float | str]


class GenerationUsage(BaseModel):
    """Uso de la respuesta final. En un acierto local los tokens son históricos."""

    model_config = ConfigDict(strict=True, allow_inf_nan=False)

    status: Literal["measured", "unknown", "local_cache"]
    input_tokens: int | None = Field(ge=0)
    output_tokens: int | None = Field(ge=0)
    request_cost_usd: float | None = Field(ge=0)

    @model_validator(mode="after")
    def check_measurement(self) -> "GenerationUsage":
        if self.status == "unknown":
            if any(value is not None for value in (self.input_tokens, self.output_tokens, self.request_cost_usd)):
                raise ValueError("El uso desconocido carece de mediciones")
        elif self.input_tokens is None or self.output_tokens is None:
            raise ValueError("Faltan los tokens observados")
        if self.status == "local_cache" and self.request_cost_usd != 0.0:
            raise ValueError("El acierto local tiene coste cero para la solicitud")
        return self

    @classmethod
    def from_completion(cls, completion: Completion) -> "GenerationUsage":
        if not completion.usage_available:
            return cls(status="unknown", input_tokens=None, output_tokens=None, request_cost_usd=None)
        return cls(
            status="local_cache" if completion.cache_hit else "measured",
            input_tokens=completion.input_tokens,
            output_tokens=completion.output_tokens,
            request_cost_usd=0.0 if completion.cache_hit else completion.request_cost_usd,
        )


class AdaptiveProvenance(BaseModel):
    strategy: Literal["agent", "rag"]
    requested: GenerationDestination
    effective: GenerationDestination
    reported_model: str | None = None
    usage: GenerationUsage
