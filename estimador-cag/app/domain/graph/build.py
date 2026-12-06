"""Construction of the sequential estimation graph (Session 13).

START -> extract_requirements -> classify_components -> search_budgets -> generate_estimate ->
validate_and_consolidate -> END. Plain `add_node` and `add_edge`: no conditional edges, no fan-out. The compiled graph
is stateless (dependencies are injected, per-run resources travel in the run config) and is built once in the
`lifespan`.
"""

from __future__ import annotations

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph

from app.domain.graph.nodes import NODE_NAMES, GraphDeps, make_nodes
from app.domain.graph.state import EstimationState


def build_graph(checkpointer: BaseCheckpointSaver, deps: GraphDeps):
    nodes = make_nodes(deps)
    builder = StateGraph(EstimationState)
    for name in NODE_NAMES:
        builder.add_node(name, nodes[name])
    builder.add_edge(START, NODE_NAMES[0])
    for current, following in zip(NODE_NAMES, NODE_NAMES[1:], strict=False):
        builder.add_edge(current, following)
    builder.add_edge(NODE_NAMES[-1], END)
    return builder.compile(checkpointer=checkpointer)
