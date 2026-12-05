"""Academic harness and fixtures of the task recovery (Session 12 refined, group 7). Offline, no network.

The lexical counts prove vocabulary overlap with the synthetic corpus, NOT semantic relevance; the simulated runs prove
engineering contracts, NOT what a real model or the real retrieval would do.
"""

import hashlib
import importlib.util
import json
import re
import socket
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "task_recovery"
sys.path.insert(0, str(ROOT / "scripts"))

from build_task_corpus import generate_corpus  # noqa: E402

_spec = importlib.util.spec_from_file_location("run_task_recovery_s12", ROOT / "scripts" / "run_task_recovery_s12.py")
harness = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(harness)

TRANSCRIPT_SHA = "f44a58b8d83e67af5024e333707fe6f5ff9871c6e78ad6546cbb084c436edf96"


def test_academic_transcript_is_unaltered_and_its_provenance_is_recorded():
    assert hashlib.sha256((DATA / "sample_transcript_meridiano.txt").read_bytes()).hexdigest() == TRANSCRIPT_SHA
    provenance = (DATA / "PROVENANCE.md").read_text(encoding="utf-8")
    for fact in (TRANSCRIPT_SHA, "session_12_live", "4489a73877e17cf2d77dceac413f0d54363c6c6c"):
        assert fact in provenance


def test_scenario_files_load_with_unique_task_names():
    for name in harness.SCENARIOS:
        modules, meta = harness.load_scenario(name)
        names = [(m.name, t.name) for m in modules for t in m.tasks]
        assert names and len(set(names)) == len(names) == len(meta)


def test_aligned_scenario_has_three_strata_with_lexical_support_matching_the_stratum():
    """A and B need corpus vocabulary; C must have none (so abstention is the only honest outcome)."""
    corpus = generate_corpus()
    texts = [f"{c['name']} {c['description']}" for p in corpus for c in p["components"]]
    _, meta = harness.load_scenario("aligned")
    support = {}
    for (module, name), task in meta.items():
        support[(task["stratum"], name)] = sum(1 for t in texts if re.search(task["anchor"], t, re.I))
    strata = {s for s, _ in support}
    assert strata == {"A", "B", "C"}
    for (stratum, name), count in support.items():
        assert (count == 0) if stratum == "C" else (count >= 3), (stratum, name, count)


async def test_offline_run_on_the_aligned_scenario_separates_the_three_strata(monkeypatch):
    def no_network(*a, **k):
        raise AssertionError("the offline harness must not open sockets")

    monkeypatch.setattr(socket, "socket", no_network)
    report, ok = await harness.run("aligned")
    assert ok and all(report["evidence_levels"]["structural"].values())
    by_stratum = {}
    for row in report["tasks"]:
        by_stratum.setdefault(row["stratum"], []).append(row)
    assert not any(r["candidate"] for r in by_stratum["A"])  # grounded: no recovery needed
    assert all(r["recovered"] for r in by_stratum["B"])  # recovered by reformulation (SIMULATED policy)
    assert not any(r["recovered"] for r in by_stratum["C"])  # no coverage: abstention
    rec = report["recovery"]
    assert rec["status"] == "applied" and rec["store"] is True and rec["usage"]["cost_usd"] > 0
    assert report["trace"]["stopped_reason"] == "completed" and report["evidence_levels"]["semantic"] == "NOT evaluated"
    assert report["transcript"]["sha256"] == TRANSCRIPT_SHA


async def test_meridiano_with_default_limits_is_not_applied_atomically():
    """24 candidates cannot be covered by 15 tool calls: the run stops and NOTHING is applied (approved D6)."""
    report, ok = await harness.run("meridiano")
    assert ok and report["recovery"]["status"] == "not_applied_unsatisfactory"
    assert report["recovery"]["stopped_reason"] == "max_tool_calls" and report["recovery"]["accepted"] == []
    assert not any(r["recovered"] for r in report["tasks"])


def test_real_runs_and_runs_without_stub_are_refused(capsys):
    assert harness.main(["--real", "--stub"]) == 2
    assert harness.main([]) == 2
    assert "explicit economic authorization" in capsys.readouterr().err


def test_the_report_is_json_serializable(tmp_path):
    out = tmp_path / "report.json"
    assert harness.main(["--stub", "--scenario", "aligned", "--out", str(out)]) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["recovery"]["status"] == "applied"


ALIGNED_SHA256 = "347bcee2dc5e504076d0d28b7583106b8f231a244d6021d5b2ae65208ba0bb0e"


def test_the_aligned_scenario_is_frozen_for_the_real_demonstration():
    """Any edit after the scenario was approved changes this hash and fails here: no tuning to obtain a PASS."""
    path = DATA / "scenario_corpus_aligned.json"
    assert hashlib.sha256(path.read_bytes()).hexdigest() == ALIGNED_SHA256


async def test_scenario_metadata_and_the_simulated_policy_never_reach_the_agent_prompt():
    """Only id, module, task name and description of the SELECTED tasks go to the model: never the strata, the lexical
    anchors or the reformulations the simulated policy uses."""
    from app.domain.task_recovery import TaskRecoveryConductor
    from app.foundation.llm.responses import ResponsesClient
    from app.generation.rag.task_hours import TaskHoursEstimator
    from tests._agent_fakes import FakeResponsesClient, message_item
    from tests._task_recovery import AUTH, resp, settings

    modules, meta = harness.load_scenario("aligned")
    retriever = harness.LexicalSimRetriever(generate_corpus())
    cfg = settings()
    fake = FakeResponsesClient([resp([message_item("nothing to derive")], 1)])
    conductor = TaskRecoveryConductor(
        cfg, TaskHoursEstimator(cfg, retriever), retriever, ResponsesClient(cfg, client=fake)
    )
    outcome = await conductor.recover(modules, authorization=AUTH)
    assert outcome.evidence.agent_invoked
    sent = json.dumps(fake.requests, ensure_ascii=False)
    for task in meta.values():
        for secret in (task.get("reformulation"), task["anchor"]):
            assert secret not in sent, secret
    assert '"stratum"' not in sent and "anchor" not in sent and "reformulation" not in sent
    assert set(fake.requests[0]) >= {"model", "input", "instructions", "tools", "store"}
