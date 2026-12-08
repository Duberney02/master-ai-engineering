"""Session 13 · correlation of the LangGraph spans with the HTTP request (TRACE-01..TRACE-10), offline.

Defect covered: FastAPI used to be instrumented inside the `lifespan`, which creates no HTTP span, so the five node spans
were roots of five different traces. The effective application (`app.main.app`, real lifespan, real endpoint) is
exercised in its own process with fake providers and a local in-memory exporter. Hierarchy is checked with the real span
and parent-span ids, never with order, names or attributes alone.
"""

import json
import os
import subprocess
import sys
from pathlib import Path
from uuid import UUID

import pytest

from app.domain.graph import NODE_NAMES

URL = os.getenv("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not URL or not URL.split("?")[0].endswith("test"), reason="TEST_DATABASE_URL de pruebas no definida"
)
SECRET = "TOP-SECRET-CLIENT-NAME"
PROBE = Path(__file__).parent / "_trace_probe.py"


@pytest.fixture(scope="module")
def report() -> dict:
    root = Path(__file__).parent.parent
    env = {
        **os.environ,
        "PYTHONPATH": str(root),
        "LLM_PROVIDER": "openai",
        "OPENAI_API_KEY": "sk-test-dummy",
        "MODERATION_ENABLED": "false",
        "ADAPTIVE_ESTIMATION_ENABLED": "true",
        "LANGGRAPH_ORCHESTRATION_ENABLED": "true",
        "COMPLEXITY_CLASSIFIER_MODEL": "cls-model",
        "AGENT_MODEL": "gpt-5",
        "MODEL_PRICES": json.dumps({"gpt-5": {"input": 1.25, "output": 10.0}}),
        "PROJECTION_HOURLY_RATE_EUR": "60",
        "PROJECTION_FTE": "1",
        "PROJECTION_HOURS_PER_WEEK_PER_FTE": "40",
        "ADAPTIVE_STATEFUL_DATA_CONTEXT": "synthetic",
        "ADAPTIVE_STATEFUL_AUTHORIZATION_REFERENCE": "owner-authorization-test",
        "DATABASE_URL": URL,
        "ESTIMATE_API_KEY": "probe-key",
        "LOGFIRE_TOKEN": "pylf_v1_fake_token_for_tests",  # present on purpose
        "LOGFIRE_EXPORT_ENABLED": "false",
    }
    env.pop("REDIS_URL", None)
    done = subprocess.run([sys.executable, str(PROBE)], capture_output=True, text=True, env=env, timeout=180, cwd=root)
    assert done.returncode == 0, done.stderr[-3000:]
    line = next(x for x in done.stdout.splitlines() if x.startswith("PROBE_JSON "))
    return json.loads(line[len("PROBE_JSON ") :])


def _by_request(report, rid):
    server_id = report["server_ids"].get(rid)
    if server_id is None:
        return []
    return [s for s in report["spans"] if s["attributes"].get("request_id") == server_id]


def _http(report, rid):
    """The server span of the request (the instrumented FastAPI one), found by its own id relationship: it is the
    ancestor of the request's graph.run, never matched by name."""
    by_id = {s["span_id"]: s for s in report["spans"]}
    runs = [s for s in _by_request(report, rid) if s["name"] == "graph.run"]
    assert runs, f"no graph.run for {rid}"
    cursor = runs[0]
    while cursor["parent_id"] and cursor["parent_id"] in by_id:
        cursor = by_id[cursor["parent_id"]]
        if cursor["scope"].endswith("fastapi"):
            return cursor
    return None


def test_the_endpoints_answered(report):
    assert report["statuses"]["req-a"] == report["statuses"]["req-b"] == 200
    assert report["statuses"]["req-d1"] == report["statuses"]["req-d2"] == 200
    assert report["statuses"]["req-err"] == 502 and report["statuses"]["req-cancel"] == "cancelled"


def test_trace01_there_is_an_http_span(report):
    assert any(s["scope"].endswith("fastapi") for s in report["spans"])  # the instrumented application
    assert _http(report, "req-a") is not None


def test_trace02_exactly_one_graph_run_per_effective_execution(report):
    for rid in ("req-a", "req-b", "req-d1", "req-err", "req-cancel"):
        assert len([s for s in _by_request(report, rid) if s["name"] == "graph.run"]) == 1, rid
    runs = [s for s in report["spans"] if s["name"] == "graph.run"]
    assert len(runs) == 5 and len({s["attributes"]["thread_id"] for s in runs}) == 5  # one new thread each


def test_trace03_five_explicit_node_spans_in_a_complete_run(report):
    nodes = [s for s in _by_request(report, "req-a") if s["name"].startswith("graph.node")]
    assert [s["attributes"]["node"] for s in nodes] == list(NODE_NAMES)  # automatic spans are not counted


def test_trace04_all_share_one_trace_id(report):
    run = next(s for s in _by_request(report, "req-a") if s["name"] == "graph.run")
    nodes = [s for s in _by_request(report, "req-a") if s["name"].startswith("graph.node")]
    http = _http(report, "req-a")
    assert {s["trace_id"] for s in [run, http, *nodes]} == {run["trace_id"]}


def test_trace05_nodes_are_children_of_graph_run_by_span_id(report):
    run = next(s for s in _by_request(report, "req-a") if s["name"] == "graph.run")
    nodes = [s for s in _by_request(report, "req-a") if s["name"].startswith("graph.node")]
    assert len(nodes) == 5 and all(n["parent_id"] == run["span_id"] for n in nodes)


def test_trace06_graph_run_descends_from_the_http_span(report):
    by_id = {s["span_id"]: s for s in report["spans"]}
    run = next(s for s in _by_request(report, "req-a") if s["name"] == "graph.run")
    http, cursor, chain = _http(report, "req-a"), run, []
    while cursor["parent_id"]:
        cursor = by_id[cursor["parent_id"]]
        chain.append(cursor["span_id"])
    assert http["span_id"] in chain  # ancestry through real parent ids


def test_trace07_independent_requests_do_not_mix(report):
    a = _by_request(report, "req-a")
    b = _by_request(report, "req-b")
    assert {s["trace_id"] for s in a}.isdisjoint({s["trace_id"] for s in b})
    assert {s["attributes"]["thread_id"] for s in a}.isdisjoint({s["attributes"]["thread_id"] for s in b})
    assert len({s["attributes"]["thread_id"] for s in a}) == 1


def test_trace08_a_cache_hit_creates_no_execution(report):
    assert [s for s in _by_request(report, "req-d2") if s["name"].startswith("graph.")] == []
    thread = {}
    for rid in ("req-a", "req-b", "req-d1", "req-err", "req-cancel"):
        (run,) = [s for s in _by_request(report, rid) if s["name"] == "graph.run"]
        thread[rid] = run["attributes"]["thread_id"]
    persisted = set(report["checkpoint_threads"])
    finished = {thread[rid] for rid in ("req-a", "req-b", "req-d1", "req-err")}
    # Every execution that ended without cancellation persisted its own thread, and the hit created none: no
    # checkpoint belongs to a thread outside the effective executions. Per the OpenSpec contract (LG Cancelación),
    # the cancelled run's technical checkpoints MAY be kept: LangGraph's async durability can leave its in-flight
    # writes orphaned after cancellation, so its thread is the only one whose presence is not asserted.
    assert persisted - {thread["req-cancel"]} == finished
    assert report["threads_in_checkpoints"] == len(persisted)


def test_trace09_errors_and_cancellations_expose_nothing_sensitive(report):
    dump = json.dumps([[s["attributes"], s["events"], s["status"]] for s in report["spans"]])
    assert SECRET not in dump and "hunter2" not in dump and "provider said" not in dump
    for rid, kind in (("req-err", "RuntimeError"), ("req-cancel", "CancelledError")):
        run = next(s for s in _by_request(report, rid) if s["name"] == "graph.run")
        assert run["attributes"]["failure_kind"] == kind and run["events"] == []  # type only, no exception event


def test_trace10_disabled_export_sends_nothing_even_with_a_token(report):
    assert report["send_to_logfire"] is False


def test_s13r_uuid_of_the_service_is_shared_by_the_six_graph_spans(report):
    for rid in ("req-a", "req-b", "req-d1"):
        value = report["server_ids"][rid]
        assert UUID(value).version == 4 and value != rid
        spans = _by_request(report, rid)
        assert sorted(s["name"] for s in spans if s["name"] != "graph.run") == sorted(
            s["name"] for s in _by_request(report, "req-a") if s["name"].startswith("graph.node")
        )
        assert [s["name"] for s in spans].count("graph.run") == 1 and len(spans) == 6
    assert len({report["server_ids"][rid] for rid in ("req-a", "req-b", "req-d1")}) == 3
    client_ids = {"req-a", "req-b", "req-d1", "req-d2", "req-err", "req-cancel"}
    assert not [s for s in report["spans"] if s["attributes"].get("request_id") in client_ids]
