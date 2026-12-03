"""Definitions and argument contracts of the two agent tools (Session 12).

`search_budgets` retrieves historical budget components; `calculate_estimate` computes hours deterministically from
the evidence of this run. There is NO third tool: validating the estimate belongs to the conductor, not to the model.

Schemas follow the flat Responses API format with `strict: true`: closed objects, every property required, optional
arguments as `["<type>", "null"]`. Strict mode keeps the schema simple on purpose; structural and semantic validation
happens in Python (pydantic models below), never delegated to the model.
"""

from __future__ import annotations

import copy
import math
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Annotated, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt, StrictStr, field_validator, model_validator

from app.foundation.llm.responses import function_tool
from app.generation.agentic.reference_ledger import ReferenceHit

SEARCH_BUDGETS = "search_budgets"
CALCULATE_ESTIMATE = "calculate_estimate"
TOOL_NAMES = (SEARCH_BUDGETS, CALCULATE_ESTIMATE)

# Closed set of semantic hints. It enriches the query text; it is NOT a filter (no component type column exists).
COMPONENT_TYPES = ("backend", "integration", "mobile", "analytics", "frontend", "infrastructure", "other")
# The granularity of the agent: whole budget components. Task-level chunks (`historical_task`) are never mixed in.
BUDGET_COMPONENT_CHUNK_TYPE = "budget_component"

MAX_QUERY_CHARS = 2000
MIN_QUERY_CHARS = 3
MAX_NAME_CHARS = 120
MAX_SECTORS = 20
MAX_SECTOR_CHARS = 60
MAX_LISTED_SECTORS = 50  # bound of the valid-sector list shown to the model
MAX_COMPONENTS = 30
MAX_REFERENCES_PER_COMPONENT = 30
MIN_YEAR, MAX_YEAR = 1990, 2100  # bounds of RetrievalRequest.project_year_*

_SEARCH_PARAMETERS = {
    "type": "object",
    "properties": {
        "query": {
            "type": "string",
            "description": "Specific search text for ONE component (not the whole transcript).",
        },
        "component_name": {
            "type": ["string", "null"],
            "description": "Name of the component being estimated; results can only be cited by that component.",
        },
        "component_type": {
            "type": ["string", "null"],
            "enum": [*COMPONENT_TYPES, None],
            "description": "Semantic hint added to the query. It is NOT an exact filter.",
        },
        "date_range": {
            "type": ["object", "null"],
            "properties": {
                "from": {"type": ["string", "null"], "description": "ISO date YYYY-MM-DD; only the year is used."},
                "to": {"type": ["string", "null"], "description": "ISO date YYYY-MM-DD; only the year is used."},
            },
            "required": ["from", "to"],
            "additionalProperties": False,
            "description": "Project years to search. Annual precision: whole calendar years, not days.",
        },
        "sectors": {
            "type": ["array", "null"],
            "items": {"type": "string"},
            "description": (
                "Optional client-sector filter. Each value must be one of the sectors that exist in the corpus; an "
                "unknown value is rejected with the list of valid ones. Use null when unsure."
            ),
        },
    },
    "required": ["query", "component_name", "component_type", "date_range", "sectors"],
    "additionalProperties": False,
}

_CALCULATE_PARAMETERS = {
    "type": "object",
    "properties": {
        "components": {
            "type": "array",
            "description": "Every component of the project. Use empty lists for a component without references.",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Component name, the same used in search_budgets."},
                    "reference_amounts": {
                        "type": "array",
                        "items": {"type": "number"},
                        "description": "Engineer-hours of each reference, copied exactly from search_budgets.",
                    },
                    "source_ids": {
                        "type": "array",
                        "items": {"type": "integer"},
                        "description": "source_id of each reference, in the same order and length.",
                    },
                },
                "required": ["name", "reference_amounts", "source_ids"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["components"],
    "additionalProperties": False,
}

_DESCRIPTIONS = {
    SEARCH_BUDGETS: (
        "Search historical budget components (hybrid retrieval over past projects). Returns references with source_id, "
        "engineer-hours and distance. Call it once per component with a specific query."
    ),
    CALCULATE_ESTIMATE: (
        "Compute engineer-hours per component deterministically from retrieved references: median plus a fixed 15% "
        "contingency. Amounts must match the hours returned by search_budgets; components without references are "
        "reported as unbudgeted (effort unknown, not zero)."
    ),
}


def tool_definitions() -> list[dict]:
    """Fresh copies of the two flat strict tool definitions."""
    return [
        function_tool(SEARCH_BUDGETS, _DESCRIPTIONS[SEARCH_BUDGETS], copy.deepcopy(_SEARCH_PARAMETERS)),
        function_tool(CALCULATE_ESTIMATE, _DESCRIPTIONS[CALCULATE_ESTIMATE], copy.deepcopy(_CALCULATE_PARAMETERS)),
    ]


def _clean(value: str, field_name: str, max_chars: int) -> str:
    text = value.strip()
    if not text:
        raise ValueError(f"{field_name} must not be blank")
    if len(text) > max_chars:
        raise ValueError(f"{field_name} must have at most {max_chars} characters")
    return text


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _parse_date(value: str | None, name: str) -> date | None:
    if value is None:
        return None
    if not _ISO_DATE.match(value):
        raise ValueError(f"{name} must be an ISO date YYYY-MM-DD")
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"{name} must be a valid calendar date") from None
    if not MIN_YEAR <= parsed.year <= MAX_YEAR:
        raise ValueError(f"{name} year must be between {MIN_YEAR} and {MAX_YEAR}")
    return parsed


class DateRange(_Strict):
    """Annual precision: only the years of `from` and `to` reach the retriever."""

    from_: StrictStr | None = Field(alias="from")
    to: StrictStr | None

    @model_validator(mode="after")
    def _check(self) -> DateRange:
        start, end = _parse_date(self.from_, "from"), _parse_date(self.to, "to")
        if start is None and end is None:
            raise ValueError("date_range needs 'from' or 'to'; send null for no date filter")
        if start is not None and end is not None and start > end:
            raise ValueError("'from' must not be after 'to'")
        return self

    @property
    def year_min(self) -> int | None:
        parsed = _parse_date(self.from_, "from")
        return parsed.year if parsed else None

    @property
    def year_max(self) -> int | None:
        parsed = _parse_date(self.to, "to")
        return parsed.year if parsed else None


class SearchBudgetsArgs(_Strict):
    query: StrictStr
    component_name: StrictStr | None
    component_type: (
        Literal["backend", "integration", "mobile", "analytics", "frontend", "infrastructure", "other"] | None
    )
    date_range: DateRange | None
    sectors: list[StrictStr] | None

    @field_validator("query")
    @classmethod
    def _query(cls, value: str) -> str:
        text = _clean(value, "query", MAX_QUERY_CHARS)
        if len(text) < MIN_QUERY_CHARS:
            raise ValueError(f"query must have at least {MIN_QUERY_CHARS} characters")
        return text

    @field_validator("component_name")
    @classmethod
    def _component_name(cls, value: str | None) -> str | None:
        return None if value is None else _clean(value, "component_name", MAX_NAME_CHARS)

    @field_validator("sectors")
    @classmethod
    def _sectors(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        if not value or len(value) > MAX_SECTORS:
            raise ValueError(f"sectors must have between 1 and {MAX_SECTORS} items (or be null)")
        cleaned = [_clean(item, "sector", MAX_SECTOR_CHARS) for item in value]
        if len(set(cleaned)) != len(cleaned):
            raise ValueError("sectors must not repeat")
        return cleaned


Hours = Annotated[StrictInt | StrictFloat, Field()]


class CalculationComponentArgs(_Strict):
    name: StrictStr
    reference_amounts: list[Hours]
    source_ids: list[StrictInt]

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        return _clean(value, "name", MAX_NAME_CHARS)

    @field_validator("reference_amounts")
    @classmethod
    def _amounts(cls, values: list[float]) -> list[float]:
        if len(values) > MAX_REFERENCES_PER_COMPONENT:
            raise ValueError(f"at most {MAX_REFERENCES_PER_COMPONENT} references per component")
        if any(not math.isfinite(v) for v in values):
            raise ValueError("reference_amounts must be finite")
        return values

    @field_validator("source_ids")
    @classmethod
    def _ids(cls, values: list[int]) -> list[int]:
        if len(values) > MAX_REFERENCES_PER_COMPONENT:
            raise ValueError(f"at most {MAX_REFERENCES_PER_COMPONENT} references per component")
        return values


class CalculateEstimateArgs(_Strict):
    components: list[CalculationComponentArgs]

    @field_validator("components")
    @classmethod
    def _components(cls, values: list[CalculationComponentArgs]) -> list[CalculationComponentArgs]:
        if not values or len(values) > MAX_COMPONENTS:
            raise ValueError(f"components must have between 1 and {MAX_COMPONENTS} items")
        return values


# --- retrieval port (implemented in `domain/`, so this layer never imports the RAG code) -----------------------


class ReferenceSearchError(Exception):
    """The retrieval backend failed. Sanitized by construction: it carries no provider or SQL detail."""


@dataclass(frozen=True)
class SearchSpec:
    query: str
    component_name: str | None = None
    component_type: str | None = None
    project_year_min: int | None = None
    project_year_max: int | None = None
    sectors: tuple[str, ...] | None = None
    # A sector restriction that came from the user/system, not from the model's own choice. It is never relaxed.
    # Nothing sets it today (the agent chooses its own filters); it exists so that a future mandatory constraint
    # cannot be dropped by the bounded recovery.
    sectors_mandatory: bool = False


@dataclass(frozen=True)
class SearchOutcome:
    hits: tuple[ReferenceHit, ...]
    # Effective retrieval parameters and filters, reported back to the model and to the trace.
    applied: dict = field(default_factory=dict)
    retrieved: int = 0
    excluded_without_usable_hours: int = 0
    excluded_other_granularity: int = 0


class ReferenceSearcher(Protocol):
    async def search(self, spec: SearchSpec) -> SearchOutcome: ...


class SectorCatalog(Protocol):
    """Optional capability of a searcher: the sector values that exist in the searched corpus (no LLM involved)."""

    async def available_sectors(self) -> tuple[str, ...]: ...
