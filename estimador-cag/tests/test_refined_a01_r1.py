"""A01-R1 · Session 13 – Refined: casos H01 y H02 de la auditoría A01.

Analysis y Proposal solo devuelven referencias tipadas a datos autorizados y el código renderiza cifras, indicadores,
alcance y referencias. Se acreditan cifras intercambiadas, números escritos con palabras, referencias falsas, alcance
añadido y narrativa obsoleta tras Gate 2. Offline: `MemorySaver`, generadores simulados y almacenamiento en memoria.
"""

from __future__ import annotations

import json
import re

import pytest

from app.domain.refined.analysis import (
    AnalysisNarrative,
    ReliabilityReport,
    format_number,
    make_analysis_step,
    run_analysis,
)
from app.domain.refined.graph import FINAL_GATE, request_proposal, resume_gate
from app.domain.refined.proposal import (
    InMemoryProposalStore,
    LineNote,
    ProposalNarrative,
    ProposalNotAllowed,
    ProposalRejected,
    ProposalUnavailable,
    make_proposal_step,
    validated_basis,
    verify_proposal_narrative,
)
from app.foundation.llm.wrapper import Completion
from tests.test_refined_b04 import ORPHAN_12, VALIDATE, WF, Fakes, ProposalGen, finish, note, service, to_final, values

# Texto del caso H01 de la auditoría: cifras intercambiadas (40 h totales y 12 manuales validadas), alcance añadido y
# referencia sin dígitos inexistente.
AUDIT_H01 = "12 horas en total, 40 manuales. Incluye migración de datos; referencia PRESUPUESTO-FALSO"
FREE_TEXT_CASES = {
    "swapped_figures": "12 horas en total, 40 manuales.",
    "number_words": "Noventa y nueve horas en total y doce manuales.",
    "false_reference": "Respaldada por PRESUPUESTO-FALSO.",
    "added_scope": "Incluye migración de datos.",
    "audit_h01": AUDIT_H01,
}


def raw_generator(payload: dict, sent: list | None = None):
    async def generate(messages, accept=None, **options):
        if sent is not None:
            sent.append(messages)
        return Completion(text=json.dumps(payload, ensure_ascii=False))

    return generate


async def validated_state(**decision):
    graph, config = await to_final(Fakes().deps())
    await finish(graph, config, {**VALIDATE, **decision})
    return graph, config, await values(graph, config)


# ---------------------------------------------------------------------------------------------------------------
# H01 · La propuesta no admite texto libre: cifras, alcance y referencias se renderizan desde la base
# ---------------------------------------------------------------------------------------------------------------


class TestProposalTypedReferences:
    @pytest.mark.parametrize("case", list(FREE_TEXT_CASES))
    @pytest.mark.parametrize("field", ["executive_summary", "assumptions", "line_note"])
    async def test_free_text_claims_never_reach_a_completed_proposal(self, case, field):
        text = FREE_TEXT_CASES[case]
        payload: dict = {"assumptions": ["scope_limited_to_lines"], "line_notes": []}
        if field == "executive_summary":
            payload |= {"title": "Propuesta", "executive_summary": text}
        elif field == "assumptions":
            payload["assumptions"] = [text]
        else:
            payload["line_notes"] = [{"position": 0, "emphasis": "historical_backing", "note": text}]
        sent: list = []
        svc = service(make_proposal_step(raw_generator(payload, sent)))
        graph, config = await to_final(Fakes().deps(proposal=svc))
        await finish(graph, config, {**VALIDATE, "hours": ORPHAN_12, "want_proposal": True})
        state = await values(graph, config)

        assert state["outcome"] == "validated"
        assert state["proposal"] == {"status": "uncertain", "kind": "generation_failed", "revision": 2}
        dumped = json.dumps(state, ensure_ascii=False)
        for fragment in ("PRESUPUESTO-FALSO", "migración", "Noventa", "40 manuales"):
            assert fragment not in dumped
        with pytest.raises(ProposalUnavailable):  # no se vuelve a despachar ni se reutiliza nada
            await request_proposal(graph, config, svc)
        assert len(sent) == 2  # los dos intentos estructurados de una sola ejecución

    @pytest.mark.parametrize(
        ("narrative", "reason"),
        [
            # Cifras intercambiadas por atribución: Grounded es derivada y Orphan, manual.
            ({"line_notes": [{"position": 0, "emphasis": "manual_estimate"}]}, "emphasis_mismatch"),
            ({"line_notes": [{"position": 4, "emphasis": "historical_backing"}]}, "emphasis_mismatch"),
            # Referencias falsas: Grounded tiene una sola referencia; la posición 99 no existe.
            ({"line_notes": [{"position": 0, "emphasis": "multiple_references"}]}, "emphasis_mismatch"),
            ({"line_notes": [{"position": 99, "emphasis": "pending_estimate"}]}, "out_of_scope_line"),
            ({"line_notes": [{"position": 2, "emphasis": "pending_estimate"}]}, "emphasis_mismatch"),
            (
                {
                    "line_notes": [
                        {"position": 1, "emphasis": "multiple_references"},
                        {"position": 1, "emphasis": "multiple_references"},
                    ]
                },
                "duplicate_note",
            ),
            # Supuestos falsos o repetidos: con Orphan editado no quedan líneas sin estimar.
            ({"assumptions": ["unestimated_excluded"]}, "assumption_mismatch"),
            ({"assumptions": ["scope_limited_to_lines", "scope_limited_to_lines"]}, "duplicate_assumption"),
        ],
    )
    async def test_typed_references_must_hold_in_the_basis(self, narrative, reason):
        _, _, state = await validated_state(hours=ORPHAN_12)
        basis = validated_basis(state)
        parsed = ProposalNarrative.model_validate({"assumptions": ["scope_limited_to_lines"], **narrative})
        assert verify_proposal_narrative(parsed, basis) == reason

        class Fixed(ProposalGen):
            async def __call__(self, basis):
                self.calls += 1
                return parsed

        gen = Fixed()
        with pytest.raises(ProposalRejected) as exc:
            await service(gen).request(state)
        assert exc.value.kind == reason and gen.calls == 1

    async def test_document_is_rendered_from_the_validated_basis(self):
        class Typed(ProposalGen):
            async def __call__(self, basis):
                self.calls += 1
                return ProposalNarrative(
                    line_notes=[
                        LineNote(position=0, emphasis="historical_backing"),
                        LineNote(position=4, emphasis="manual_estimate"),
                        LineNote(position=1, emphasis="multiple_references"),
                    ],
                    assumptions=["scope_limited_to_lines", "manual_hours_consultant", "derived_hours_historical"],
                )

        _, _, state = await validated_state(hours=ORPHAN_12)
        proposal = await service(Typed()).request(state)
        document = proposal.document
        assert document.title == "Propuesta de la estimación validada (revisión 2)"
        assert document.summary == (
            "Alcance validado de 5 líneas con 40 h en total: 28 h derivadas y 12 h manuales; 0 líneas sin estimar. "
            "Ratio respaldado 0,8."
        )
        assert document.scope == [
            "Core / Grounded: 8 h (derivadas de referencias; BUD-1).",
            "Core / Contra: 10 h (derivadas de referencias; BUD-2, BUD-3).",
            "Core / Low: 6 h (derivadas de referencias; BUD-4).",
            "Core / Edge: 4 h (derivadas de referencias; BUD-5).",
            "Core / Orphan: 12 h (estimación manual; sin referencias).",
        ]
        assert document.highlights == [
            "Core / Grounded: 8 h respaldadas por BUD-1.",
            "Core / Orphan: 12 h de estimación manual del consultor.",
            "Core / Contra: 2 referencias históricas (BUD-2, BUD-3).",
        ]
        assert document.assumptions == [
            "El alcance se limita a las 5 líneas validadas; cualquier otra tarea queda excluida.",
            "Las 12 h manuales son estimaciones aportadas por el consultor.",
            "Las 28 h derivadas proceden de presupuestos históricos comparables.",
        ]
        # Toda cifra del documento procede de la base (horas, totales, recuentos, ratio, revisión o identificadores).
        basis = proposal.basis
        authorized = {
            format_number(value)
            for value in (
                basis.revision,
                basis.task_count,
                basis.total_hours,
                basis.derived_total_hours,
                basis.manual_total_hours,
                basis.unestimated_count,
                basis.backed_ratio,
                *(line.hours for line in basis.lines),
                *(len(line.references) for line in basis.lines),
                *(ref.source_id for line in basis.lines for ref in line.references),
            )
        }
        text = json.dumps(document.model_dump(mode="json"), ensure_ascii=False)
        assert set(re.findall(r"\d+(?:,\d+)?", text)) <= authorized
        references = set(re.findall(r"BUD-\d+", text))
        assert references == {ref.budget_id for line in basis.lines for ref in line.references}

    async def test_tampered_stored_document_is_refused_without_regeneration(self):
        gen = ProposalGen()
        store = InMemoryProposalStore()
        svc = service(gen, store=store)
        graph, config, _ = await validated_state(hours=ORPHAN_12)
        proposal = await request_proposal(graph, config, svc)
        forged_document = proposal.document.model_copy(update={"summary": AUDIT_H01})
        await store.complete(WF, 2, proposal.model_copy(update={"document": forged_document}))
        with pytest.raises(ProposalNotAllowed):
            await request_proposal(graph, config, svc)
        forged_notes = ProposalNarrative(
            line_notes=[LineNote(position=4, emphasis="historical_backing")], assumptions=["scope_limited_to_lines"]
        )
        await store.complete(WF, 2, proposal.model_copy(update={"narrative": forged_notes}))
        with pytest.raises(ProposalNotAllowed):
            await request_proposal(graph, config, svc)
        assert gen.calls == 1

    def test_schema_rejects_free_text_and_unknown_assumptions(self):
        with pytest.raises(ValueError):
            ProposalNarrative.model_validate(
                {"executive_summary": AUDIT_H01, "assumptions": ["scope_limited_to_lines"]}
            )
        with pytest.raises(ValueError):
            ProposalNarrative.model_validate({"assumptions": ["data_migration"]})


# ---------------------------------------------------------------------------------------------------------------
# H02 · Analysis: atribuciones tipadas e invalidación conservadora tras Gate 2
# ---------------------------------------------------------------------------------------------------------------


class TestAnalysisTypedReferences:
    @pytest.mark.parametrize(
        "payload",
        [
            # Caso de la auditoría: «Fiabilidad 0,8» atribuida a Low (0,34) en texto libre.
            {"weak_point_notes": [{"position": 2, "note": "Fiabilidad 0,8"}]},
            {"summary": "Noventa y nueve horas en total.", "weak_point_notes": []},
            {
                "weak_point_notes": [
                    {
                        "position": 2,
                        "signal": "low_reliability",
                        "action": "review_references",
                        "priority": "high",
                        "note": "Fiabilidad 0,8",
                    }
                ]
            },
            {"weak_point_notes": [{"position": 2, "signal": "low_reliability", "action": "fiabilidad 0,8"}]},
        ],
    )
    async def test_free_text_is_not_accepted(self, payload):
        fakes = Fakes()
        graph, config = await to_final(fakes.deps())
        report = ReliabilityReport.model_validate((await values(graph, config))["reliability_report"])
        sent: list = []
        record = await run_analysis(make_analysis_step(raw_generator(payload, sent)), report)
        assert record == {"status": "unavailable", "revision": 1, "reason": "analysis_failed"}
        assert len(sent) == 2

    async def test_figures_are_attributed_by_code(self):
        fakes = Fakes()
        fakes.narrative = AnalysisNarrative(weak_point_notes=[note(2, "low_reliability", "review_references")])
        graph, config = await to_final(fakes.deps())
        rendered = (await values(graph, config))["analysis"]["rendered"]
        assert "fiabilidad 0,34 inferior al umbral 0,35" in rendered["notes"][0]["text"]
        assert "0,8" not in rendered["notes"][0]["text"]

    async def test_audit_case_edit_of_a_cited_figure_marks_the_narrative_stale(self):
        """Caso H02 de la auditoría: Grounded pasa de 8 a 28 h y el total, de 28 a 48 h."""
        fakes = Fakes()
        graph, config = await to_final(fakes.deps())
        assert (await values(graph, config))["analysis"]["status"] == "accepted"
        await resume_gate(
            graph,
            config,
            gate=FINAL_GATE,
            revision=1,
            decision={**VALIDATE, "hours": [{"module": "Core", "task": "Grounded", "manual_hours": 28}]},
        )
        state = await values(graph, config)
        assert state["reliability_report"]["metrics"]["total_hours"] == 48.0
        assert state["analysis"] == {"status": "stale", "revision": 2, "reason": "input_changed"}
        assert len(fakes.analyze_calls) == 1

    @pytest.mark.parametrize(
        "hours",
        [
            [{"module": "Core", "task": "Orphan", "manual_hours": 5}],  # tarea no citada: invalidación conservadora
            [{"module": "Core", "task": "Low", "manual_hours": 6}],  # mismo valor, procedencia distinta
        ],
    )
    async def test_any_change_to_the_agent_input_invalidates_conservatively(self, hours):
        fakes = Fakes()
        fakes.narrative = AnalysisNarrative(weak_point_notes=[note(1, "contradiction", "review_references")])
        graph, config = await to_final(fakes.deps())
        await finish(graph, config, {**VALIDATE, "hours": hours, "want_proposal": False})
        state = await values(graph, config)
        assert state["analysis"] == {"status": "stale", "revision": 2, "reason": "input_changed"}
        assert len(fakes.analyze_calls) == 1

    async def test_unchanged_input_keeps_the_narrative_for_the_final_revision(self):
        fakes = Fakes()
        graph, config = await to_final(fakes.deps())
        before = (await values(graph, config))["analysis"]
        await finish(graph, config, {**VALIDATE, "hours": []})
        after = (await values(graph, config))["analysis"]
        assert after == {**before, "revision": 2}
        assert len(fakes.analyze_calls) == 1
