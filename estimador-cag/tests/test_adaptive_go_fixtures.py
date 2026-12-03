"""Projected adaptive responses exported for the REAL Go contract validators (Session 12, task 8.6).

The responses come from the real REST/SSE/session endpoints (fakes behind them). The committed fixture is consumed by
`estimator-web-go/internal/estimatorai/adaptive_projection_test.go`, which runs the actual Go validators
(`PublicClient.Estimate`/`Turn`, `ValidStreamPayload`). This test fails when the committed file is stale; regenerate with
`WRITE_S12_FIXTURES=1` and copy the file to the Go `testdata/` directory (the Go test pins it by SHA-256 of both copies being
equal, checked by the verification procedure).
"""

import json
import os
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
from fastapi.testclient import TestClient

from app.dependencies import get_history, get_pipeline, get_session_estimation_service, reset_session_store
from app.main import app
from tests._adaptive import (
    NO_SCOPE_TRANSCRIPT,
    PARTIAL_REFS,
    TRANSCRIPT,
    ClassifierGenerator,
    Harness,
    agent_harness,
    classification,
    rag_harness,
)
from tests._grounded import ScriptedGenerator
from tests.test_adaptive_integration import PAYLOAD, pipeline, session_service

FIXTURE = Path(__file__).parent / "fixtures" / "s12" / "adaptive_projections.json"
SESSION_ID = "6f1c2c1e-6d0a-4a5e-9c1a-0d6f5b1f4a10"


def judge(*supported: bool) -> dict:
    return {
        "lines": [{"index": i, "supported": ok, "reason": "" if ok else "no match"} for i, ok in enumerate(supported)]
    }


def _normalize(body: dict) -> dict:
    if body.get("metrics"):
        body["metrics"]["latency_ms"] = 0
    if "latency_ms" in body:
        body["latency_ms"] = 0
    if "session_id" in body:
        body["session_id"] = SESSION_ID
    return body


def _scenarios():
    from tests._grounded import BRIEF, estimate_payload

    """Factories: every request (REST, SSE, session) gets its own fresh scripted harness."""
    return {
        "rag_grounded": lambda: rag_harness(),
        "agent_grounded": lambda: agent_harness(),
        "agent_degraded_by_gate": lambda: agent_harness(
            judge=ScriptedGenerator(judge(False, True, True, True)), hallucination_gate_enabled=True
        ),
        "agent_abstention_no_references": lambda: agent_harness(refs={}),
        "agent_partial_as_abstention": lambda: agent_harness(refs=PARTIAL_REFS),
        "no_scope": lambda: Harness(ClassifierGenerator(classification(None))),
        "rag_ungrounded_task_as_abstention": lambda: rag_harness(
            rag_outcomes=[BRIEF, _with_ungrounded(estimate_payload())]
        ),
    }


def _with_ungrounded(payload):
    from tests._grounded import line_task

    payload["modules"][0]["tasks"].append(line_task("Unsupported extra", chunk_ids=()))
    return payload


def _rest(make, description):
    history = type("H", (), {"save": AsyncMock(return_value=7)})()
    body = {**PAYLOAD, "description": description}
    out = []
    for path in ("/api/v1/estimate", "/api/v1/estimate/stream"):
        pipe, *_ = pipeline(make())
        app.dependency_overrides.update({get_pipeline: lambda pipe=pipe: pipe, get_history: lambda: history})
        try:
            out.append(TestClient(app).post(path, json=body))
        finally:
            app.dependency_overrides.clear()
    return out


def _sse(text):
    from tests._sse import parse_sse

    return list(parse_sse(text.splitlines()))


async def _turn(h, description):
    reset_session_store()
    service, _ = session_service(h)
    app.dependency_overrides[get_session_estimation_service] = lambda: service
    app.dependency_overrides[get_history] = lambda: type("H", (), {"save": AsyncMock(return_value=9)})()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            sid = (await client.post("/api/v1/sessions")).json()["session_id"]
            return await client.post(
                f"/api/v1/sessions/{sid}/estimate", data={"transcript": description, "project_type": "web_saas"}
            )
    finally:
        app.dependency_overrides.clear()
        reset_session_store()


async def build_fixture() -> dict:
    cases = []
    for name, make in _scenarios().items():
        description = NO_SCOPE_TRANSCRIPT if name == "no_scope" else TRANSCRIPT if "agent" in name else None
        description = description or (
            "Customer meeting: we need a single authentication service with OAuth login and session handling for our "
            "existing portal. Nothing else is in scope for this first quote."
        )
        response, stream = _rest(make, description)
        assert response.status_code == 200, name
        body = _normalize(response.json())
        events = _sse(stream.text)
        assert [e for e, _ in events] == ["result", "metadata", "done"], name
        cases.append({"name": name, "kind": "estimate", "status": 200, "body": body})
        cases.append({"name": name, "kind": "sse_result", "body": events[0][1]})
        cases.append({"name": name, "kind": "sse_metadata", "body": _normalize(events[1][1])})
    for name, make in (
        ("agent_grounded", agent_harness),
        ("no_scope", lambda: Harness(ClassifierGenerator(classification(None)))),
    ):
        response = await _turn(make(), NO_SCOPE_TRANSCRIPT if name == "no_scope" else TRANSCRIPT)
        assert response.status_code == 200, name
        cases.append({"name": name, "kind": "turn", "status": 200, "body": _normalize(response.json())})
    failing, stream = _rest(lambda: agent_harness(authorization=None), TRANSCRIPT)
    assert failing.status_code == 502
    cases.append({"name": "controlled_error", "kind": "error", "status": 502, "body": failing.json()})
    events = _sse(stream.text)
    assert [e for e, _ in events] == ["error"]
    cases.append({"name": "controlled_error", "kind": "sse_error", "body": events[0][1]})
    return {"session_id": SESSION_ID, "cases": cases}


async def test_the_fixture_is_current_and_describes_the_scenarios_it_names():
    built = await build_fixture()
    if os.environ.get("WRITE_S12_FIXTURES") == "1":
        FIXTURE.write_text(json.dumps(built, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    committed = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert committed == json.loads(json.dumps(built, sort_keys=True)), (
        "stale fixture: regenerate with WRITE_S12_FIXTURES=1"
    )
    by = {(c["name"], c["kind"]): c["body"] for c in committed["cases"]}
    assert by[("agent_grounded", "estimate")]["result"]["confidence_pct"] == 65
    assert by[("agent_degraded_by_gate", "estimate")]["result"]["confidence_pct"] == 40
    assert by[("rag_grounded", "estimate")]["result"]["confidence_pct"] == 85
    for name in (
        "agent_abstention_no_references",
        "agent_partial_as_abstention",
        "no_scope",
        "rag_ungrounded_task_as_abstention",
    ):
        result = by[(name, "estimate")]["result"]
        assert result["out_of_scope"] is True and result["total_cost_eur"] == 0 and result["confidence_pct"] < 30, name
    assert by[("controlled_error", "error")] == {"detail": "Adaptive estimation failed"}
    assert by[("controlled_error", "sse_error")] == {"status_code": 502, "message": "Adaptive estimation failed"}
