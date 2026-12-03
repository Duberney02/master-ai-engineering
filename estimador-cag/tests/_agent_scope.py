"""Helpers shared by the Session 12 group 6 tests: a scripted agent run over explicit test manifests.

The manifests here are EXPLICIT TEST DATA. A real acceptance run must derive the inventory from the transcript, not
receive the expected components as a predefined answer. Fakes check engineering contracts, not semantic quality.
"""

import json

from app.config import Settings
from app.foundation.llm.responses import ResponsesClient
from app.generation.agentic.component_manifest import ComponentManifest, ManifestComponent
from app.generation.agentic.estimation_agent import EstimationAgent, StatefulAuthorization
from app.generation.agentic.estimation_tools import SearchOutcome
from app.generation.agentic.reference_ledger import ReferenceHit
from tests._agent_fakes import FakeResponsesClient, function_call_item, make_response, message_item

PRICES = {"gpt-5": {"input": 1.25, "cached_input": 0.125, "output": 10.0}}
AUTH = StatefulAuthorization("synthetic", "owner-authorization-test")
TRANSCRIPT = "Test transcript: a business backend, a SAP integration, a mobile app and an analytics dashboard."

BACKEND, SAP, MOBILE, ANALYTICS = "Business backend", "SAP integration", "Mobile application", "Analytics dashboard"


def manifest_of(*names: str) -> ComponentManifest:
    return ComponentManifest.from_components(
        ManifestComponent(id=n.lower().split()[0], name=n, description=f"Scope of the {n.lower()}.") for n in names
    )


FULL = manifest_of(BACKEND, SAP, MOBILE, ANALYTICS)


def settings(**kw) -> Settings:
    base = {"agent_model": "gpt-5", "model_prices": PRICES}
    return Settings(llm_provider="openai", openai_api_key="sk-test", _env_file=None, **{**base, **kw})


def ref(source_id: int, hours: float, label: str, budget: str | None = None) -> ReferenceHit:
    hours_text = int(hours) if float(hours).is_integer() else hours
    return ReferenceHit(
        source_id=source_id,
        hours=hours,
        budget_id=budget or f"BUD-T-{source_id:03d}",
        document_id=source_id * 10,
        sector="finance",
        project_year=2024,
        distance=0.2,
        content=f"[Project: synthetic]\nComponent: {label}\nDescription: test\nEstimated hours: {hours_text}",
        component_label=label,
    )


class Searcher:
    def __init__(self, by_component: dict[str, list[ReferenceHit]]):
        self.by_component = by_component

    async def search(self, spec):
        hits = self.by_component.get(spec.component_name, [])
        return SearchOutcome(hits=tuple(hits), retrieved=len(hits))


def search_call(component: str, call_id: str, query: str | None = None):
    args = {
        "query": query or f"{component} historical budget",
        "component_name": component,
        "component_type": None,
        "date_range": None,
        "sectors": None,
    }
    return function_call_item("search_budgets", json.dumps(args), call_id=call_id, item_id=f"fc_{call_id}")


def calc_call(call_id: str, *components):
    payload = {"components": [{"name": n, "reference_amounts": a, "source_ids": s} for n, a, s in components]}
    return function_call_item("calculate_estimate", json.dumps(payload), call_id=call_id, item_id=f"fc_{call_id}")


def resp(output, n, **kw):
    kw.setdefault("input_tokens", 1000)
    kw.setdefault("output_tokens", 500)
    return make_response(output, response_id=f"resp_{n}", **kw)


def standard_script(refs: dict[str, list[ReferenceHit]], manifest: ComponentManifest, narrative="Done."):
    """Search every planned component once, calculate with every reference found, then finish."""
    searches = [search_call(c.name, f"s{i}") for i, c in enumerate(manifest.components)]
    components = [
        (c.name, [h.hours for h in refs.get(c.name, [])], [h.source_id for h in refs.get(c.name, [])])
        for c in manifest.components
    ]
    return [
        resp(searches, 1),
        resp([calc_call("calc", *components)], 2),
        resp([message_item(narrative)], 3),
    ]


async def run_agent(script, refs, manifest=FULL, *, with_manifest=True, **kw):
    cfg = settings(**kw)
    fake = FakeResponsesClient(script)
    agent = EstimationAgent(cfg, ResponsesClient(cfg, client=fake), Searcher(refs))
    return await agent.run(TRANSCRIPT, authorization=AUTH, manifest=manifest if with_manifest else None)


BACKEND_REFS = [ref(1, 940, "Auth service"), ref(2, 1150, "Ledger service")]
ANALYTICS_REFS = [ref(3, 60, "Dashboard")]
REFS_PARTIAL = {BACKEND: BACKEND_REFS, ANALYTICS: ANALYTICS_REFS}
