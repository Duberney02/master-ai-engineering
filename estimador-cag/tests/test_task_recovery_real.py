"""Real mode of the task recovery harness (Session 12 refined, group 9A). OFFLINE: no connection is ever opened.

Provider, ingestion API and model metadata are doubles or `httpx.MockTransport`s. These tests prove the gates, the
ordering, the evidence and the accounting of the real mode; the real run itself (9B) needs the owner's authorization.
"""

import asyncio
import copy
import hashlib
import json
import socket
import sys
from pathlib import Path

import httpx
import openai
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import run_task_recovery_s12 as harness  # noqa: E402
import task_recovery_real as real  # noqa: E402
from build_task_corpus import generate_corpus  # noqa: E402

from app.config import Settings  # noqa: E402
from app.domain.task_recovery import TaskRecoveryConductor  # noqa: E402
from app.foundation.llm.responses import ResponsesClient  # noqa: E402
from app.generation.agentic.estimation_agent import StatefulAuthorization  # noqa: E402
from app.generation.rag.task_hours import TaskHoursEstimator  # noqa: E402
from tests._agent_fakes import (  # noqa: E402
    FakeResponsesClient,
    HangingResponsesClient,
    function_call_item,
    make_response,
)

PRICES = {"gpt-5": {"input": 1.25, "cached_input": 0.125, "output": 10.0}}
ENV = {
    "DEMO_COMPOSE_PROJECT": "demo-s12r-i16",
    "DATABASE_URL": "postgresql+asyncpg://user:pw@postgres:5432/estimator",
    "REDIS_URL": "redis://redis:6379/0",
}
GOOD_AUTH = {
    "economic": {
        "reference": "owner-economic-test",
        "max_total_usd": 0.50,
        "scenario_sha256": real.FROZEN_SCENARIO_SHA256,
        "model": "gpt-5",
    },
    "ingest": {
        "reference": "owner-ingest-test",
        "compose_project": "demo-s12r-i16",
        "corpus": "synthetic-task-corpus",
        "seed": 90,
        "projects": 60,
    },
    "storage": {"reference": "owner-storage-test", "data_context": "synthetic"},
}


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Any outgoing connection or name resolution fails the test (the event loop's own socketpair is unaffected)."""

    def refuse(*a, **k):
        raise AssertionError("an offline test tried to reach the network")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


def profile_settings(**kw) -> Settings:
    values = {**real.PROFILE, **kw}
    return Settings(
        llm_provider="openai", openai_api_key="sk-test-secret", _env_file=None, model_prices=PRICES, **values
    )


class Calls:
    def __init__(self):
        self.order: list[str] = []
        self.built_settings: list = []
        self.client = None
        self.authorizations: list = []


def sim_builder(calls: Calls, client_factory=None):
    def build(run_settings, meter):
        calls.order.append("build")
        calls.built_settings.append(run_settings)
        _, meta = harness.load_scenario("aligned")
        retriever = harness.LexicalSimRetriever(generate_corpus())
        calls.client = client_factory(meta) if client_factory else harness.policy_client(meta)
        conductor = TaskRecoveryConductor(
            run_settings,
            TaskHoursEstimator(run_settings, retriever),
            retriever,
            ResponsesClient(run_settings, client=calls.client),
        )
        original = conductor.recover

        async def spy(modules, **kw):
            calls.order.append("recover")
            calls.authorizations.append(kw.get("authorization"))
            return await original(modules, **kw)

        conductor.recover = spy
        return conductor

    return build


def make_deps(calls=None, *, settings=None, env=None, probe=None, ingest=None, client_factory=None):
    calls = calls or Calls()

    async def models_retrieve(model):
        calls.order.append("probe")
        return await probe(model) if probe else {"id": model, "owned_by": "openai"}

    async def do_ingest():
        calls.order.append("ingest")
        return await ingest() if ingest else {"created": 60, "skipped": 0, "projects": 60}

    return calls, real.RealDeps(
        settings=settings or profile_settings(),
        env=env if env is not None else dict(ENV),
        models_retrieve=models_retrieve,
        ingest=do_ingest,
        build_conductor=sim_builder(calls, client_factory),
    )


def write_auth(tmp_path, auth=None, name="auth.json"):
    path = tmp_path / name
    path.write_text(json.dumps(GOOD_AUTH if auth is None else auth), encoding="utf-8")
    return path


async def run_real(
    tmp_path, deps, *, auth=None, auth_path="default", scenario="aligned", project="demo-s12r-i16", skip_ingest=False
):
    if auth_path == "default":
        auth_path = write_auth(tmp_path, auth)
    manifest = tmp_path / "evidence" / "manifest.json"
    code = await real.real_run(
        scenario=scenario,
        authorization_path=auth_path,
        manifest_path=manifest,
        project=project,
        skip_ingest=skip_ingest,
        deps=deps,
    )
    return code, (json.loads(manifest.read_text(encoding="utf-8")) if manifest.exists() else None)


def without(auth, section):
    d = copy.deepcopy(auth or GOOD_AUTH)
    d.pop(section, None)
    return d


def patched(section, **changes):
    d = copy.deepcopy(GOOD_AUTH)
    d[section].update(changes)
    return d


def sea(cls, status):
    request = httpx.Request("POST", "https://api.openai.com/v1/responses")
    return cls("secret provider body", response=httpx.Response(status, request=request), body=None)


# --- gates: nothing operational happens when a gate refuses ----------------------------------------------------------


@pytest.mark.parametrize(
    "override",
    [
        {"agent_model": "gpt-5-mini"},
        {"agent_reasoning_effort": "high"},
        {"agent_max_iterations": 15},
        {"agent_max_iterations": 8},  # the profile of the first demonstration
        {"agent_max_tool_calls": 30},
        {"agent_max_total_tokens": 200_000},
        {"agent_max_seconds": 480},
        {"agent_max_cost_usd": 1.0},
        {"synthesis_enabled": True},
        {"reranker_enabled": True},
        {"retrieval_search_mode": "hybrid"},
        {"task_hours_distance_threshold": 0.6},
        {"embedding_model": "text-embedding-3-large"},
    ],
)
async def test_effective_configuration_must_match_the_approved_profile(tmp_path, override):
    calls, deps = make_deps(settings=profile_settings(**override))
    code, manifest = await run_real(tmp_path, deps)
    assert code == 3 and manifest["status"] == "aborted" and manifest["abort"]["kind"] == "config_mismatch"
    assert calls.order == []


async def test_missing_price_or_api_key_is_a_configuration_mismatch(tmp_path):
    for settings in (
        Settings(llm_provider="openai", openai_api_key="sk-x", _env_file=None, model_prices={}, **real.PROFILE),
        Settings(
            llm_provider="anthropic",
            anthropic_api_key="sk-ant-x",
            openai_api_key=None,
            _env_file=None,
            model_prices=PRICES,
            **real.PROFILE,
        ),
    ):
        calls, deps = make_deps(settings=settings)
        code, manifest = await run_real(tmp_path, deps)
        assert code == 3 and manifest["abort"]["kind"] == "config_mismatch" and calls.order == []


async def test_missing_authorization_file_stops_everything_before_any_operation(tmp_path):
    calls, deps = make_deps()
    code, manifest = await run_real(tmp_path, deps, auth_path=None)
    assert code == 3 and manifest["abort"]["kind"] == "economic_authorization_missing" and calls.order == []
    assert manifest["criteria_sha256"] == real.CRITERIA_SHA256  # criteria were recorded before anything else


@pytest.mark.parametrize(
    "bad",
    [
        {"max_total_usd": 0.10},
        {"max_total_usd": "0.50"},
        {"max_total_usd": True},
        {"max_total_usd": float("nan")},
        {"scenario_sha256": "0" * 64},
        {"model": "gpt-5-mini"},
        {"reference": "  "},
        {"reference": None},
    ],
)
async def test_invalid_economic_authorization_blocks_ingestion_embeddings_and_estimation(tmp_path, bad):
    calls, deps = make_deps()
    code, manifest = await run_real(tmp_path, deps, auth=patched("economic", **bad))
    assert code == 3 and manifest["abort"]["kind"] == "economic_authorization_invalid" and calls.order == []


async def test_missing_economic_section_blocks_even_with_valid_ingest_and_storage(tmp_path):
    calls, deps = make_deps()
    code, manifest = await run_real(tmp_path, deps, auth=without(None, "economic"))
    assert code == 3 and manifest["abort"]["kind"] == "economic_authorization_missing" and calls.order == []


async def test_missing_ingest_authorization_blocks_before_the_probe_and_the_ingestion(tmp_path):
    calls, deps = make_deps()
    code, manifest = await run_real(tmp_path, deps, auth=without(None, "ingest"))
    assert code == 3 and manifest["abort"]["kind"] == "ingest_authorization_missing" and calls.order == []
    # with an already indexed corpus the ingestion is not planned, so its authorization is not required
    calls, deps = make_deps()
    code, _ = await run_real(tmp_path, deps, auth=without(None, "ingest"), skip_ingest=True)
    assert code == 0 and "ingest" not in calls.order


@pytest.mark.parametrize(
    "bad",
    [{"compose_project": "estimator"}, {"corpus": "budgets"}, {"seed": 7}, {"projects": 61}, {"reference": ""}],
)
async def test_invalid_ingest_authorization_blocks_everything(tmp_path, bad):
    calls, deps = make_deps()
    code, manifest = await run_real(tmp_path, deps, auth=patched("ingest", **bad))
    assert code == 3 and manifest["abort"]["kind"] == "ingest_authorization_invalid" and calls.order == []


@pytest.mark.parametrize("bad", [{"data_context": "academic"}, {"data_context": "production"}, {"reference": " "}])
async def test_invalid_storage_authorization_prevents_any_store_true_request(tmp_path, bad):
    calls, deps = make_deps()
    code, manifest = await run_real(tmp_path, deps, auth=patched("storage", **bad))
    assert code == 3 and manifest["abort"]["kind"] == "storage_authorization_invalid"
    assert calls.order == [] and calls.client is None  # nothing built, nothing sent


async def test_missing_storage_authorization_blocks_everything_even_with_economic_and_ingest_valid(tmp_path):
    calls, deps = make_deps()
    code, manifest = await run_real(tmp_path, deps, auth=without(None, "storage"))
    assert code == 3 and manifest["abort"]["kind"] == "storage_authorization_missing" and calls.order == []


async def test_authorizations_are_not_interchangeable(tmp_path):
    for swapped in (
        {**GOOD_AUTH, "economic": GOOD_AUTH["storage"]},
        {**GOOD_AUTH, "storage": GOOD_AUTH["economic"]},
        {**GOOD_AUTH, "ingest": GOOD_AUTH["economic"]},
    ):
        calls, deps = make_deps()
        code, manifest = await run_real(tmp_path, deps, auth=swapped)
        assert code == 3 and manifest["abort"]["kind"].endswith("_invalid") and calls.order == []


async def test_authorization_file_that_is_not_json_is_refused(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("not json", encoding="utf-8")
    calls, deps = make_deps()
    code, manifest = await run_real(tmp_path, deps, auth_path=bad)
    assert code == 3 and manifest["abort"]["kind"] == "authorization_invalid" and calls.order == []


async def test_only_the_frozen_aligned_scenario_can_run(tmp_path, monkeypatch):
    calls, deps = make_deps()
    code, manifest = await run_real(tmp_path, deps, scenario="meridiano")
    assert code == 3 and manifest["abort"]["kind"] == "scenario_not_allowed" and calls.order == []
    altered = tmp_path / "scenario.json"
    altered.write_bytes(real.SCENARIO_PATH.read_bytes() + b" ")
    monkeypatch.setattr(real, "SCENARIO_PATH", altered)
    code, manifest = await run_real(tmp_path, deps)
    assert code == 3 and manifest["abort"]["kind"] == "scenario_changed" and calls.order == []
    assert manifest["scenario"]["sha256"] != real.FROZEN_SCENARIO_SHA256


@pytest.mark.parametrize(
    ("project", "env_patch"),
    [
        ("estimator", {}),
        ("demo-s12r", {"DEMO_COMPOSE_PROJECT": "demo-s12r"}),  # the first demonstration project is not reusable
        ("demo-s12r-i16", {"DEMO_COMPOSE_PROJECT": "other"}),
        ("demo-s12r-i16", {"DATABASE_URL": "postgresql+asyncpg://u:p@192.168.1.20:5432/homelab"}),
        ("demo-s12r-i16", {"DATABASE_URL": ""}),
        ("demo-s12r-i16", {"REDIS_URL": "redis://homelab-redis:6379/0"}),
    ],
)
async def test_isolation_is_required(tmp_path, project, env_patch):
    calls, deps = make_deps(env={**ENV, **env_patch})
    code, manifest = await run_real(tmp_path, deps, project=project)
    assert code == 3 and manifest["abort"]["kind"] == "isolation" and calls.order == []


async def test_unwritable_manifest_refuses_to_run_without_evidence(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    calls, deps = make_deps()
    code = await real.real_run(
        scenario="aligned",
        authorization_path=write_auth(tmp_path),
        manifest_path=blocker / "m.json",
        project="demo-s12r-i16",
        skip_ingest=False,
        deps=deps,
    )
    assert code == 4 and calls.order == []


# --- the run: ordering, manifest, ledger, classification ------------------------------------------------------------------


async def test_happy_run_order_manifest_ledger_and_classification(tmp_path):
    calls, deps = make_deps()
    code, manifest = await run_real(tmp_path, deps)
    assert code == 0 and calls.order == ["probe", "ingest", "build", "recover"]
    assert manifest["status"] == "completed" and manifest["scenario"]["sha256"] == real.FROZEN_SCENARIO_SHA256
    assert manifest["criteria"] == real.CRITERIA and manifest["criteria_sha256"] == real.CRITERIA_SHA256
    assert [s["step"] for s in manifest["steps"]] == [
        "config",
        "authorizations",
        "isolation",
        "model_probe",
        "ingest",
        "recovery",
    ]
    assert set(manifest["code_hashes"]) >= {"app/domain/task_recovery.py", "scripts/task_recovery_real.py"}
    assert manifest["effective"]["agent_max_cost_usd"] == 0.4 and manifest["effective"]["ceiling_usd"] == 0.5
    ops = [e["operation"] for e in manifest["ledger"]]
    assert ops == ["ingest_embeddings", "agent", "query_embeddings"]
    agent = next(e for e in manifest["ledger"] if e["operation"] == "agent")
    assert agent["usd"] == pytest.approx(sum(s["cost_usd"] for s in manifest["trace"]["steps"]))
    assert manifest["totals"]["usd"] == pytest.approx(sum(e["usd"] for e in manifest["ledger"]))
    assert manifest["totals"]["budget_overrun"] is False and manifest["totals"]["includes_estimates"] is True
    cls = manifest["classification"]
    assert cls["run_class"] == "applied" and len(cls["owner_review_required"]) == 4
    assert {t["class"] for t in cls["tasks"] if t["stratum"] == "A"} == {"grounded_control_ok"}
    assert {t["class"] for t in cls["tasks"] if t["stratum"] == "C"} == {"correct_abstention"}
    assert manifest["trace"]["store"] is True and manifest["trace"]["stateful_context"] == "synthetic"
    assert "sk-test-secret" not in json.dumps(manifest)


async def test_the_agent_gets_the_storage_authorization_and_the_capped_settings(tmp_path):
    calls, deps = make_deps()
    await run_real(tmp_path, deps)
    assert calls.authorizations == [StatefulAuthorization("synthetic", "owner-storage-test")]
    assert calls.built_settings[0].agent_max_cost_usd == 0.4
    assert deps.settings.agent_max_cost_usd == 0.4  # the original settings are not mutated


async def test_the_manifest_exists_before_the_first_operation(tmp_path):
    seen = {}

    async def probe(model):
        seen.update(json.loads((tmp_path / "evidence" / "manifest.json").read_text(encoding="utf-8")))
        return {"id": model}

    calls, deps = make_deps(probe=probe)
    await run_real(tmp_path, deps)
    assert seen["status"] == "started" and seen["criteria_sha256"] == real.CRITERIA_SHA256
    assert [s["step"] for s in seen["steps"]] == ["config", "authorizations", "isolation"] and "ledger" not in seen


async def test_scenario_metadata_never_reaches_the_real_requests(tmp_path):
    def factory(meta):
        return FakeResponsesClient([make_response([], response_id="r1")])

    calls, deps = make_deps(client_factory=factory)
    await run_real(tmp_path, deps)
    sent = json.dumps(calls.client.requests, ensure_ascii=False)
    _, meta = harness.load_scenario("aligned")
    for task in meta.values():
        assert task.get("reformulation") not in sent and task["anchor"] not in sent
    assert '"stratum"' not in sent and "anchor" not in sent and "reformulation" not in sent


async def test_probe_failure_or_a_different_model_stops_without_ingesting_or_substituting(tmp_path):
    async def boom(model):
        raise RuntimeError("secret")

    async def other(model):
        return {"id": "gpt-5-mini"}

    for probe in (boom, other):
        calls, deps = make_deps(probe=probe)
        code, manifest = await run_real(tmp_path, deps)
        assert code == 3 and manifest["abort"]["kind"] == "model_unavailable"
        assert calls.order == ["probe"] and "secret" not in json.dumps(manifest)


async def test_ingestion_failure_preserves_evidence_and_never_starts_the_agent(tmp_path):
    async def boom():
        raise RuntimeError("HTTP 500 with secret detail")

    calls, deps = make_deps(ingest=boom)
    code, manifest = await run_real(tmp_path, deps)
    assert code == 1 and manifest["status"] == "failed" and manifest["error"] == {"type": "RuntimeError"}
    assert calls.order == ["probe", "ingest"] and "secret" not in json.dumps(manifest)


async def test_the_budget_gate_stops_before_any_query_embedding_or_store_request(tmp_path, monkeypatch):
    monkeypatch.setattr(real, "INGEST_ESTIMATED_TOKENS", 2_000_000)  # 0.04 USD: leaves < the agent cap
    calls, deps = make_deps()
    code, manifest = await run_real(tmp_path, deps, auth=patched("economic", max_total_usd=0.41))
    assert code == 3 and manifest["abort"]["kind"] == "budget_exceeded"
    assert calls.order == ["probe", "ingest"] and calls.client is None


# --- limits, accounting, abnormal endings --------------------------------------------------------------------------------


def many_searches(meta):
    calls = [
        function_call_item(
            "search_task_references",
            json.dumps({"task_id": f"t0{1 + n % 7}", "query": f"wording number {n}"}),
            call_id=f"c{n}",
            item_id=f"fc{n}",
        )
        for n in range(16)
    ]
    return FakeResponsesClient([make_response(calls, response_id="r1", input_tokens=1500, output_tokens=400)])


async def test_exceeding_the_tool_call_limit_discards_the_recovery_and_is_classified_as_limits(tmp_path):
    calls, deps = make_deps(client_factory=many_searches)
    code, manifest = await run_real(tmp_path, deps)
    assert code == 0 and manifest["recovery"]["stopped_reason"] == "max_tool_calls"
    assert manifest["recovery"]["applied"] is False and manifest["recovery"]["accepted"] == []
    cls = manifest["classification"]
    assert cls["run_class"] == "recovery_discarded_by_limits"
    assert {t["class"] for t in cls["tasks"] if t["stratum"] != "A"} == {"discarded_by_limits"}


def expensive(meta):
    return FakeResponsesClient([make_response([], response_id="r1", input_tokens=1000, output_tokens=45_000)])


async def test_the_economic_stop_and_the_accounting_use_the_measured_consumption(tmp_path):
    calls, deps = make_deps(client_factory=expensive)
    code, manifest = await run_real(tmp_path, deps)  # 0.01125 + 0.45 USD > the 0.40 agent cap
    assert (
        manifest["recovery"]["stopped_reason"] == "max_cost" and manifest["recovery"]["error_kind"] == "budget_exceeded"
    )
    assert manifest["classification"]["run_class"] == "recovery_discarded_by_limits"
    agent = next(e for e in manifest["ledger"] if e["operation"] == "agent")
    assert agent["usd"] == pytest.approx(1000 * 1.25 / 1e6 + 45_000 * 10 / 1e6) and agent["usd"] > 0.40
    assert manifest["totals"]["budget_overrun"] is False and code == 0  # still under the 0.50 ceiling


async def test_residual_overrun_beyond_the_granted_ceiling_is_reported(tmp_path):
    calls, deps = make_deps(client_factory=expensive)
    code, manifest = await run_real(tmp_path, deps, auth=patched("economic", max_total_usd=0.41))
    assert code == 5 and manifest["totals"]["budget_overrun"] is True and manifest["status"] == "completed"


async def test_provider_failure_is_a_technical_failure_with_the_trace_preserved(tmp_path):
    def factory(meta):
        return FakeResponsesClient([sea(openai.InternalServerError, 500)])

    calls, deps = make_deps(client_factory=factory)
    code, manifest = await run_real(tmp_path, deps)
    assert code == 1 and manifest["classification"]["run_class"] == "technical_failure"
    assert (
        manifest["recovery"]["stopped_reason"] == "provider_error"
        and manifest["trace"]["stopped_reason"] == "provider_error"
    )
    assert "secret provider body" not in json.dumps(manifest)


async def test_cancellation_preserves_the_manifest_and_propagates(tmp_path):
    hang = HangingResponsesClient()
    calls, deps = make_deps(client_factory=lambda meta: hang)
    task = asyncio.create_task(run_real(tmp_path, deps))
    await hang.started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    manifest = json.loads((tmp_path / "evidence" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "cancelled" and manifest["trace"]["stopped_reason"] == "cancelled"
    assert any(e["operation"] == "agent" for e in manifest["ledger"])


# --- classification, meter, constants ---------------------------------------------------------------------------------------


def row(stratum, candidate, recovered=False):
    return {
        "module": "m",
        "task": f"{stratum}-{candidate}-{recovered}",
        "stratum": stratum,
        "candidate": candidate,
        "recovered": recovered,
    }


def rec(status="applied", stopped="completed", kind=None, applied=True):
    return {"status": status, "stopped_reason": stopped, "error_kind": kind, "applied": applied}


def test_classification_covers_every_class():
    rows = [row("A", False), row("A", True), row("B", True, True), row("B", True), row("C", True), row("C", True, True)]
    classes = [t["class"] for t in real.classify(rows, rec())["tasks"]]
    assert classes == [
        "grounded_control_ok",
        "control_unexpected_candidate",
        "recovered_pending_semantic_review",
        "abstention",
        "correct_abstention",
        "semantic_failure",
    ]
    assert real.classify([row("A", False)], rec("not_needed", None, None, False))["run_class"] == "no_candidates"
    for stop in real.LIMIT_STOPS:
        assert real.classify(rows, rec("not_applied_unsatisfactory", stop, None, False))["run_class"] == (
            "recovery_discarded_by_limits"
        )
    glob = real.classify(rows, rec("not_applied_unsatisfactory", "timeout", "global_timeout", False))
    call = real.classify(rows, rec("not_applied_unsatisfactory", "timeout", "call_timeout", False))
    assert glob["run_class"] == "recovery_discarded_by_limits" and call["run_class"] == "technical_failure"
    for stop in ("provider_error", "tool_error", "cost_unknown", "refusal", "incomplete_response"):
        assert (
            real.classify(rows, rec("not_applied_unsatisfactory", stop, None, False))["run_class"]
            == "technical_failure"
        )
    inconsistent = real.classify(
        rows, rec("not_applied_unsatisfactory", "completed", "inconsistent_numeric_mismatch", False)
    )
    assert inconsistent["run_class"] == "technical_failure"


def test_embedding_meter_price_and_constants_match_the_repository():
    from app.generation.rag.chunking.pricing import EMBEDDING_PRICE_PER_MILLION_USD

    assert real.EMBEDDING_PRICE_PER_MILLION_USD == EMBEDDING_PRICE_PER_MILLION_USD
    meter = real.EmbeddingMeter()
    meter.add(50)
    meter.add(150)
    assert meter.tokens == 200 and meter.calls == 2 and meter.usd == pytest.approx(200 * 0.02 / 1e6)
    assert real.MIN_GRANT_USD == 0.41 and real.PLANNED_TOTAL_USD == 0.50 and real.AGENT_CAP_USD == 0.40
    assert hashlib.sha256(real.SCENARIO_PATH.read_bytes()).hexdigest() == real.FROZEN_SCENARIO_SHA256


# --- production wiring over simulated transports (still no socket) ------------------------------------------------------


async def test_production_model_probe_is_a_single_metadata_request_without_retries():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"id": "gpt-5", "object": "model", "created": 0, "owned_by": "openai"})

    deps = real.RealDeps.production(
        api_base="http://api.invalid",
        settings=profile_settings(),
        env=ENV,
        openai_http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    assert await deps.models_retrieve("gpt-5") == {"id": "gpt-5", "owned_by": "openai"}
    assert [(r.method, r.url.path) for r in seen] == [("GET", "/v1/models/gpt-5")] and seen[0].content == b""

    seen.clear()

    def failing(request):
        seen.append(request)
        return httpx.Response(500, json={"error": {"message": "boom"}})

    deps = real.RealDeps.production(
        api_base="http://api.invalid",
        settings=profile_settings(),
        env=ENV,
        openai_http_client=httpx.AsyncClient(transport=httpx.MockTransport(failing)),
    )
    with pytest.raises(openai.APIError):
        await deps.models_retrieve("gpt-5")
    assert len(seen) == 1  # max_retries=0: no hidden retry


async def test_production_ingest_posts_only_the_existing_synthetic_corpus():
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200 if len(seen) <= 40 else 409, json={})

    deps = real.RealDeps.production(
        api_base="http://api.invalid",
        settings=profile_settings(),
        env=ENV,
        ingest_transport=httpx.MockTransport(handler),
    )
    assert await deps.ingest() == {"created": 40, "skipped": 20, "projects": 60}
    expected = generate_corpus(count=60, seed=90)
    assert [b["content"]["budget_id"] for b in seen] == [p["budget_id"] for p in expected]
    assert {b["chunk_type"] for b in seen} == {"historical_task"} and {b["document_type"] for b in seen} == {
        "historical_task_breakdown"
    }


def test_production_wiring_makes_no_network_call_and_builds_the_real_conductor():
    deps = real.RealDeps.production(api_base="http://api.invalid", settings=profile_settings(), env=ENV)
    meter = real.EmbeddingMeter()
    conductor = deps.build_conductor(profile_settings(), meter)
    assert isinstance(conductor, TaskRecoveryConductor)
    assert conductor._retriever._embedder._on_usage == meter.add  # the provider-reported tokens feed the ledger


# --- command line ----------------------------------------------------------------------------------------------------------------


def test_cli_refusals_and_gate_through_main(tmp_path, capsys):
    assert harness.main(["--real"]) == 2  # no manifest: no evidence, no run
    assert harness.main(["--real", "--stub", "--manifest", str(tmp_path / "m.json")]) == 2
    assert harness.main([]) == 2
    err = capsys.readouterr().err
    assert "explicit economic authorization" in err
    calls, deps = make_deps()
    manifest = tmp_path / "m.json"
    code = harness.main(["--real", "--manifest", str(manifest), "--project", "demo-s12r-i16"], real_deps=deps)
    assert (
        code == 3
        and json.loads(manifest.read_text(encoding="utf-8"))["abort"]["kind"] == "economic_authorization_missing"
    )
    assert calls.order == []


# --- STOP-04: the complete initial and final results are persisted ---------------------------------------------------------


def initial_before_first_request(tmp_path, seen):
    """A provider double that records what the manifest already held when the FIRST agent request arrives."""

    def factory(meta):
        base = harness.policy_client(meta)
        original = base.create

        async def create(**kw):
            if not base.requests:
                seen.update(json.loads((tmp_path / "evidence" / "manifest.json").read_text(encoding="utf-8")))
            return await original(**kw)

        base.create = create
        return base

    return factory


async def test_the_complete_initial_result_is_persisted_before_the_agent_starts(tmp_path):
    seen: dict = {}
    calls, deps = make_deps(client_factory=initial_before_first_request(tmp_path, seen))
    code, manifest = await run_real(tmp_path, deps)
    assert code == 0 and "initial_result" in seen and "final_result" not in seen and "recovery" not in seen
    assert seen["steps"][-1]["step"] == "recovery" and seen["steps"][-1]["status"] == "started"
    initial = seen["initial_result"]["tasks"]
    assert len(initial) == 10 and all(
        {"module", "task", "has_match", "estimated_hours", "reliability", "dispersion", "neighbors", "hours_range"}
        <= set(t)
        for t in initial
    )
    matched = [t for t in initial if t["has_match"]]
    assert matched and all(t["estimated_hours"] is not None and t["neighbors"] for t in matched)
    assert all(
        {"source_id", "budget_id", "estimated_hours", "distance"} <= set(n) for t in matched for n in t["neighbors"]
    )
    unresolved = [t for t in initial if not t["has_match"]]
    assert [c["task"] for c in seen["initial_candidates"]] == [t["task"] for t in unresolved]
    assert manifest["initial_result"] == seen["initial_result"]  # the final manifest keeps the same initial evidence


async def test_the_complete_final_result_is_persisted_and_differs_from_the_initial_only_where_recovered(tmp_path):
    calls, deps = make_deps()
    code, manifest = await run_real(tmp_path, deps)
    initial, final = manifest["initial_result"]["tasks"], manifest["final_result"]["tasks"]
    assert len(final) == len(initial) == 10
    recovered = {(r["module"], r["task"]) for r in manifest["tasks"] if r["recovered"]}
    assert recovered
    for before, after in zip(initial, final, strict=True):
        if (after["module"], after["task"]) in recovered:
            assert before["has_match"] is False and after["has_match"] is True
            assert after["estimated_hours"] is not None and after["neighbors"]
        else:
            assert before == after


async def test_a_discarded_recovery_persists_a_final_result_identical_to_the_initial_one(tmp_path):
    calls, deps = make_deps(client_factory=many_searches)
    code, manifest = await run_real(tmp_path, deps)
    assert manifest["recovery"]["applied"] is False
    assert manifest["final_result"] == manifest["initial_result"]


async def test_the_initial_result_survives_a_provider_failure_and_a_cancellation(tmp_path):
    def factory(meta):
        return FakeResponsesClient([sea(openai.InternalServerError, 500)])

    calls, deps = make_deps(client_factory=factory)
    code, manifest = await run_real(tmp_path, deps)
    assert code == 1 and len(manifest["initial_result"]["tasks"]) == 10
    assert manifest["final_result"] == manifest["initial_result"]  # a failed run keeps the initial result (D6)

    hang = HangingResponsesClient()
    calls, deps = make_deps(client_factory=lambda meta: hang)
    sub = tmp_path / "cancel"
    sub.mkdir()
    task = asyncio.create_task(run_real(sub, deps))
    await hang.started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    kept = json.loads((sub / "evidence" / "manifest.json").read_text(encoding="utf-8"))
    assert kept["status"] == "cancelled" and len(kept["initial_result"]["tasks"]) == 10
