"""Typed state of the LangGraph estimation workflow (Session 13).

Only serializable, distilled data lives here (it is what the checkpointer persists): ids, names, hours and distances.
Clients, connections, sessions, the reference ledger, raw provider responses and embeddings never enter the state;
they live in the per-execution `RunContext`. `status` is internal: it is not part of any HTTP contract.
"""

from __future__ import annotations

import operator
from typing import Annotated, Literal, TypedDict

GraphStatus = Literal["validated", "needs_review"]


class RequirementsSummary(TypedDict):
    scope_status: str
    component_count: int
    independent_component_count: int
    integrations: list[str]
    needs_differentiated_retrieval: bool
    scope_uncertainty: str


class PlannedComponent(TypedDict):
    id: str
    name: str
    description: str


class BudgetMatch(TypedDict):
    """Minimal, serializable evidence of one retrieved reference (never its text): enough to interpret the estimate."""

    component_id: str
    source_id: int
    hours: float  # canonical hours of the ledger
    distance: float
    relevance_score: float | None
    budget_id: str | None
    document_id: int | None
    sector: str
    project_year: int


class EstimationState(TypedDict, total=False):
    transcript: str
    requirements: RequirementsSummary
    components: list[PlannedComponent]
    budget_matches: Annotated[list[BudgetMatch], operator.add]
    # Verified ids per component name (internal, needed between generate_estimate and validate_and_consolidate).
    selection: dict[str, list[int]]
    estimate: dict | None  # `Estimate.model_dump(mode="json")`
    status: GraphStatus
    errors: Annotated[list[str], operator.add]
