"""Iteration budget of the Recovery Agent (Session 12 refined, STOP-04 corrective experiment). OFFLINE.

`real.PROFILE` is now the corrective profile (16); the first demonstration used 8.

Proves, with a scripted provider that behaves like the real run (ONE tool call per iteration), that seven candidates
need 15 provider calls: with the 8 of the first demonstration the run stops by `max_iterations` exactly as in the first demonstration,
with 16 it completes. The approved real profile is not modified here: it is only compared.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import task_recovery_real as real  # noqa: E402

from app.config import Settings  # noqa: E402
from app.domain.task_recovery import TaskRecoveryConductor  # noqa: E402
from app.generation.rag.task_hours import TaskHoursEstimator  # noqa: E402
from tests._agent_fakes import FakeResponsesClient, message_item  # noqa: E402
from tests._task_recovery import (  # noqa: E402
    AUTH,
    PRICES,
    ScriptedRetriever,
    client_for,
    derive_call,
    modules,
    resp,
    search_call,
    task_chunk,
)

CANDIDATES = 7
# Prompt tokens per iteration observed in the first real run (iterations 2-8) and extrapolated at the same rate.
INPUT_TOKENS = [2400, 2588, 2783, 3770, 3973, 4856, 4994, 5892, 6100, 7000, 7200, 8100, 8300, 9200, 9400, 9600]


def profile(iterations: int) -> Settings:
    values = {**real.PROFILE, "agent_max_iterations": iterations}
    return Settings(llm_provider="openai", openai_api_key="sk-test", _env_file=None, model_prices=PRICES, **values)


def retriever():
    marks = {}
    for k in range(1, CANDIDATES + 1):
        marks[f"Task: Cand {k}"] = [task_chunk(900 + k, 99, 0.90)]  # far: initial has_match=false
        marks[f"Task: reform {k}"] = [task_chunk(100 * k + 1, 30, 0.20), task_chunk(100 * k + 2, 40, 0.30)]
    return ScriptedRetriever(marks)


def sequential_script():
    """search t01, derive t01, search t02, ... one tool call per iteration, then a closing message."""
    out, n = [], 0
    for k in range(1, CANDIDATES + 1):
        tid = f"t{k:02d}"
        n += 1
        out.append(
            resp([search_call(tid, f"reform {k}", f"s{k}")], n, input_tokens=INPUT_TOKENS[n - 1], output_tokens=150)
        )
        n += 1
        out.append(
            resp(
                [derive_call(tid, [100 * k + 1, 100 * k + 2], f"d{k}")],
                n,
                input_tokens=INPUT_TOKENS[n - 1],
                output_tokens=100,
            )
        )
    n += 1
    out.append(resp([message_item("All derived.")], n, input_tokens=INPUT_TOKENS[n - 1], output_tokens=60))
    return out


async def run(iterations: int):
    cfg = profile(iterations)
    ret = retriever()
    fake = FakeResponsesClient(sequential_script())
    conductor = TaskRecoveryConductor(cfg, TaskHoursEstimator(cfg, ret), ret, client_for(cfg, fake))
    outcome = await conductor.recover(
        modules(("Ops", [f"Cand {k}" for k in range(1, CANDIDATES + 1)])), authorization=AUTH
    )
    return outcome, fake


def test_the_corrective_profile_differs_from_the_first_demonstration_only_in_the_iteration_limit():
    first, corrective = profile(8), profile(16)
    changed = {k for k in real.PROFILE if getattr(first, k) != getattr(corrective, k)}
    assert changed == {"agent_max_iterations"}
    assert real.PROFILE["agent_max_iterations"] == 16 and corrective.agent_max_iterations == 16
    assert real.PROFILE == {**real.PROFILE, "agent_max_iterations": 16}
    assert (corrective.agent_max_tool_calls, corrective.agent_max_total_tokens) == (15, 100_000)
    assert (corrective.agent_max_seconds, corrective.agent_max_cost_usd) == (300, 0.40)


async def test_with_the_approved_eight_iterations_seven_candidates_reproduce_the_first_demonstration():
    outcome, fake = await run(8)
    e = outcome.evidence
    assert e.stopped_reason == "max_iterations" and e.applied is False and e.accepted_recoveries == ()
    assert e.computed_derivations == ("t01", "t02", "t03")  # exactly the three of the real run
    assert len(fake.requests) == 8
    # the 8th response asked to derive t04: its tool call was NOT executed because the iteration limit was reached
    assert e.usage["tool_calls"] == 7 and e.usage["iterations"] == 8


async def test_with_sixteen_iterations_seven_candidates_complete_normally_below_every_limit():
    outcome, fake = await run(16)
    e = outcome.evidence
    assert e.stopped_reason == "completed" and e.applied is True and e.error_kind is None
    assert set(e.accepted_recoveries) == {f"t{k:02d}" for k in range(1, CANDIDATES + 1)}
    assert e.usage["iterations"] == 15 < 16  # 14 tool iterations + 1 closing message
    assert e.usage["tool_calls"] == 14 <= 15
    total = e.usage["input_tokens"] + e.usage["output_tokens"]
    assert total < 100_000 and e.usage["cost_usd"] < 0.40
    assert all(t.has_match for t in outcome.result.tasks)  # every candidate now has derived hours


async def test_the_closing_message_is_what_consumes_the_last_iteration():
    outcome, fake = await run(15)  # 14 tool iterations + the closing message fit exactly
    assert outcome.evidence.stopped_reason == "completed"
    outcome14, _ = await run(14)  # the 14th response still asks for a tool: the limit stops it before executing it
    assert outcome14.evidence.stopped_reason == "max_iterations" and outcome14.evidence.applied is False
