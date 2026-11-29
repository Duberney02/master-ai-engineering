"""Aumentación del contexto (Sesión 11): compresión extractiva y reordenación de bordes, conmutables."""

from app.foundation.llm.runtime_config import RetrievalToggles
from app.generation.rag.quality.augmentation import augment_chunks, compress_chunk, compress_chunks, reorder_edges
from tests._fakes import openai_settings
from tests._grounded import (
    BRIEF,
    ESTIMATE_KEY,
    TRANSCRIPT,
    FakeRetriever,
    ScriptedGenerator,
    api_client,
    build_estimator,
    estimate_payload,
    make_chunk,
)

HEADERS = {"X-API-Key": ESTIMATE_KEY}
VERBOSE = "Project overview with plenty of filler words.\nComponent KYC onboarding. Estimated hours: 40\nMore filler text here.\nSee BUD-77 for the precedent."


def ids(chunks) -> list[int]:
    return [chunk.id for chunk in chunks]


def toggles(**kw) -> RetrievalToggles:
    base = RetrievalToggles.from_settings(openai_settings(augmentation_enabled=True))
    from dataclasses import replace

    return replace(base, **kw)


# --- Compresión ------------------------------------------------------------------------------------------------


def test_compression_keeps_only_lines_with_figures_or_identifiers():
    compressed = compress_chunk(make_chunk(1, content=VERBOSE))

    assert compressed.content == "Component KYC onboarding. Estimated hours: 40\nSee BUD-77 for the precedent."
    assert "filler" not in compressed.content


def test_compression_preserves_ids_and_metadata():
    chunks = [make_chunk(i, content=VERBOSE, document_id=500 + i, budget_id=f"B{i}") for i in (3, 1, 2)]

    compressed = compress_chunks(chunks)

    assert ids(compressed) == ids(chunks) == [3, 1, 2]
    assert [(c.document_id, c.budget_id, c.sector, c.distance) for c in compressed] == [
        (c.document_id, c.budget_id, c.sector, c.distance) for c in chunks
    ]


def test_a_chunk_without_figures_is_left_intact_rather_than_emptied():
    chunk = make_chunk(1, content="Only prose here.\nNothing quantitative at all.")

    assert compress_chunk(chunk) == chunk


# --- Reordenación de bordes ------------------------------------------------------------------------------------


def test_the_two_most_relevant_chunks_end_up_at_the_extremes():
    ranked = [make_chunk(i, distance=i / 10) for i in range(1, 6)]  # 1 es el más relevante

    reordered = reorder_edges(ranked)

    assert ids(reordered) == [1, 3, 5, 4, 2]
    assert reordered[0].id == 1 and reordered[-1].id == 2  # los dos mejores, en los bordes
    assert reordered[len(reordered) // 2].id == 5  # el peor, en el centro


def test_reordering_handles_short_lists():
    assert reorder_edges([]) == []
    assert ids(reorder_edges([make_chunk(1)])) == [1]
    assert ids(reorder_edges([make_chunk(1), make_chunk(2)])) == [1, 2]


def test_augment_applies_each_step_independently():
    chunks = [make_chunk(i, content=VERBOSE) for i in range(1, 5)]

    only_reorder = augment_chunks(chunks, compress=False, reorder=True)
    only_compress = augment_chunks(chunks, compress=True, reorder=False)

    assert ids(only_reorder) == [1, 3, 4, 2] and only_reorder[0].content == VERBOSE
    assert ids(only_compress) == [1, 2, 3, 4] and "filler" not in only_compress[0].content
    assert augment_chunks(chunks, compress=False, reorder=False) == chunks


# --- Integración en `assemble` ---------------------------------------------------------------------------------


def test_assemble_is_unchanged_without_augmentation():
    estimator = build_estimator()
    chunks = [make_chunk(i, content=VERBOSE) for i in (1, 2, 3)]

    result = estimator.assemble(chunks, toggles=toggles(augmentation_enabled=False))

    assert ids(result.kept_chunks) == [1, 2, 3] and "filler" in result.context_block


def test_assemble_augments_after_truncation_and_before_building_the_block():
    estimator = build_estimator()
    chunks = [make_chunk(i, content=VERBOSE) for i in (1, 2, 3, 4)]

    result = estimator.assemble(chunks, toggles=toggles())

    assert ids(result.kept_chunks) == [1, 3, 4, 2]
    assert "filler" not in result.context_block
    order = [int(part.split('"')[0]) for part in result.context_block.split('<source id="')[1:]]
    assert order == [1, 3, 4, 2] and result.dropped_count == 0
    assert result.token_count < estimator.assemble(chunks, toggles=toggles(augmentation_enabled=False)).token_count


def test_the_sub_toggles_apply_only_with_the_master_switch_on():
    estimator = build_estimator()
    chunks = [make_chunk(i, content=VERBOSE) for i in (1, 2, 3)]

    result = estimator.assemble(chunks, toggles=toggles(augmentation_enabled=False, augmentation_compress=True))

    assert "filler" in result.context_block
    reorder_only = estimator.assemble(chunks, toggles=toggles(augmentation_compress=False))
    assert "filler" in reorder_only.context_block and ids(reorder_only.kept_chunks) == [1, 3, 2]


def test_dropped_count_counts_the_truncation_not_the_augmentation():
    estimator = build_estimator()
    chunks = [make_chunk(i, content="word " * 400) for i in range(1, 6)]

    result = estimator.assemble(chunks, max_context_tokens=1000, toggles=toggles())

    assert result.dropped_count == len(chunks) - len(result.kept_chunks) > 0


async def test_the_pipeline_sends_the_augmented_context_to_the_generator():
    chunks = [make_chunk(i, content=VERBOSE) for i in (1, 2, 3)]
    generator = ScriptedGenerator(BRIEF, estimate_payload(source_ids=(1,)))
    estimator = build_estimator(generator, FakeRetriever(chunks), augmentation_enabled=True)

    await estimator.estimate_from_transcript(TRANSCRIPT)

    user = generator.user_messages()[1]
    assert "filler" not in user and "Estimated hours: 40" in user
    assert user.index('<source id="1"') < user.index('<source id="3"') < user.index('<source id="2"')


def test_the_assemble_stage_honours_the_effective_toggles(monkeypatch):
    chunks = [make_chunk(i, content=VERBOSE) for i in (1, 2, 3)]
    client = api_client(monkeypatch, build_estimator(augmentation_enabled=True))

    response = client.post(
        "/v1/estimate/stages/assemble", json={"chunks": [c.model_dump() for c in chunks]}, headers=HEADERS
    )

    body = response.json()
    assert response.status_code == 200 and "filler" not in body["context_block"]
    assert [c["id"] for c in body["kept_chunks"]] == [1, 3, 2]


# --- La compresión conserva la identidad de las cifras (corrección de la Sesión 11) ------------------------------------
#
# Antes la heurística miraba cada línea por separado y eliminaba `Component:` y `Description:` cuando no tenían cifras,
# dejando «Estimated hours: 140» sin el componente al que pertenece. Las pruebas anteriores no lo detectaban porque
# usaban chunks sintéticos de UNA línea («Component KYC onboarding. Estimated hours: 40»), nunca el formato real de varias
# líneas que produce `render_component_text`. Estas pruebas usan los chunks REALES del corpus.

import json  # noqa: E402
import sys  # noqa: E402
from pathlib import Path  # noqa: E402

from app.generation.rag.chunking.base import count_tokens  # noqa: E402
from app.generation.rag.chunking.structural import render_component_text  # noqa: E402
from app.generation.rag.schemas import Budget  # noqa: E402

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
import build_contradictions_s11  # noqa: E402
import build_task_corpus  # noqa: E402

_CORPUS = [Budget.model_validate(b) for b in json.loads((_ROOT / "data" / "budgets_sample.json").read_text(encoding="utf-8"))]
_BY_ID = {budget.budget_id: budget for budget in _CORPUS}


def real(budget_id: str, component_id: str, chunk_id: int = 1):
    """`(componente, chunk)` con el texto exacto que ingiere y recupera el sistema."""
    budget = _BY_ID[budget_id]
    component = next(c for c in budget.components if c.component_id == component_id)
    return component, make_chunk(chunk_id, content=render_component_text(budget, component))


def lines_of(budget_id: str, component_id: str) -> list[str]:
    return compress_chunk(real(budget_id, component_id)[1]).content.splitlines()


def test_a_component_name_without_figures_is_kept():
    assert "Component: Transaction ledger service" in lines_of("BUD-2024-001", "TXN-003")


def test_a_functional_description_without_figures_is_kept():
    lines = lines_of("BUD-2024-001", "TXN-003")

    assert any(line.startswith("Description: Double-entry transaction ledger") for line in lines)


def test_the_figure_keeps_its_component_and_unit_together():
    lines = lines_of("BUD-2024-001", "TXN-003")
    start = lines.index("Component: Transaction ledger service")

    assert lines[start + 1].startswith("Description: ") and lines[start + 2] == "Estimated hours: 140"
    assert any(line.startswith("[Project: Mobile banking API") for line in lines)  # el proyecto al que pertenece


def test_identifiers_and_units_stay_intact():
    chunk = make_chunk(1, content="Component: Gateway\nDescription: see BUD-2024-003 and KYC_V2 for the precedent.\nEstimated hours: 40")

    assert compress_chunk(chunk).content == chunk.content


def test_the_g1_ledger_and_notification_chunks_keep_their_meaning():
    ledger = lines_of("BUD-2024-001", "TXN-003")
    notifications = lines_of("BUD-2024-001", "NOTIF-004")

    assert "Component: Push and email notifications" in notifications and "Estimated hours: 60" in notifications
    assert "Component: Transaction ledger service" in ledger and "Estimated hours: 140" in ledger


def test_every_g3_component_keeps_its_name_and_description():
    for component in _BY_ID["BUD-2024-009"].components:
        lines = lines_of("BUD-2024-009", component.component_id)

        assert f"Component: {component.name}" in lines
        assert f"Description: {component.description}" in lines
        assert f"Estimated hours: {int(component.estimated_hours)}" in lines


def test_no_component_of_the_corpus_loses_its_name_or_description():
    for budget in _CORPUS:
        for component in budget.components:
            lines = compress_chunk(make_chunk(1, content=render_component_text(budget, component))).content.splitlines()

            assert f"Component: {component.name}" in lines and f"Description: {component.description}" in lines


def test_redundant_attributes_are_still_removed_and_the_chunk_still_shrinks():
    for budget in _CORPUS:
        for component in budget.components:
            raw = render_component_text(budget, component)
            compressed = compress_chunk(make_chunk(1, content=raw)).content

            assert "Tech stack:" not in compressed and "Complexity:" not in compressed
            assert count_tokens(compressed) < count_tokens(raw)


def test_the_other_corpora_keep_their_components_too():
    projects = build_task_corpus.generate_corpus(count=5) + build_contradictions_s11.generate_corpus()

    for project in projects:
        budget = Budget.model_validate(project)
        for component in budget.components:
            lines = compress_chunk(make_chunk(1, content=render_component_text(budget, component))).content.splitlines()

            assert f"Component: {component.name}" in lines and f"Estimated hours: {int(component.estimated_hours)}" in lines


def test_reordering_still_works_with_the_corrected_compression():
    chunks = [real("BUD-2024-001", cid, chunk_id)[1] for chunk_id, cid in enumerate(("AUTH-001", "PSD2-002", "TXN-003", "NOTIF-004"), 1)]

    result = augment_chunks(chunks, compress=True, reorder=True)

    assert ids(result) == [1, 3, 4, 2]
    assert all(chunk.content.count("Component: ") == 1 for chunk in result)


def test_the_context_limit_still_applies_before_compression_and_never_grows():
    estimator = build_estimator()
    chunks = [real("BUD-2024-001", cid, chunk_id)[1] for chunk_id, cid in enumerate(("AUTH-001", "PSD2-002", "TXN-003", "NOTIF-004"), 1)]
    limit = 240

    compressed = estimator.assemble(chunks, max_context_tokens=limit, toggles=toggles())
    plain = estimator.assemble(chunks, max_context_tokens=limit, toggles=toggles(augmentation_compress=False))

    assert compressed.dropped_count == plain.dropped_count > 0  # el truncado decide qué chunks entran, antes de comprimir
    assert compressed.token_count <= plain.token_count
    assert sorted(ids(compressed.kept_chunks)) == sorted(ids(plain.kept_chunks))


def test_with_the_augmentation_disabled_the_context_is_exactly_as_before():
    estimator = build_estimator()
    chunks = [real("BUD-2024-001", cid, chunk_id)[1] for chunk_id, cid in enumerate(("TXN-003", "NOTIF-004"), 1)]

    result = estimator.assemble(chunks, toggles=toggles(augmentation_enabled=False))

    assert [c.content for c in result.kept_chunks] == [c.content for c in chunks]
    assert "Tech stack:" in result.context_block and "Complexity:" in result.context_block
