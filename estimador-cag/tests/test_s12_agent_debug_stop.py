"""Stop by technical sufficiency in the 10.2 agent debug (Session 12 stabilization). Offline, fakes only.

The condition proves engineering viability of one run; it is not a semantic review. 10.7 does not use it.
"""

import asyncio
from types import SimpleNamespace

import pytest

from app.foundation.llm.campaign import BudgetExceeded
from app.generation.agentic.component_manifest import ComponentManifest, ManifestComponent
from tests.test_s12_campaign import agent_run_fixture, entry, ledger, load_script

MANIFEST = ComponentManifest((ManifestComponent("auth", "Auth service", "Login and user accounts"),))


def good():
    return agent_run_fixture()


def incomplete():
    r = agent_run_fixture()
    r.estimate_complete = False
    r.unbudgeted_components = ("Auth service",)
    return r


def failed(reason="provider_error"):
    r = agent_run_fixture()
    r.stopped_reason, r.error_kind = reason, "x"
    return r


class Collab:
    transcript = "simple transcript"

    def __init__(self, runs, *, charge=None, raise_at=None, cancel_at=None):
        self.runs = list(runs)
        self.calls = 0
        self.classified = 0
        self.charge = charge
        self.raise_at = raise_at
        self.cancel_at = cancel_at
        outer = self

        class Router:
            async def classify(self, transcript):
                outer.classified += 1
                return SimpleNamespace(manifest=MANIFEST)

        self.router = Router()

    async def run_agent(self, text, routed):
        self.calls += 1
        if self.cancel_at == self.calls:
            raise asyncio.CancelledError
        if self.raise_at == self.calls:
            raise BudgetExceeded("no budget")
        return self.runs[min(self.calls, len(self.runs)) - 1]


def go(module, collab, tmp_path, runs=5, led=None):
    led = led or ledger(tmp_path, budgets={"10.2": 0.50}, total=0.65)
    return asyncio.run(module.activity_agent_debug(collab, led, runs=runs))


def test_a_satisfactory_first_run_stops_the_activity_and_no_second_run_starts(tmp_path):
    module = load_script()
    c = Collab([good()])
    result = go(module, c, tmp_path)
    assert result["stop"] == "evidence_sufficient" and result["executed"] == 1
    assert (c.calls, c.classified) == (1, 1)  # no further classification and no further agent run
    assert result["runs"][0]["technical_sufficiency"]["failed"] == []


def test_a_failed_first_run_and_a_satisfactory_second_stop_after_the_second(tmp_path):
    module = load_script()
    c = Collab([incomplete(), good(), good()])
    result = go(module, c, tmp_path)
    assert result["stop"] == "evidence_sufficient" and result["executed"] == 2 and c.calls == 2
    assert result["runs"][0]["technical_sufficiency"]["sufficient"] is False


def test_an_incomplete_estimate_does_not_stop_even_with_stopped_reason_completed(tmp_path):
    module = load_script()
    c = Collab([incomplete()])
    result = go(module, c, tmp_path)
    first = result["runs"][0]
    assert first["completed"] is True and first["technical_sufficiency"]["failed"] == ["estimate_complete"]
    assert result["executed"] == 5 and result["stop"] == "max_runs" and c.calls == 5


def test_the_maximum_of_five_runs_is_a_limit_and_is_never_exceeded(tmp_path):
    module = load_script()
    c = Collab([incomplete()])
    result = go(module, c, tmp_path, runs=50)
    assert result["executed"] == 5 and c.calls == 5 and result["stop"] == "max_runs"


def test_a_systematic_failure_stops_after_the_second_identical_failure(tmp_path):
    module = load_script()
    c = Collab([failed("max_tool_calls")])
    result = go(module, c, tmp_path)
    assert result["stop"] == "systematic_failure" and result["executed"] == 2 and c.calls == 2


@pytest.mark.parametrize(
    "reason,expected", [("provider_error", "systematic_failure"), ("cost_unknown", "cost_unknown")]
)
def test_provider_errors_and_unknown_consumption_stop_at_once(tmp_path, reason, expected):
    module = load_script()
    c = Collab([failed(reason)])
    result = go(module, c, tmp_path)
    assert result["stop"] == expected and result["executed"] == 1 and c.calls == 1


def test_an_unknown_cost_in_a_run_makes_it_insufficient(tmp_path):
    module = load_script()
    led = ledger(tmp_path, budgets={"10.2": 0.50}, total=0.65)

    class Charging(Collab):
        async def run_agent(self, text, routed):
            led.record(entry("10.2", None, charged=0.013, basis="upper_bound"))
            return await super().run_agent(text, routed)

    c = Charging([good()])
    result = go(module, c, tmp_path, runs=2, led=led)
    assert result["runs"][0]["technical_sufficiency"]["failed"] == ["no_integrity_failure"] and c.calls == 2


def test_insufficient_budget_stops_without_further_calls(tmp_path):
    module = load_script()
    c = Collab([incomplete()], raise_at=2)
    result = go(module, c, tmp_path)
    assert result["stop"] == "insufficient_budget" and c.calls == 2 and result["executed"] == 1


def test_the_80_percent_rule_still_applies_before_a_new_run(tmp_path):
    module = load_script()
    led = ledger(tmp_path, budgets={"10.2": 0.50}, total=0.65)
    led.record(entry("10.2", 0.41))
    c = Collab([good()])
    result = go(module, c, tmp_path, led=led)
    assert result["stop"] == "stop_policy_80_percent" and c.calls == 0 and c.classified == 0


def test_cancellation_propagates_and_no_call_follows(tmp_path):
    module = load_script()
    c = Collab([incomplete()], cancel_at=2)
    with pytest.raises(asyncio.CancelledError):
        go(module, c, tmp_path)
    assert c.calls == 2


@pytest.mark.parametrize(
    "mutate,failed_check",
    [
        (lambda r: setattr(r, "calculation", None), "deterministic_calculation_executed"),
        (lambda r: setattr(r.trace.steps[0].actions[0], "status", "invalid_arguments"), "real_search_recorded"),
        (
            lambda r: setattr(
                r.trace.steps[1].actions[0],
                "arguments",
                {"components": [{"name": "Auth service", "reference_amounts": [9], "source_ids": [99]}]},
            ),
            "references_verified_in_the_run_ledger",
        ),
        (lambda r: setattr(r, "error_kind", "internal"), "no_integrity_failure"),
    ],
)
def test_each_sufficiency_requirement_is_enforced_independently(tmp_path, mutate, failed_check):
    module = load_script()
    r = good()
    mutate(r)
    verdict = module.technical_sufficiency(r, module.agent_run_evidence(r, MANIFEST))
    assert verdict["sufficient"] is False and failed_check in verdict["failed"]


def test_no_manifest_or_missing_evidence_is_insufficient():
    module = load_script()
    r = good()
    assert "valid_manifest" in module.technical_sufficiency(r, module.agent_run_evidence(r, None))["failed"]
    assert "required_evidence_present" in module.technical_sufficiency(r, {})["failed"]


def test_the_router_evaluation_10_7_does_not_use_the_sufficiency_stop():
    import inspect

    module = load_script()
    source = inspect.getsource(module)
    start = source.index("# --- activity 10.7")
    assert "technical_sufficiency" not in source[start:]
