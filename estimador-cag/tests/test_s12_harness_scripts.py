"""The Session 12 offline harness scripts (tasks 9.1 and 9.2) run in-process: they refuse to run without `--stub`, make no
provider call and report their evidence levels apart. Passing here proves engineering contracts, never model quality."""

import importlib.util
import json
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


@pytest.fixture(autouse=True)
def _restore_provider_clients():
    """The harness replaces the provider client constructors for its run; never leak that into other tests."""
    import app.foundation.llm.responses as responses
    import app.foundation.llm.service as service

    saved = (responses.AsyncOpenAI, service.AsyncOpenAI)
    yield
    responses.AsyncOpenAI, service.AsyncOpenAI = saved


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("name", ["run_agent_s12", "compare_strategies_s12"])
def test_without_stub_the_scripts_refuse_to_run_and_explain_why(name, capsys):
    assert load(name).main([]) == 2
    err = capsys.readouterr().err
    assert "group 10" in err and "authorization" in err


def test_the_agent_harness_passes_offline_and_labels_what_is_simulated(tmp_path, capsys):
    out = tmp_path / "run.json"
    assert load("run_agent_s12").main(["--stub", "--model", "gpt-5", "--effort", "medium", "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    assert "ACCEPTANCE: PASS" in printed and "FAIL " not in printed
    evidence = json.loads(out.read_text(encoding="utf-8"))
    assert evidence["evidence_level"]["semantic"].startswith("NOT EVALUATED")
    assert "simulated" in evidence["evidence_level"] and evidence["requested"]["note"].startswith("recorded only")
    run = evidence["complex_transcript_run"]
    assert run["strategy"] == "agent" and run["status"] == "complete" and run["projection"]["out_of_scope"] is False
    actions = [a for s in run["trace"]["steps"] for a in s["actions"]]
    assert {a["tool"] for a in actions} == {"search_budgets", "calculate_estimate"}
    assert all("observation" in a for a in actions)  # actions and observations are in the evidence
    assert set(run["usage_by_stage"][0]) >= {"stage", "calls", "cost_usd"}
    assert evidence["router_stub_report"]["note"].startswith("simulated")  # the stub answers from the labels


def test_the_comparison_keeps_the_strategies_apart_and_claims_no_superiority(tmp_path, capsys):
    out = tmp_path / "compare.json"
    assert load("compare_strategies_s12").main(["--stub", "--out", str(out)]) == 0
    assert "ACCEPTANCE: PASS" in capsys.readouterr().out
    evidence = json.loads(out.read_text(encoding="utf-8"))
    assert [r["strategy"] for r in evidence["strategies"]] == ["cag", "rag", "agent"]
    assert evidence["evidence_level"]["semantic"].startswith("NOT EVALUATED")
    assert "superiority" in evidence["evidence_level"]["semantic"]
    assert evidence["non_default_option"] == {"classifier_calls": 0, "agent_sessions": 0, "cag_llm_calls": 1}


def test_the_harness_blocks_any_real_provider_client(monkeypatch):
    module = load("run_agent_s12")
    import app.foundation.llm.responses as responses

    original = responses.AsyncOpenAI
    attempts = module._forbid_real_clients()
    try:
        with pytest.raises(RuntimeError, match="blocked by the offline harness"):
            responses.AsyncOpenAI(api_key="x")
        assert attempts == ["responses.AsyncOpenAI"]
    finally:
        responses.AsyncOpenAI = original
