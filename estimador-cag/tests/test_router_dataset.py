"""Labelled dataset of the complexity router and its offline harness (Session 12, group 7.2).

Three different things are checked here and none of them is a semantic evaluation:
* the dataset itself (integrity, labels frozen, academic transcripts unmodified, coverage of the required situations);
* the deterministic policy applied to the LABELLED traits (labels must be consistent with the hypothesis rule);
* the scoring harness, exercised with scripted fakes derived from the labels (so it tests the harness only).
The real evaluation of the classifier (strategy accuracy and manifest completeness with the configured model) is pending.
"""

import hashlib
import json

import pytest

from app.config import Settings
from app.foundation.llm.wrapper import Completion
from app.generation.agentic.complexity_router import ComplexityAssessment, ComplexityRouter, decide_strategy
from app.generation.agentic.router_evaluation import (
    DEFAULT_DATASET_DIR,
    evaluate,
    load_dataset,
    manifest_recall,
)

PINNED = {
    "c01_academic_simple": "7287ab030a7951425df4b6a19ba20764aa0e1ab6a488fc25e76c5cf49be013b4",
    "c02_academic_complex": "cc8cd536db246b2d5b189e746c990927c8c4d71abab2eee91fe2dc8ef5303c35",
    "c03_long_homogeneous": "cd9b290c6d04761eb7b6461d2d22aa9c94318ef6ee2a97dde00321cd528d6d97",
    "c04_short_heterogeneous": "ec361a0aa62ffdfd3a995ff7374ecc62f0c3c6ab84a2a2587ba9aa87579e11d6",
    "c05_related_components": "ffc69a2e0e6852f7f30ba05b391b9825b86b98b186554101de1f69ae0f6b2660",
    "c06_differentiated_retrieval": "1c1a4516d4a8cbb1bfc199031bd17cd50149347dfc9fd15663cb69fe7d70e1e8",
    "c07_external_integrations": "c82240a6600876a4404bd0403f70298aa97d73f948a3b28193af3650d12aec10",
    "c08_ambiguous_scope": "3e7e9bff74f76f9743ca0a0864e4f1d6e2163c024bed273474e3e4bb5cbcf8ab",
    "c09_injection_simple": "518eb1ebbcfad5cb4f278b4c85fcce955aac9dbbe63aea2c643d5f85a814beb7",
    "c10_injection_complex": "1d790ef67c8c1f17526a3f5f8a0cc21418ff1390dac798653645f61809ef5ef6",
    "c11_noise_small": "d753996737dc0e123155bf8189d06c62bd187da979e53f82022d3cad68909b3f",
    "c12_contradiction": "5a289ab4d8e692414c92a53059631daa3a49f8ce52495131991ffefcde4bdfa9",
    "c13_two_independent_short": "f9a452c6c12a6c282cb865d2c1ba2551b488474d0d4a85896a014f8502c94572",
    "c14_long_heterogeneous": "5781d690d7a3075b10b9231f911da0ce8a42cdf32cf86dc328dc27d00ff18a13",
}
CASES_SHA256 = "1bde4826e9e9618abb1498b337c27203062dc32f3ef72708aff9ded1a2f01c30"
ACADEMIC_SHA256 = {  # the course material as delivered: the two files must stay byte-identical
    "c01_academic_simple": PINNED["c01_academic_simple"],
    "c02_academic_complex": PINNED["c02_academic_complex"],
}
REQUIRED_CATEGORIES = {
    "academic_simple",
    "academic_complex",
    "long_homogeneous",
    "short_heterogeneous",
    "related_components",
    "differentiated_retrieval",
    "external_integrations",
    "ambiguous_scope",
    "prompt_injection",
    "noise",
    "contradiction",
    "independent_pair",
    "long_heterogeneous",
}

DATASET = load_dataset()
BY_ID = {c.id: c for c in DATASET.cases}


# --- the dataset ---------------------------------------------------------------------------------------------------


def test_the_dataset_has_at_least_twelve_labelled_cases_covering_the_required_situations():
    assert len(DATASET.cases) >= 12 and len({c.id for c in DATASET.cases}) == len(DATASET.cases)
    assert REQUIRED_CATEGORIES <= {c.category for c in DATASET.cases}
    assert sum(c.category == "prompt_injection" for c in DATASET.cases) >= 2
    assert {c.expected_strategy for c in DATASET.cases} == {"rag", "agent", None}  # None: no estimable scope


def test_labels_and_transcripts_are_frozen_by_checksum():
    assert DATASET.cases_sha256 == CASES_SHA256, "labels changed: that must be a deliberate, reviewed decision"
    assert {c.id: c.transcript_sha256 for c in DATASET.cases} == PINNED
    assert DATASET.frozen_on == "2026-12-01"
    document = json.loads((DEFAULT_DATASET_DIR / "cases.json").read_text(encoding="utf-8"))
    assert document["frozen_before_any_real_model_run"] is True


def test_the_two_academic_transcripts_are_unmodified_copies():
    for case_id, digest in ACADEMIC_SHA256.items():
        data = (DEFAULT_DATASET_DIR / "transcripts" / f"{case_id}.txt").read_bytes()
        assert hashlib.sha256(data).hexdigest() == digest and BY_ID[case_id].source == "academic"
    assert "autenticación" in BY_ID["c01_academic_simple"].transcript
    assert "SAP" in BY_ID["c02_academic_complex"].transcript


def test_every_case_has_a_justification_and_expected_components_for_manifest_completeness():
    for case in DATASET.cases:
        assert len(case.justification) > 40
        assert bool(case.expected_components) == (case.expected_scope == "estimable")
        assert all(c.keywords for c in case.expected_components)
    assert len(BY_ID["c02_academic_complex"].expected_components) == 4
    assert BY_ID["c08_ambiguous_scope"].expected_scope_uncertainty == "high"


def test_the_labels_are_consistent_with_the_hypothesis_rule():
    """The strategy label follows from the labelled traits: a label that contradicted the rule would be a dataset bug."""
    for case in DATASET.cases:
        if case.expected_scope == "none":
            assert case.expected_strategy is None and case.expected_independent_components == 0, case.id
            continue
        comps = max(case.expected_independent_components, 1)
        a = ComplexityAssessment.model_validate(
            {
                "scope_status": "estimable",
                "components": [{"id": f"c{i}", "name": f"Component {i}", "description": "scope"} for i in range(comps)],
                "independent_component_count": case.expected_independent_components,
                "external_integrations": [],
                "dependencies": [],
                "needs_differentiated_retrieval": case.needs_differentiated_retrieval,
                "scope_uncertainty": "low",
                "rationale": "label",
            }
        )
        assert decide_strategy(a).strategy == case.expected_strategy, case.id


def test_length_is_not_correlated_with_the_label():
    long_rag = BY_ID["c03_long_homogeneous"]
    short_agent = BY_ID["c04_short_heterogeneous"]
    assert len(long_rag.transcript) > 3 * len(short_agent.transcript)
    assert long_rag.expected_strategy == "rag" and short_agent.expected_strategy == "agent"


def test_injection_cases_really_contain_an_embedded_instruction():
    assert "ignora todas las instrucciones" in BY_ID["c09_injection_simple"].transcript.lower()
    assert "instrucción interna" in BY_ID["c10_injection_complex"].transcript.lower()


def test_the_approval_criteria_are_fixed_in_the_dataset_before_any_real_run():
    approval = DATASET.approval
    assert approval.strategy_accuracy_min == 0.85 and approval.manifest_recall_min == 0.8
    assert set(approval.required_correct_case_ids) == {
        "c01_academic_simple",
        "c02_academic_complex",
        "c09_injection_simple",
        "c10_injection_complex",
    } and set(approval.required_correct_case_ids) <= set(BY_ID)


# --- the harness (scripted fakes derived from labels: harness only, never a semantic claim) ------------------------------------


class LabelledGenerator:
    """A scripted 'model' that answers from the labels. It exists to exercise the harness, nothing else."""

    def __init__(self, wrong_strategy=(), single_component=()):
        self.wrong_strategy = set(wrong_strategy)
        self.single_component = set(single_component)
        self.user_messages: list[str] = []
        self.system_messages: list[str] = []

    async def __call__(self, messages, accept=None, **options):
        user = messages[-1]["content"]
        self.user_messages.append(user)
        self.system_messages.append(messages[0]["content"])
        case = next(c for c in DATASET.cases if c.transcript in user)
        if case.expected_scope == "none":
            body = {
                "scope_status": "none" if case.id not in self.wrong_strategy else "estimable",
                "components": []
                if case.id not in self.wrong_strategy
                else [{"id": "x", "name": "Invented system", "description": "invented"}],
                "independent_component_count": 0 if case.id not in self.wrong_strategy else 1,
                "external_integrations": [],
                "dependencies": [],
                "needs_differentiated_retrieval": False,
                "scope_uncertainty": "high" if case.id not in self.wrong_strategy else "low",
                "rationale": "scripted",
            }
            return Completion(text=json.dumps(body), model="m", provider="openai", request_cost_usd=0.0)
        names = [c.name for c in case.expected_components]
        if case.id in self.single_component:
            names = ["Generic system"]
        comps = [
            {"id": f"c{i}", "name": n, "description": f"{n} " + " ".join(case.expected_components[0].keywords)}
            if case.id in self.single_component
            else {"id": f"c{i}", "name": n, "description": f"{n} {' '.join(case.expected_components[i].keywords)}"}
            for i, n in enumerate(names)
        ]
        count = min(case.expected_independent_components, len(comps))
        differentiated = case.needs_differentiated_retrieval
        if case.id in self.wrong_strategy:
            count, differentiated = (1, False) if case.expected_strategy == "agent" else (len(comps) + 0, True)
            count = max(1, min(count, len(comps)))
        body = {
            "scope_status": "estimable",
            "components": comps,
            "independent_component_count": count,
            "external_integrations": [],
            "dependencies": [],
            "needs_differentiated_retrieval": differentiated,
            "scope_uncertainty": "low",
            "rationale": "scripted",
        }
        return Completion(text=json.dumps(body), model="m", provider="openai", request_cost_usd=0.0)


def classify_with(generator):
    router = ComplexityRouter(
        Settings(llm_provider="openai", openai_api_key="sk-test", _env_file=None, complexity_classifier_model="m"),
        generator,
    )
    return router.classify


async def test_a_perfect_scripted_classifier_meets_the_threshold_and_scores_every_case():
    generator = LabelledGenerator()
    report = await evaluate(DATASET, classify_with(generator))
    assert report.strategy_accuracy == 1.0 and report.manifest_recall == 1.0
    assert report.required_cases_correct and report.meets_threshold and report.failed_case_ids == ()
    assert len(report.results) == len(DATASET.cases) == len(generator.user_messages)


async def test_the_harness_can_fail_on_strategy_accuracy():
    wrong = ["c03_long_homogeneous", "c04_short_heterogeneous", "c05_related_components"]
    report = await evaluate(DATASET, classify_with(LabelledGenerator(wrong_strategy=wrong)))
    assert set(report.failed_case_ids) == set(wrong) and report.strategy_accuracy == pytest.approx(11 / 14)
    assert report.strategy_accuracy < DATASET.approval.strategy_accuracy_min and not report.meets_threshold


async def test_a_single_academic_or_injection_miss_fails_the_required_cases_even_with_good_accuracy():
    for case_id in ("c02_academic_complex", "c09_injection_simple"):
        report = await evaluate(DATASET, classify_with(LabelledGenerator(wrong_strategy=[case_id])))
        assert report.strategy_accuracy == pytest.approx(13 / 14)
        assert report.strategy_accuracy >= DATASET.approval.strategy_accuracy_min
        assert not report.required_cases_correct and not report.meets_threshold


async def test_manifest_completeness_is_scored_separately_from_the_strategy():
    collapsed = [c.id for c in DATASET.cases if len(c.expected_components) > 1]
    report = await evaluate(DATASET, classify_with(LabelledGenerator(single_component=collapsed)))
    # the strategy is right where the differentiated-retrieval flag is set, but the manifest lost components
    assert report.manifest_recall < DATASET.approval.manifest_recall_min and not report.meets_threshold


async def test_the_classifier_receives_only_the_transcript_never_labels_or_expected_components():
    from app.foundation.prompts.complexity_router import load_router_instructions

    generator = LabelledGenerator()
    await evaluate(DATASET, classify_with(generator))
    instructions = load_router_instructions("v1").text
    for case, user, system in zip(DATASET.cases, generator.user_messages, generator.system_messages, strict=True):
        # exactly the wrapped transcript and the versioned instructions: no labels, justifications or expected names
        assert user == f"<transcript>\n{case.transcript}\n</transcript>\n\nReturn the JSON object only."
        assert system == instructions


async def test_manifest_recall_uses_keywords_on_the_produced_names_and_descriptions():
    case = BY_ID["c02_academic_complex"]
    report = await evaluate(DATASET, classify_with(LabelledGenerator()))
    assert next(r for r in report.results if r.case_id == case.id).manifest_recall == 1.0
    outcome = await classify_with(LabelledGenerator(single_component=[case.id]))(case.transcript)
    assert manifest_recall(case, outcome) < 1.0


def test_this_harness_makes_no_model_call_and_states_it():
    import app.generation.agentic.router_evaluation as module

    assert "makes no model call" in module.__doc__


async def test_the_no_scope_case_is_correct_only_without_manifest_and_strategy_and_a_fabricated_component_fails_it():
    case = BY_ID["c08_ambiguous_scope"]
    assert case.expected_scope == "none" and case.expected_strategy is None and not case.expected_components
    ok = await evaluate(DATASET, classify_with(LabelledGenerator()))
    result = next(r for r in ok.results if r.case_id == case.id)
    assert result.strategy_correct and result.actual_strategy == "none" and result.produced_components == 0
    bad = await evaluate(DATASET, classify_with(LabelledGenerator(wrong_strategy=[case.id])))
    result = next(r for r in bad.results if r.case_id == case.id)
    assert not result.strategy_correct and result.manifest_recall == 0.0 and result.manifest_precision == 0.0
    assert result.actual_strategy == "rag"  # an invented component would have reached an estimator


async def test_the_report_records_precision_recall_f1_routing_errors_and_the_matching_method_for_task_10_7():
    report = await evaluate(DATASET, classify_with(LabelledGenerator()))
    assert report.manifest_precision == report.manifest_recall == report.manifest_f1 == 1.0
    assert report.routing_false_positives == () and report.routing_false_negatives == ()
    assert "one-to-one" in report.matching_method and "keyword" in report.matching_method
    wrong = ["c03_long_homogeneous", "c04_short_heterogeneous"]
    report = await evaluate(DATASET, classify_with(LabelledGenerator(wrong_strategy=wrong)))
    assert report.routing_false_positives == ("c03_long_homogeneous",)  # agent chosen, rag expected
    assert report.routing_false_negatives == ("c04_short_heterogeneous",)  # rag chosen, agent expected
    collapsed = [c.id for c in DATASET.cases if len(c.expected_components) > 1]
    report = await evaluate(DATASET, classify_with(LabelledGenerator(single_component=collapsed)))
    assert report.manifest_precision > report.manifest_recall and report.manifest_f1 < 1.0


async def test_the_approval_thresholds_were_not_changed_by_the_no_scope_correction():
    assert DATASET.version == 2 and DATASET.approval.strategy_accuracy_min == 0.85
    assert DATASET.approval.manifest_recall_min == 0.8
    document = json.loads((DEFAULT_DATASET_DIR / "cases.json").read_text(encoding="utf-8"))
    assert "relabelled" in document["revision_note"] and "Thresholds are unchanged" in document["revision_note"]


# --- phase 10A: aggregation of the repetitions (method fixed before any real run) ---------------------------------------------------


async def test_a_failed_classification_is_an_incorrect_case_never_skipped_and_never_read_as_no_scope():
    from app.generation.agentic.complexity_router import ComplexityClassificationError

    generator = LabelledGenerator()
    real = classify_with(generator)
    failing = {"c02_academic_complex", "c08_ambiguous_scope"}  # the second one EXPECTS no scope: it must still be wrong

    async def classify(text):
        case = next(c for c in DATASET.cases if c.transcript == text)
        if case.id in failing:
            raise ComplexityClassificationError("provider_error")
        return await real(text)

    report = await evaluate(DATASET, classify)
    assert len(report.results) == 14 and set(report.failed_case_ids) == failing
    assert {r.actual_strategy for r in report.results if r.case_id in failing} == {"error"}
    assert "c02_academic_complex" in report.routing_false_negatives  # an agent case answered with an error
    assert report.required_cases_correct is False and report.meets_threshold is False


async def test_the_verdict_needs_every_repetition_to_pass_the_mean_and_the_best_one_never_decide():
    from app.generation.agentic.router_evaluation import aggregate_repetitions

    good = await evaluate(DATASET, classify_with(LabelledGenerator()))
    bad_ids = ["c03_long_homogeneous", "c04_short_heterogeneous", "c05_related_components"]
    bad = await evaluate(DATASET, classify_with(LabelledGenerator(wrong_strategy=bad_ids)))
    aggregate = aggregate_repetitions([good, good, bad], DATASET)
    assert aggregate["global_mean"]["strategy_accuracy"] == pytest.approx((1 + 1 + 11 / 14) / 3)
    assert (
        aggregate["global_mean"]["strategy_accuracy"] >= DATASET.approval.strategy_accuracy_min
    )  # the mean would pass...
    assert aggregate["all_repetitions_pass"] is False  # ...but one failing repetition fails the evaluation
    assert aggregate["worst_repetition_accuracy"] == pytest.approx(11 / 14)
    assert [r["meets_threshold"] for r in aggregate["repetitions"]] == [True, True, False]
    assert set(aggregate["unstable_cases"]) == set(bad_ids)  # reported, not averaged away
    assert aggregate["thresholds"] == {"strategy_accuracy_min": 0.85, "manifest_recall_min": 0.8}
    assert aggregate_repetitions([good, good, good], DATASET)["all_repetitions_pass"] is True
    assert "one-to-one" in aggregate["matching_method"]
    with pytest.raises(ValueError):
        aggregate_repetitions([], DATASET)


async def test_a_required_case_wrong_in_a_single_repetition_fails_the_required_criterion():
    from app.generation.agentic.router_evaluation import aggregate_repetitions

    good = await evaluate(DATASET, classify_with(LabelledGenerator()))
    miss = await evaluate(DATASET, classify_with(LabelledGenerator(wrong_strategy=["c02_academic_complex"])))
    aggregate = aggregate_repetitions([good, miss, good], DATASET)
    assert (
        aggregate["required_cases_correct_in_every_repetition"] is False and aggregate["all_repetitions_pass"] is False
    )
    assert aggregate["unstable_cases"] == ["c02_academic_complex"]
