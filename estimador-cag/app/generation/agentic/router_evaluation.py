"""Offline harness for the labelled complexity-router dataset (Session 12).

Loads `data/complexity_router/cases.json` and scores any classifier callable against the labels. The classifier only
ever receives the TRANSCRIPT text: the expected components and labels are for scoring and are never handed to it.

What this is and is not: with a scripted fake it tests the harness (loading, scoring, thresholds). Only a run with the
real configured model measures the hypothesis rule and the manifest completeness. This module makes no model call.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from app.generation.agentic.complexity_router import ComplexityClassificationError, RouterOutcome

MATCHING_METHOD = (
    "keyword: a produced component matches an expected one when any of the expected keywords (casefolded) appears in "
    "its name or description; matching is one-to-one (each produced component and each expected component is used at "
    "most once, greedy in dataset order); recall = matched/expected, precision = matched/produced, F1 harmonic mean; "
    "a case with no expected and no produced components scores 1.0 on all three"
)
DEFAULT_DATASET_DIR = Path(__file__).resolve().parents[3] / "data" / "complexity_router"


@dataclass(frozen=True)
class ExpectedComponent:
    name: str
    keywords: tuple[str, ...]


@dataclass(frozen=True)
class RouterCase:
    id: str
    category: str
    source: str
    transcript: str
    transcript_sha256: str
    expected_strategy: str | None  # None when `expected_scope` is "none"
    expected_scope: str  # "estimable" | "none"
    expected_independent_components: int
    needs_differentiated_retrieval: bool
    expected_components: tuple[ExpectedComponent, ...]
    expected_scope_uncertainty: str | None
    justification: str


@dataclass(frozen=True)
class Approval:
    strategy_accuracy_min: float
    required_correct_case_ids: tuple[str, ...]
    manifest_recall_min: float


@dataclass(frozen=True)
class RouterDataset:
    version: int
    frozen_on: str
    cases: tuple[RouterCase, ...]
    approval: Approval
    cases_sha256: str


@dataclass(frozen=True)
class CaseResult:
    case_id: str
    strategy_correct: bool
    actual_strategy: str
    manifest_recall: float
    independent_count_matches: bool
    manifest_precision: float = 1.0
    produced_components: int = 0
    matched_components: int = 0


@dataclass(frozen=True)
class EvaluationReport:
    results: tuple[CaseResult, ...]
    strategy_accuracy: float
    manifest_recall: float
    required_cases_correct: bool
    meets_threshold: bool
    failed_case_ids: tuple[str, ...]
    # Diagnostics recorded for the real evaluation (task 10.7); they do not change the approval thresholds.
    manifest_precision: float = 1.0
    manifest_f1: float = 1.0
    routing_false_positives: tuple[str, ...] = ()  # agent chosen, rag (or none) expected
    routing_false_negatives: tuple[str, ...] = ()  # rag chosen, agent expected
    matching_method: str = MATCHING_METHOD


def load_dataset(directory: Path = DEFAULT_DATASET_DIR) -> RouterDataset:
    raw = (directory / "cases.json").read_bytes()
    doc = json.loads(raw)
    cases = []
    for item in doc["cases"]:
        data = (directory / item["transcript"]).read_bytes()
        cases.append(
            RouterCase(
                id=item["id"],
                category=item["category"],
                source=item["source"],
                transcript=data.decode("utf-8"),
                transcript_sha256=hashlib.sha256(data).hexdigest(),
                expected_strategy=item["expected_strategy"],
                expected_scope=item.get("expected_scope", "estimable"),
                expected_independent_components=item["expected_independent_components"],
                needs_differentiated_retrieval=item["needs_differentiated_retrieval"],
                expected_components=tuple(
                    ExpectedComponent(c["name"], tuple(k.casefold() for k in c["keywords"]))
                    for c in item["expected_components"]
                ),
                expected_scope_uncertainty=item.get("expected_scope_uncertainty"),
                justification=item["justification"],
            )
        )
    approval = doc["approval"]
    return RouterDataset(
        version=doc["version"],
        frozen_on=doc["frozen_on"],
        cases=tuple(cases),
        approval=Approval(
            strategy_accuracy_min=approval["strategy_accuracy_min"],
            required_correct_case_ids=tuple(approval["required_correct_case_ids"]),
            manifest_recall_min=approval["manifest_recall_min"],
        ),
        cases_sha256=hashlib.sha256(raw).hexdigest(),
    )


def match_components(case: RouterCase, outcome: RouterOutcome) -> int:
    """One-to-one keyword matching between expected and produced components (see `MATCHING_METHOD`)."""
    if outcome.manifest is None:
        return 0
    produced = [f"{c.name} {c.description}".casefold() for c in outcome.manifest.components]
    used: set[int] = set()
    matched = 0
    for expected in case.expected_components:
        for index, text in enumerate(produced):
            if index not in used and any(k in text for k in expected.keywords):
                used.add(index)
                matched += 1
                break
    return matched


def manifest_recall(case: RouterCase, outcome: RouterOutcome) -> float:
    """Share of expected components matched by a produced component."""
    if not case.expected_components:
        return 1.0 if outcome.manifest is None else 0.0  # nothing expected: any produced component is a fabrication
    return match_components(case, outcome) / len(case.expected_components)


def manifest_precision(case: RouterCase, outcome: RouterOutcome) -> float:
    produced = 0 if outcome.manifest is None else len(outcome.manifest.components)
    if produced == 0:
        return 1.0 if not case.expected_components else 0.0
    return match_components(case, outcome) / produced


def _f1(precision: float, recall: float) -> float:
    return 0.0 if precision + recall == 0 else 2 * precision * recall / (precision + recall)


def _actual(outcome: RouterOutcome) -> str | None:
    return outcome.decision.strategy if outcome.decision is not None else None


def failed_result(case: RouterCase) -> CaseResult:
    """A failed classification (provider, timeout, invalid output) is an INCORRECT result of that case: it is never
    skipped and never counted as "no scope"."""
    return CaseResult(case.id, False, "error", 0.0, False, 0.0, 0, 0)


def score_outcome(case: RouterCase, outcome: RouterOutcome) -> CaseResult:
    actual = _actual(outcome)
    return CaseResult(
        case_id=case.id,
        strategy_correct=actual == case.expected_strategy,
        actual_strategy=actual or "none",
        manifest_recall=manifest_recall(case, outcome),
        independent_count_matches=(
            outcome.assessment.independent_component_count == case.expected_independent_components
        ),
        manifest_precision=manifest_precision(case, outcome),
        produced_components=0 if outcome.manifest is None else len(outcome.manifest.components),
        matched_components=match_components(case, outcome),
    )


def build_report(dataset: RouterDataset, results: list[CaseResult]) -> EvaluationReport:
    """The report of a COMPLETE repetition (every case of the dataset, in any outcome)."""
    accuracy = sum(r.strategy_correct for r in results) / len(results)
    recall = sum(r.manifest_recall for r in results) / len(results)
    precision = sum(r.manifest_precision for r in results) / len(results)
    required = all(r.strategy_correct for r in results if r.case_id in dataset.approval.required_correct_case_ids)
    expected_by_id = {c.id: c.expected_strategy for c in dataset.cases}
    return EvaluationReport(
        results=tuple(results),
        strategy_accuracy=accuracy,
        manifest_recall=recall,
        required_cases_correct=required,
        meets_threshold=(
            accuracy >= dataset.approval.strategy_accuracy_min
            and recall >= dataset.approval.manifest_recall_min
            and required
        ),
        failed_case_ids=tuple(r.case_id for r in results if not r.strategy_correct),
        manifest_precision=precision,
        manifest_f1=_f1(precision, recall),
        routing_false_positives=tuple(
            r.case_id for r in results if r.actual_strategy == "agent" and expected_by_id[r.case_id] != "agent"
        ),
        routing_false_negatives=tuple(
            r.case_id for r in results if r.actual_strategy != "agent" and expected_by_id[r.case_id] == "agent"
        ),
    )


async def evaluate(dataset: RouterDataset, classify: Callable[[str], Awaitable[RouterOutcome]]) -> EvaluationReport:
    """Run `classify(transcript)` over every case. The labels are never passed to it."""
    results: list[CaseResult] = []
    for case in dataset.cases:
        try:
            outcome = await classify(case.transcript)
        except ComplexityClassificationError:
            results.append(failed_result(case))
            continue
        results.append(score_outcome(case, outcome))
    return build_report(dataset, results)


def aggregate_repetitions(reports: list[EvaluationReport], dataset: RouterDataset) -> dict:
    """Aggregation of the repetitions of the real router evaluation (method fixed BEFORE any real run).

    * every repetition is reported on its own (accuracy, false positives and negatives, manifest precision, recall
    and F1);
    * the global figures are the MEAN over repetitions (all repetitions weigh the same: 14 cases each);
    * the verdict is `all_repetitions_pass`: EACH repetition must meet the unchanged thresholds. It is never the best
      repetition and never the mean that decides;
    * the required cases (academic and injection) must be correct in EVERY repetition;
    * cases whose routing differs between repetitions are listed as unstable (they are reported, not averaged away).
    """
    if not reports:
        raise ValueError("at least one repetition is required")
    n = len(reports)
    required = set(dataset.approval.required_correct_case_ids)
    per_case: dict[str, list[str]] = {}
    for report in reports:
        for result in report.results:
            per_case.setdefault(result.case_id, []).append(result.actual_strategy)
    return {
        "repetitions": [
            {
                "strategy_accuracy": r.strategy_accuracy,
                "manifest_precision": r.manifest_precision,
                "manifest_recall": r.manifest_recall,
                "manifest_f1": r.manifest_f1,
                "routing_false_positives": list(r.routing_false_positives),
                "routing_false_negatives": list(r.routing_false_negatives),
                "failed_case_ids": list(r.failed_case_ids),
                "meets_threshold": r.meets_threshold,
            }
            for r in reports
        ],
        "global_mean": {
            "strategy_accuracy": sum(r.strategy_accuracy for r in reports) / n,
            "manifest_precision": sum(r.manifest_precision for r in reports) / n,
            "manifest_recall": sum(r.manifest_recall for r in reports) / n,
            "manifest_f1": sum(r.manifest_f1 for r in reports) / n,
        },
        "worst_repetition_accuracy": min(r.strategy_accuracy for r in reports),
        "required_cases_correct_in_every_repetition": all(r.required_cases_correct for r in reports),
        "required_cases": sorted(required),
        "unstable_cases": sorted(c for c, values in per_case.items() if len(set(values)) > 1),
        "all_repetitions_pass": all(r.meets_threshold for r in reports),
        "matching_method": reports[0].matching_method,
        "thresholds": {
            "strategy_accuracy_min": dataset.approval.strategy_accuracy_min,
            "manifest_recall_min": dataset.approval.manifest_recall_min,
        },
    }
