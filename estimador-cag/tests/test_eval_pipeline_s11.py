"""Evaluación RAGAS sobre el pipeline CANÓNICO (Sesión 11): `estimate_with_evidence` y `eval_ragas_s11.collect_*`.

Todo con el orquestador real sobre dobles guionizados (generador, recuperador): ninguna prueba llama a un proveedor ni a
RAGAS. Son pruebas OFFLINE de cableado y de decisión; la calidad semántica solo la acredita la evaluación real.
"""

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from app.generation.rag.estimator import EstimationRun, GroundedEstimator
from app.generation.rag.schemas import Estimate, RetrievalResult
from app.main import app
from tests._grounded import (
    BRIEF,
    FakeRetriever,
    ScriptedGenerator,
    build_estimator,
    estimate_payload,
    incoherent_insufficient,
    line_task,
    make_chunk,
)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import eval_generation_s11 as gate  # noqa: E402
import eval_ragas_s11 as collect  # noqa: E402

ENTRY = {"id": "G1", "transcript": "Cliente: " + "plataforma de pagos B2B con KYC. " * 6, "ground_truth": "480 horas"}
FULL = {m: 0.9 for m in collect.METRICS}
JUDGE_OK = {"lines": [{"index": 0, "supported": True, "reason": ""}]}


def dangling_payload(name: str = "Tarea fantasma", **overrides) -> dict:
    module = {"name": "Pagos", "description": None, "tasks": [line_task(name, chunk_ids=(999,))]}
    return estimate_payload(source_ids=(1,), modules=[module], **overrides)


def overestimate_payload() -> dict:
    """12 jornadas citando un chunk de 40 h (5 jornadas): supera el ancla más allá de la tolerancia de 0,5."""
    return estimate_payload(source_ids=(1,), confidence="high")


async def collect_one(estimator, *, use_judge=False, entry=ENTRY):
    return await collect.collect_one(estimator, entry, use_judge=use_judge, with_reference=True)


class CountingEstimator(GroundedEstimator):
    """Cuenta las entradas al pipeline canónico (subclase explícita, sin parchear nada)."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.evidence_calls = 0

    async def estimate_with_evidence(self, transcript, *, use_judge=True):
        self.evidence_calls += 1
        return await super().estimate_with_evidence(transcript, use_judge=use_judge)


# --- 1-2: pipeline canónico y contextos realmente usados -------------------------------------------------------


async def test_the_evaluator_runs_the_canonical_pipeline():
    from app.config import get_settings  # noqa: F401  (solo para dejar claro que no se parchea la configuración)
    from tests._fakes import openai_settings

    generator = ScriptedGenerator(BRIEF, estimate_payload())
    estimator = CountingEstimator(openai_settings(), FakeRetriever(), _store(), generate=generator)

    sample, checks = await collect_one(estimator)

    assert estimator.evidence_calls == 1
    assert len(generator.calls) == 2  # una reformulación y una generación: el recorrido real, sin etapas duplicadas
    assert sample["response"].startswith("Confianza: high") and checks["confidence"] == "high"


def _store():
    from app.generation.rag.idempotency import IdempotencyStore

    return IdempotencyStore(ttl=60)


async def test_the_sample_contexts_are_exactly_what_the_model_saw():
    chunks = [make_chunk(1, content="alfa unico uno. Estimated hours: 40"), make_chunk(2, 0.3, content="beta unico dos 8 h")]
    generator = ScriptedGenerator(BRIEF, estimate_payload())
    estimator = build_estimator(generator, FakeRetriever(chunks))

    sample, checks = await collect_one(estimator)

    prompt = generator.user_messages()[1]  # la generación
    assert sample["retrieved_contexts"] == [chunk.content for chunk in chunks]
    assert all(context in prompt for context in sample["retrieved_contexts"])
    assert checks["context_chunk_ids"] == checks["retrieved_chunk_ids"] == [1, 2]


# --- 3: compresión y reordenación ------------------------------------------------------------------------------


async def test_compression_and_reordering_are_reflected_in_the_contexts():
    chunks = [
        make_chunk(1, content="relleno sin cifras\nKYC onboarding. Estimated hours: 40\notro relleno"),
        make_chunk(2, 0.3, content="texto vacio\nCIFRA 22 horas"),
        make_chunk(3, 0.4, content="solo relleno sin numeros ni ids"),
    ]
    generator = ScriptedGenerator(BRIEF, estimate_payload())
    estimator = build_estimator(generator, FakeRetriever(chunks), augmentation_enabled=True)

    sample, checks = await collect_one(estimator)

    assert checks["retrieved_chunk_ids"] == [1, 2, 3]  # lo recuperado, en orden de relevancia
    assert checks["context_chunk_ids"] == [1, 3, 2]  # lo usado: bordes fuertes, el más débil de los pares al medio
    assert sample["retrieved_contexts"] == [
        "KYC onboarding. Estimated hours: 40",  # comprimido: solo la línea con cifras
        "solo relleno sin numeros ni ids",  # sin líneas informativas: intacto
        "CIFRA 22 horas",
    ]
    assert "relleno sin cifras" not in generator.user_messages()[1]  # el modelo tampoco lo vio


# --- 4-6: reintentos y resultado final -------------------------------------------------------------------------


async def test_the_sample_holds_the_final_estimate_after_the_citation_retry():
    generator = ScriptedGenerator(BRIEF, dangling_payload(), estimate_payload())
    estimator = build_estimator(generator, FakeRetriever())

    sample, checks = await collect_one(estimator)

    assert checks["citation_retried"] is True and checks["dangling_citations"] == []
    assert "Onboarding KYC" in sample["response"] and "Tarea fantasma" not in sample["response"]
    assert checks["confidence"] == "high"  # la reparación evita la rebaja


async def test_persistent_dangling_citations_are_counted_and_downgrade_the_confidence():
    generator = ScriptedGenerator(BRIEF, dangling_payload(), dangling_payload())
    estimator = build_estimator(generator, FakeRetriever())

    sample, checks = await collect_one(estimator)

    assert checks["citation_retried"] is True and checks["dangling_citations"] == [999]
    assert checks["citation_totals"]["dangling"] == 1 and checks["confidence"] == "low"
    assert "Confianza: low" in sample["response"]


async def test_the_coherence_repair_is_reflected_in_the_final_result():
    generator = ScriptedGenerator(BRIEF, incoherent_insufficient(), estimate_payload())
    estimator = build_estimator(generator, FakeRetriever())

    sample, checks = await collect_one(estimator)

    assert checks["coherence_repaired"] is True and checks["citation_retried"] is False
    assert checks["confidence"] == "high" and "Onboarding KYC" in sample["response"]


# --- 7-8: gate y juez ------------------------------------------------------------------------------------------


async def test_the_hallucination_gate_lowers_the_confidence_and_its_report_is_reused():
    generator = ScriptedGenerator(BRIEF, overestimate_payload())
    estimator = build_estimator(generator, FakeRetriever(), hallucination_gate_enabled=True)

    _, checks = await collect_one(estimator, use_judge=False)

    assert checks["confidence"] == "low"  # el gate rebajó `high`
    assert checks["gate_applied"] is True and checks["degraded_lines"] == 1 and checks["judge_used"] is False
    assert checks["gate_totals"] == {"grounded": 0, "degraded": 1, "insufficient": 0}


async def test_the_judge_is_called_exactly_once_per_estimate():
    # 5 jornadas citando un chunk de 40 h (= 5 jornadas): el ancla lo respalda. Una llamada de más al LLM = AssertionError.
    supported = estimate_payload(
        source_ids=(1,),
        total_engineer_days=5,
        modules=[{"name": "P", "description": None, "tasks": [line_task(days=5)]}],
    )
    generator = ScriptedGenerator(BRIEF, supported, JUDGE_OK)
    estimator = build_estimator(generator, FakeRetriever(), hallucination_gate_enabled=True)

    _, checks = await collect_one(estimator, use_judge=True)

    assert len(generator.calls) == 3  # reformulación, generación y UN juez
    assert checks["judge_used"] is True and checks["degraded_lines"] == 0 and checks["gate_applied"] is True


async def test_without_the_gate_there_is_no_judge_and_no_report():
    generator = ScriptedGenerator(BRIEF, estimate_payload())
    estimator = build_estimator(generator, FakeRetriever())  # gate apagado (valor por defecto de producción)

    _, checks = await collect_one(estimator, use_judge=True)

    assert len(generator.calls) == 2
    assert checks["gate_applied"] is False and checks["degraded_lines"] is None and checks["gate_totals"] is None


# --- 9: insufficient -------------------------------------------------------------------------------------------


async def test_the_insufficient_flow_has_no_contexts_and_no_gate():
    generator = ScriptedGenerator(BRIEF)
    estimator = build_estimator(generator, FakeRetriever(chunks=[]), hallucination_gate_enabled=True)

    sample, checks = await collect_one(estimator, use_judge=True)

    assert sample["retrieved_contexts"] == [] and sample["response"].startswith("Contexto insuficiente")
    assert checks["confidence"] == "insufficient" and checks["gate_applied"] is False
    assert checks["dangling_citations"] == [] and len(generator.calls) == 1


# --- 10: fallos del pipeline -----------------------------------------------------------------------------------


async def test_a_pipeline_failure_produces_no_sample_and_is_reported():
    entries = [{**ENTRY, "id": "G1"}, {**ENTRY, "id": "G2"}]
    # G1: la generación falla; G2: éxito (reformulación y generación).
    generator = ScriptedGenerator(BRIEF, RuntimeError("proveedor caído sk-secreto"), BRIEF, estimate_payload())
    estimator = build_estimator(generator, FakeRetriever())

    collected = await collect.collect_samples(estimator, entries, use_judge=False)

    assert [s["id"] for s in collected.samples] == ["G2"]  # G1 no produce una muestra «válida»
    assert collected.failures == [{"id": "G1", "error_type": "GenerationError"}]
    assert collected.complete is False
    assert "sk-secreto" not in json.dumps(collected.failures)  # saneado: solo el tipo del error


def test_an_incomplete_collection_exits_non_zero_without_scoring(tmp_path, capsys, monkeypatch):
    # La línea base real (`evals/`) puede existir: la prueba no debe depender del estado del repositorio.
    monkeypatch.setattr(collect, "BASELINE_PATH", tmp_path / "base.json")
    monkeypatch.setattr(collect, "REPORT_PATH", tmp_path / "base.md")

    def forbidden(samples, metrics):
        raise AssertionError("no se puntúa una recolección incompleta")

    generator = ScriptedGenerator(BRIEF, RuntimeError("caído"))
    out = tmp_path / "samples.json"

    code = collect.main(
        ["--write-baseline", "--no-judge", "--limit", "1", "--samples-out", str(out)],
        estimator=build_estimator(generator, FakeRetriever()),
        scorer=forbidden,
    )

    saved = json.loads(out.read_text(encoding="utf-8"))
    assert code == 1 and saved["samples"] == [] and saved["failures"][0]["error_type"] == "GenerationError"
    assert "incompleta" in capsys.readouterr().err


def test_the_gate_fails_on_an_incomplete_collection_before_spending_on_the_judge(tmp_path, capsys):
    baseline = tmp_path / "b.json"
    baseline.write_text(json.dumps({"metrics": FULL}), encoding="utf-8")

    def forbidden(samples, metrics):
        raise AssertionError("no se puntúa")

    code = gate.main(
        ["--gate", "--no-judge", "--baseline", str(baseline)],
        estimator=build_estimator(ScriptedGenerator(*([BRIEF, RuntimeError("x")] * 6)), FakeRetriever()),
        scorer=forbidden,
    )

    assert code == 1 and "recolección incompleta" in capsys.readouterr().out


# --- 11: sin contaminación de estado ---------------------------------------------------------------------------


class KeyedRetriever(FakeRetriever):
    """Devuelve un chunk propio de cada proyecto según el texto de búsqueda (tras un retardo inverso al orden)."""

    async def search(self, query_text, **kwargs):
        marker = "ALFA" if "ALFA" in query_text else "BETA"
        await asyncio.sleep(0.05 if marker == "ALFA" else 0.0)
        chunk = make_chunk(1 if marker == "ALFA" else 2, content=f"[{marker}] KYC {marker}. Estimated hours: 40")
        return RetrievalResult(chunks=[chunk], low_confidence=False, candidates_evaluated=1)


class KeyedGenerator:
    """Responde según el contenido del prompt, no según el orden de llegada: seguro frente a la concurrencia."""

    def __init__(self) -> None:
        self.calls = 0

    async def __call__(self, messages, accept=None, **options):
        from app.foundation.llm.wrapper import Completion

        self.calls += 1
        user = messages[-1]["content"]
        marker = "ALFA" if "ALFA" in user else "BETA"
        await asyncio.sleep(0.02 if marker == "BETA" else 0.0)
        if "<sources" in user or "<source " in user:
            cid = 1 if marker == "ALFA" else 2
            payload = estimate_payload(
                source_ids=(cid,),
                modules=[{"name": marker, "description": None, "tasks": [line_task(f"Tarea {marker}", chunk_ids=(cid,))]}],
            )
        else:
            payload = {**BRIEF, "function": f"proyecto {marker}"}
        return Completion(text=json.dumps(payload), model="gpt-4o-mini", provider="openai")


async def test_concurrent_collections_never_mix_contexts_estimates_or_reports():
    estimator = build_estimator(KeyedGenerator(), KeyedRetriever(), hallucination_gate_enabled=True)
    alfa = {**ENTRY, "id": "ALFA", "transcript": "Cliente ALFA " + "x " * 60}
    beta = {**ENTRY, "id": "BETA", "transcript": "Cliente BETA " + "x " * 60}

    (sample_a, checks_a), (sample_b, checks_b) = await asyncio.gather(
        collect.collect_one(estimator, alfa, use_judge=False, with_reference=True),
        collect.collect_one(estimator, beta, use_judge=False, with_reference=True),
    )

    assert "ALFA" in sample_a["response"] and "BETA" not in sample_a["response"]
    assert "BETA" in sample_b["response"] and "ALFA" not in sample_b["response"]
    assert sample_a["retrieved_contexts"] == ["[ALFA] KYC ALFA. Estimated hours: 40"]
    assert sample_b["retrieved_contexts"] == ["[BETA] KYC BETA. Estimated hours: 40"]
    assert checks_a["context_chunk_ids"] == [1] and checks_b["context_chunk_ids"] == [2]
    assert checks_a["gate_totals"] == checks_b["gate_totals"] and checks_a["id"] == "ALFA" and checks_b["id"] == "BETA"


async def test_repeated_runs_on_the_same_estimator_do_not_accumulate_state():
    chunks = [make_chunk(1), make_chunk(2, 0.3)]
    generator = ScriptedGenerator(BRIEF, estimate_payload(), BRIEF, estimate_payload())
    estimator = build_estimator(generator, FakeRetriever(chunks))

    first = await estimator.estimate_with_evidence(ENTRY["transcript"])
    second = await estimator.estimate_with_evidence(ENTRY["transcript"])

    assert first == second and len(second.kept_chunks) == 2 and isinstance(second, EstimationRun)


# --- 12: contratos públicos ------------------------------------------------------------------------------------


async def test_the_public_pipeline_keeps_returning_only_the_estimate():
    generator = ScriptedGenerator(BRIEF, estimate_payload())
    estimator = build_estimator(generator, FakeRetriever())

    estimate = await estimator.estimate_from_transcript(ENTRY["transcript"], idempotency_key="k-1")

    assert type(estimate) is Estimate
    cached = await estimator.estimate_from_transcript(ENTRY["transcript"], idempotency_key="k-1")
    assert cached == estimate and len(generator.calls) == 2  # la idempotencia sigue funcionando


def test_the_openapi_contract_does_not_expose_the_internal_run():
    schemas = app.openapi()["components"]["schemas"]

    assert "EstimationRun" not in schemas and "Estimate" in schemas and "VerifyReport" in schemas
    ok = app.openapi()["paths"]["/v1/estimate/from-transcript"]["post"]["responses"]["200"]
    assert ok["content"]["application/json"]["schema"]["$ref"].endswith("/Estimate")


# --- 13-15: métricas, independencia y resultados incompletos --------------------------------------------------


def test_the_four_original_metrics_are_kept():
    assert collect.METRICS == gate.METRICS == (
        "faithfulness", "answer_relevancy", "context_precision", "context_recall",
    )


class CountingScorer:
    def __init__(self, row=None) -> None:
        self.row, self.calls = row or FULL, []

    def __call__(self, samples, metrics):
        self.calls.append([s["id"] for s in samples])
        return [{m: self.row.get(m) for m in metrics} for _ in samples]


def test_baseline_and_gate_run_the_pipeline_independently(tmp_path, monkeypatch):
    monkeypatch.setattr(collect, "BASELINE_PATH", tmp_path / "base.json")
    monkeypatch.setattr(collect, "REPORT_PATH", tmp_path / "base.md")
    samples = tmp_path / "samples.json"
    base_generator = ScriptedGenerator(BRIEF, estimate_payload())
    base_scorer = CountingScorer()

    assert collect.main(
        ["--write-baseline", "--no-judge", "--limit", "1", "--samples-out", str(samples)],
        estimator=build_estimator(base_generator, FakeRetriever()),
        scorer=base_scorer,
    ) == 0
    samples.unlink()  # el gate no puede apoyarse en lo recolectado por la línea base
    gate_generator = ScriptedGenerator(*([BRIEF, estimate_payload()] * 6))
    gate_scorer = CountingScorer()

    code = gate.main(
        ["--gate", "--no-judge", "--baseline", str(tmp_path / "base.json")],
        estimator=build_estimator(gate_generator, FakeRetriever()),
        scorer=gate_scorer,
    )

    assert code == 0
    assert len(base_generator.calls) == 2 and len(gate_generator.calls) == 12  # recolección propia y completa (6 consultas)
    assert gate_scorer.calls == [["G1", "G2", "G3", "G4", "G5", "G6"]] and base_scorer.calls == [["G1"]]


def test_scores_with_missing_values_are_not_accepted_silently():
    samples = [{"id": "G1", "reference": "r"}, {"id": "G2", "reference": "r"}]
    rows = [dict(FULL), {**FULL, "context_recall": None}]

    assert collect.incomplete_scores(samples, rows) == ["G2: context_recall sin valor (NaN o no calculada)"]
    assert collect.incomplete_scores(samples, rows[:1]) == ["se puntuaron 1 filas para 2 muestras"]
    # Sin referencia solo se exigen las métricas que no la necesitan.
    assert collect.incomplete_scores([{"id": "M1", "reference": None}], [{"faithfulness": 1.0, "answer_relevancy": 1.0}]) == []


def test_a_nan_metric_prevents_writing_the_baseline(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(collect, "BASELINE_PATH", tmp_path / "base.json")
    monkeypatch.setattr(collect, "REPORT_PATH", tmp_path / "base.md")

    code = collect.main(
        ["--write-baseline", "--no-judge", "--limit", "1", "--samples-out", str(tmp_path / "s.json")],
        estimator=build_estimator(ScriptedGenerator(BRIEF, estimate_payload()), FakeRetriever()),
        scorer=CountingScorer({**FULL, "faithfulness": None}),
    )

    assert code == 1 and not (tmp_path / "base.json").exists() and not (tmp_path / "base.md").exists()
    assert "faithfulness sin valor" in capsys.readouterr().err


def test_the_gate_fails_when_a_sample_has_no_score(tmp_path, capsys):
    baseline = tmp_path / "b.json"
    baseline.write_text(json.dumps({"metrics": FULL}), encoding="utf-8")

    def partial(samples, metrics):
        return [{**{m: 0.9 for m in metrics}, "context_recall": None if i == 0 else 0.9} for i, _ in enumerate(samples)]

    code = gate.main(
        ["--gate", "--no-judge", "--baseline", str(baseline)],
        estimator=build_estimator(ScriptedGenerator(*([BRIEF, estimate_payload()] * 6)), FakeRetriever()),
        scorer=partial,
    )

    out = capsys.readouterr().out
    assert code == 1 and "puntuación incompleta" in out and "G1: context_recall sin valor" in out


def test_existing_evidence_is_never_overwritten_silently(tmp_path, capsys):
    out = tmp_path / "samples.json"
    out.write_text("{}", encoding="utf-8")
    generator = ScriptedGenerator()

    code = collect.main(["--collect-only", "--samples-out", str(out)], estimator=build_estimator(generator, FakeRetriever()))

    assert code == 2 and generator.calls == [] and out.read_text(encoding="utf-8") == "{}"  # nada se gastó ni se pisó
    assert "ya existe samples.json" in capsys.readouterr().err


def test_the_protected_baseline_is_not_overwritten(tmp_path, monkeypatch):
    base = tmp_path / "base.json"
    base.write_text('{"metrics": {}}', encoding="utf-8")
    monkeypatch.setattr(collect, "BASELINE_PATH", base)
    monkeypatch.setattr(collect, "REPORT_PATH", tmp_path / "base.md")
    generator = ScriptedGenerator()

    code = collect.main(
        ["--write-baseline", "--samples-out", str(tmp_path / "s.json")],
        estimator=build_estimator(generator, FakeRetriever()),
        scorer=CountingScorer(),
    )

    assert code == 2 and generator.calls == [] and base.read_text(encoding="utf-8") == '{"metrics": {}}'


# --- Configuración reproducible --------------------------------------------------------------------------------


def test_the_manifest_records_the_reproducible_configuration_without_secrets():
    from tests._fakes import openai_settings

    settings = openai_settings(
        database_url="postgresql+asyncpg://user:contrasena-secreta@host/db",
        hallucination_gate_enabled=True,
        augmentation_enabled=True,
    )

    manifest = collect.evaluation_manifest(settings, samples=6, judge_model="juez-x", corpus={"chunks": 52})

    text = json.dumps(manifest)
    assert "contrasena-secreta" not in text and "sk-test" not in text and "postgresql" not in text
    assert manifest["models"]["ragas_judge_model"] == "juez-x" and manifest["models"]["embedding_dimensions"] == 1536
    assert manifest["session11"]["hallucination_gate_enabled"] is True and manifest["session11"]["augmentation_enabled"] is True
    assert "tasks/hours" in manifest["session11"]["synthesis"]
    assert manifest["ragas"]["run_config"] == {"max_workers": 2, "max_retries": 2, "timeout": 120}
    assert manifest["ragas"]["raise_exceptions"] is True and manifest["llm"]["temperature"] == 0.3
    assert len(manifest["golden"]["sha256"]) == 64 and len(manifest["corpus"]["source_sha256"]) == 64
    assert manifest["corpus"]["database"] == {"chunks": 52} and manifest["retrieval"]["top_k"] == 10
    assert {"ragas", "openai", "langchain-openai"} <= set(manifest["dependencies"])


def test_the_baseline_carries_the_manifest_and_stays_readable_by_the_gate(tmp_path, monkeypatch):
    monkeypatch.setattr(collect, "BASELINE_PATH", tmp_path / "base.json")
    monkeypatch.setattr(collect, "REPORT_PATH", tmp_path / "base.md")

    collect.main(
        ["--write-baseline", "--no-judge", "--limit", "1", "--samples-out", str(tmp_path / "s.json")],
        estimator=build_estimator(ScriptedGenerator(BRIEF, estimate_payload()), FakeRetriever()),
        scorer=CountingScorer(),
    )

    saved = json.loads((tmp_path / "base.json").read_text(encoding="utf-8"))
    assert saved["manifest"]["models"]["provider"] == "openai" and saved["manifest"]["golden"]["queries"] == 1
    assert gate.load_baseline(tmp_path / "base.json") == FULL  # el formato anterior sigue siendo válido


def test_the_ragas_limits_reach_evaluate_in_an_isolated_process():
    """RAGAS se importa en un subproceso: el proceso de `pytest` no debe cargarlo (ver el test del puntuador)."""
    script = """
import json, sys
sys.path.insert(0, 'scripts')
import ragas
captured = {}
class Result:
    def to_pandas(self):
        import pandas
        return pandas.DataFrame({m: [0.5] for m in ('faithfulness', 'answer_relevancy', 'context_precision', 'context_recall')})
def fake_evaluate(dataset, **kwargs):
    captured.update({k: (v.__dict__ if k == 'run_config' else v) for k, v in kwargs.items() if k in ('run_config', 'raise_exceptions')})
    return Result()
ragas.evaluate = fake_evaluate
import score_ragas_s11 as s
s.score_samples([{'id': 'G1', 'user_input': 'q', 'response': 'r', 'retrieved_contexts': ['c'], 'reference': 'x'}])
print(json.dumps({'raise': captured['raise_exceptions'], 'workers': captured['run_config']['max_workers'],
                  'retries': captured['run_config']['max_retries'], 'timeout': captured['run_config']['timeout']}))
"""
    env = {"OPENAI_API_KEY": "sk-test-dummy", "PATH": "/usr/bin:/bin", "RAGAS_DO_NOT_TRACK": "true"}
    result = subprocess.run([sys.executable, "-c", script], cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)

    assert result.returncode == 0, result.stderr[-500:]
    assert json.loads(result.stdout.splitlines()[-1]) == {"raise": True, "workers": 2, "retries": 2, "timeout": 120}


# --- Identidad del corpus indexado (integración con PostgreSQL efímero) ---------------------------------------


@pytest.mark.skipif(
    not os.getenv("TEST_DATABASE_URL") or not os.environ["TEST_DATABASE_URL"].split("?")[0].endswith("test"),
    reason="TEST_DATABASE_URL no definida (o no termina en 'test')",
)
async def test_the_corpus_fingerprint_reports_counts_dimensions_and_a_stable_content_hash(monkeypatch):
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    from app.foundation.persistence.migrate import upgrade_to_head
    from app.foundation.persistence.models import Chunk, Document
    from tests._rag_fakes import vector_for

    url = os.environ["TEST_DATABASE_URL"]
    monkeypatch.setenv("DATABASE_URL", url)
    await asyncio.to_thread(upgrade_to_head)
    engine = create_async_engine(url, poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as connection:
            await connection.execute(text("TRUNCATE documents RESTART IDENTITY CASCADE"))
        async with sessions() as session, session.begin():
            for index in (1, 2):
                document = Document(source_path=f"fp#{index}", document_type="historical_budget")
                session.add(document)
                await session.flush()
                session.add(
                    Chunk(
                        document_id=document.id,
                        chunk_type="budget_component",
                        content=f"componente {index}",
                        embedding=vector_for(f"componente {index}", 1536),
                    )
                )

        first = await collect.corpus_fingerprint(sessions)
        second = await collect.corpus_fingerprint(sessions)
    finally:
        await engine.dispose()

    assert first == second  # determinista
    assert first["chunks"] == 2 and first["documents"] == 2 and first["embedding_dims"] == [1536, 1536]
    assert len(first["content_md5"]) == 32


def test_collection_and_corpus_fingerprint_share_one_event_loop(tmp_path, monkeypatch):
    """Regresión del ensayo Docker: dos `asyncio.run` con el mismo pool async fallan («different loop»)."""
    loops: dict[str, int] = {}

    class LoopRecordingGenerator(ScriptedGenerator):
        async def __call__(self, messages, accept=None, **options):
            loops.setdefault("collection", id(asyncio.get_running_loop()))
            return await super().__call__(messages, accept, **options)

    async def fake_fingerprint(session_factory):
        loops["fingerprint"] = id(asyncio.get_running_loop())
        return {"chunks": 52}

    monkeypatch.setattr(collect, "corpus_fingerprint", fake_fingerprint)
    out = tmp_path / "samples.json"

    code = collect.main(
        ["--collect-only", "--no-judge", "--limit", "1", "--samples-out", str(out)],
        estimator=build_estimator(LoopRecordingGenerator(BRIEF, estimate_payload()), FakeRetriever()),
        session_factory=object(),
    )

    assert code == 0 and loops["collection"] == loops["fingerprint"]
    assert json.loads(out.read_text(encoding="utf-8"))["manifest"]["corpus"]["database"] == {"chunks": 52}


@pytest.mark.parametrize("key", ["sk-test-dummy", ""])
def test_real_scoring_refuses_a_dummy_key_before_spending_on_the_collection(tmp_path, monkeypatch, key, capsys):
    monkeypatch.setenv("OPENAI_API_KEY", key)
    monkeypatch.setattr(collect, "BASELINE_PATH", tmp_path / "base.json")  # independiente de la línea base real
    monkeypatch.setattr(collect, "REPORT_PATH", tmp_path / "base.md")
    generator = ScriptedGenerator()
    estimator = build_estimator(generator, FakeRetriever())
    baseline = tmp_path / "b.json"
    baseline.write_text(json.dumps({"metrics": FULL}), encoding="utf-8")

    codes = [
        collect.main(["--write-baseline", "--samples-out", str(tmp_path / "s.json")], estimator=estimator),
        gate.main(["--gate", "--baseline", str(baseline)], estimator=estimator),
        gate.main(["--monitor"], estimator=estimator),
    ]

    assert codes == [2, 2, 2] and generator.calls == []
    assert capsys.readouterr().err.count("OPENAI_API_KEY real") == 3


def test_collect_only_does_not_need_a_scoring_key(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-dummy")

    code = collect.main(
        ["--collect-only", "--no-judge", "--limit", "1", "--samples-out", str(tmp_path / "s.json")],
        estimator=build_estimator(ScriptedGenerator(BRIEF, estimate_payload()), FakeRetriever()),
    )

    assert code == 0


def test_the_manifest_records_omitted_parameters_and_the_judge_compatibility(monkeypatch):
    from tests._fakes import openai_settings

    monkeypatch.setenv("RAGAS_SEND_TEMPERATURE", "false")
    monkeypatch.setenv("RAGAS_REASONING_EFFORT", "none")
    settings = openai_settings(llm_send_temperature=False, llm_reasoning_effort="none")

    manifest = collect.evaluation_manifest(settings, samples=1, judge_model="gpt-6-luna", corpus=None)

    llm, judge = manifest["llm"], manifest["ragas"]["judge"]
    assert llm["temperature"] == "omitida" and llm["temperature_sent"] is False and llm["reasoning_effort"] == "none"
    assert judge["temperature_sent"] is False and judge["temperature"] == "omitida" and judge["reasoning_effort"] == "none"
    limits = llm["max_completion_tokens"]
    assert limits["reformulation"] == 1000 and limits["generation"] == 8000 and limits["hallucination_judge"] == 2000
    assert manifest["ragas"]["run_config"] == {"max_workers": 2, "max_retries": 2, "timeout": 120}


def test_the_manifest_defaults_declare_the_historical_temperature_and_no_reasoning_effort(monkeypatch):
    from tests._fakes import openai_settings

    monkeypatch.delenv("RAGAS_SEND_TEMPERATURE", raising=False)
    monkeypatch.delenv("RAGAS_REASONING_EFFORT", raising=False)

    manifest = collect.evaluation_manifest(openai_settings(), samples=1, judge_model="x", corpus=None)

    assert manifest["llm"]["temperature"] == 0.3 and manifest["llm"]["temperature_sent"] is True
    assert "sin definir" in manifest["llm"]["reasoning_effort"]
    assert manifest["ragas"]["judge"]["temperature_sent"] is True


def test_the_sample_contexts_hold_the_corrected_compression_of_real_chunks():
    import json as _json
    from pathlib import Path as _Path

    from app.generation.rag.chunking.structural import render_component_text
    from app.generation.rag.quality.augmentation import augment_chunks
    from app.generation.rag.schemas import Budget

    root = _Path(__file__).resolve().parent.parent
    budget = Budget.model_validate(
        next(b for b in _json.loads((root / "data" / "budgets_sample.json").read_text(encoding="utf-8")) if b["budget_id"] == "BUD-2024-001")
    )
    chunks = [make_chunk(i, content=render_component_text(budget, c)) for i, c in enumerate(budget.components, 1)]
    estimator = build_estimator(
        ScriptedGenerator(BRIEF, estimate_payload(source_ids=(3,))), FakeRetriever(chunks), augmentation_enabled=True,
        hallucination_gate_enabled=False,
    )

    sample, check = asyncio.run(collect.collect_one(estimator, collect.load_golden()[0], use_judge=False, with_reference=True))

    expected = [c.content for c in augment_chunks(chunks, compress=True, reorder=True)]
    assert sample["retrieved_contexts"] == expected and check["context_chunk_ids"] == [1, 3, 4, 2]
    joined = "\n".join(sample["retrieved_contexts"])
    assert "Component: Transaction ledger service" in joined and "Component: Push and email notifications" in joined
    assert "Tech stack:" not in joined


def test_select_entries_validates_the_ids_and_keeps_the_requested_order():
    golden = collect.load_golden()

    assert [e["id"] for e in collect.select_entries(golden, ["G3", "G1"])] == ["G3", "G1"]
    assert collect.select_entries(golden, None) == golden
    for bad, expected in ((["G1", "G1"], "duplicados: G1"), (["G1", "G99"], "inexistentes: G99"), ([], "vacía")):
        with pytest.raises(ValueError, match=expected):
            collect.select_entries(golden, bad)


def test_ids_runs_only_the_selected_queries_and_records_the_selection(tmp_path):
    estimator = build_estimator(ScriptedGenerator(BRIEF, estimate_payload(), BRIEF, estimate_payload()), FakeRetriever())
    out = tmp_path / "s.json"

    code = collect.main(
        ["--collect-only", "--no-judge", "--ids", "G1,G3", "--samples-out", str(out)], estimator=estimator, scorer=CountingScorer()
    )

    saved = json.loads(out.read_text(encoding="utf-8"))
    assert code == 0 and [s["id"] for s in saved["samples"]] == ["G1", "G3"]
    assert saved["manifest"]["golden"]["selected_ids"] == ["G1", "G3"] and saved["manifest"]["golden"]["queries"] == 2
    assert saved["manifest"]["golden"]["sha256"] == collect.sha256_file(collect.GOLDEN_PATH)  # el archivo original completo


def test_without_ids_the_whole_golden_set_runs_and_the_selection_is_none(tmp_path):
    estimator = build_estimator(ScriptedGenerator(*([BRIEF, estimate_payload()] * 6)), FakeRetriever())
    out = tmp_path / "s.json"

    collect.main(["--collect-only", "--no-judge", "--samples-out", str(out)], estimator=estimator, scorer=CountingScorer())

    saved = json.loads(out.read_text(encoding="utf-8"))
    assert saved["manifest"]["golden"]["selected_ids"] is None and len(saved["samples"]) == 6


@pytest.mark.parametrize(
    "args",
    [["--ids", "G1,G1"], ["--ids", "G99"], ["--ids", "G1", "--limit", "2"], ["--ids", "G1", "--write-baseline"]],
)
def test_an_invalid_selection_is_rejected_before_spending_anything(tmp_path, args):
    estimator = build_estimator(ScriptedGenerator(), FakeRetriever())  # cualquier llamada al LLM lanzaría AssertionError

    code = collect.main(["--collect-only", *args, "--samples-out", str(tmp_path / "s.json")], estimator=estimator, scorer=CountingScorer())

    assert code == 2 and not (tmp_path / "s.json").exists()
