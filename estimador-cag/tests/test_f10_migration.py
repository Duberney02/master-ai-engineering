"""Expediente, criterios congelados y plan de sustitución de F10 (offline, sin proveedores ni credenciales reales)."""

import asyncio
import copy
import json
import re
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import fakeredis
import pytest
from fakeredis import FakeAsyncRedis
from fastapi.testclient import TestClient
from openai import AuthenticationError, NotFoundError, RateLimitError

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import f10_migration as f10  # noqa: E402

from app.config import Settings  # noqa: E402
from app.foundation.llm import lifecycle  # noqa: E402

DOSSIER = f10.load("dossier")
PLAN = f10.load("plan")
CRITERIA = f10.load("criteria")
TODAY = date(2026, 12, 7)


def _error(cls, status):
    import httpx

    request = httpx.Request("GET", "https://api.openai.com/v1/models/x")
    return cls("provider text that must never leak", response=httpx.Response(status, request=request), body=None)


# --- 4.1 sonda de metadatos con SDK falso ---------------------------------------------------------------------


async def test_probe_records_access_only_and_never_compatibility_or_quality():
    async def retrieve(model):
        return {"id": model, "owned_by": "x"}

    record = await f10.probe_model_access(retrieve, "gpt-x", today=TODAY)
    # Un `retrieve` inyectado (aquí un fake) NUNCA produce evidencia real.
    assert record["status"] == "accessible" and record["checked_on"] == "2026-12-07" and record["origin"] == "simulated"
    assert record["compatibility"] == "pending" and record["quality"] == "pending"


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (_error(NotFoundError, 404), "inaccessible"),
        (_error(AuthenticationError, 401), "pending"),
        (_error(RateLimitError, 429), "pending"),
        (TimeoutError("x"), "pending"),
    ],
)
async def test_probe_classifies_failures_without_leaking_provider_text(exc, expected):
    async def retrieve(model):
        raise exc

    record = await f10.probe_model_access(retrieve, "gpt-x", today=TODAY)
    assert record["status"] == expected and "provider text" not in str(record)


async def test_probe_with_a_different_reported_id_stays_pending():
    async def retrieve(model):
        return {"id": "other"}

    assert (await f10.probe_model_access(retrieve, "gpt-x", today=TODAY))["status"] == "pending"


def test_real_probe_cli_refuses_without_authorization_and_with_a_dummy_key(monkeypatch, capsys):
    monkeypatch.delenv("F10_PROBE_AUTH_REFERENCE", raising=False)
    assert f10.main(["gpt-x"]) == 2
    monkeypatch.setenv("F10_PROBE_AUTH_REFERENCE", "owner-ref")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-dummy")
    assert f10.main(["gpt-x"]) == 2
    assert "Rechazado" in capsys.readouterr().err


def test_the_probe_is_not_wired_into_routes_or_startup():
    app_sources = "\n".join(p.read_text(encoding="utf-8") for p in (ROOT / "app").rglob("*.py"))
    assert "probe_model_access" not in app_sources and "f10_migration" not in app_sources


def f10_sha256(path):
    from eval_functional_s11 import sha256_file

    return sha256_file(path)


def _real_access(model: str) -> dict:
    return {
        "status": "pass", "origin": "real", "checked_on": "2026-12-07", "provider": "openai", "model": model,
        "reported_id": model, "authorization_reference": "owner-ref", "custom_base_url": False,
    }  # fmt: skip


# --- Expediente por tarea -------------------------------------------------------------------------------------


def test_dossier_has_three_independent_results_with_provenance_per_task():
    assert f10.validate_dossier_shape(DOSSIER) == []
    assert {t["id"] for t in DOSSIER["tasks"]} == {
        "primary-openai", "catalog-gpt-4o", "chunker-propositional", "chunker-contextual", "judge-ragas", "academic-gpt5",
    }  # fmt: skip


def test_dossier_retirement_dates_match_the_registry_and_cite_existing_tests():
    sources = "\n".join(p.read_text(encoding="utf-8") for p in (ROOT / "tests").glob("test_*.py"))
    for task in DOSSIER["tasks"]:
        for model in task["current_ids"]:
            entry = lifecycle.lookup("anthropic" if model.startswith("claude") else "openai", model)
            assert entry is not None and entry.retires_on.isoformat() == task["retirements"][model], (task["id"], model)
        for ref in task["results"]["compatibility"]["offline_contract"]["tests"]:
            path, name = ref.split("::")
            assert (ROOT / path).exists() and re.search(rf"def {name}\b", sources), ref


def test_f10_7_real_evidence_keeps_its_provenance_and_both_fails_and_no_task_is_activatable():
    """Tras F10.7: la evidencia real solo existe donde hubo ejecución autorizada y conserva su procedencia; los dos FAIL
    (gate de A y comparabilidad de B) siguen siendo FAIL; nada queda activable sin reversión y aprobación."""
    by_id = {t["id"]: t for t in DOSSIER["tasks"]}
    for task in DOSSIER["tasks"]:
        blockers = f10.activation_blockers(task)
        assert blockers and not task["owner_approval"], task["id"]
        assert "sin punto de reversión acreditado (modelo accesible y compatible o retirada controlada)" in blockers
    for task_id in ("primary-openai", "judge-ragas", "chunker-propositional"):
        task = by_id[task_id]
        assert task["candidate"] == "gpt-6-luna" and f10.access_is_real_evidence(
            task["results"]["access"], "gpt-6-luna"
        )
        assert task["results"]["access"]["authorization_reference"] == "F10.7-A-2026-12-07"
    primary, judge = by_id["primary-openai"]["results"], by_id["judge-ragas"]["results"]
    # A3: compatibilidad real acreditada salvo la cancelación SSE real (C5 solo acredita REST); la reversión a gpt-4o-mini
    # conserva su FAIL original (C7), C7b consta como desviación contabilizada y C8 sin ejecutar, ambos condicionados a C7.
    compat = primary["compatibility"]["real"]
    assert compat["status"] == "pending" and compat["origin"] == "real"
    assert any("SSE" in item for item in compat["pending"]) and any(
        "C5 cancelación REST" in a for a in compat["accredited"]
    )
    rollback = by_id["primary-openai"]["rollback"]
    assert rollback["accredited"] is False and rollback["rehearsal"]["status"] == "fail"
    assert rollback["rehearsal"]["origin"] == "real" and "2027-01-14" in rollback["valid_until"]
    assert "pass" in rollback["rehearsal"]["cache_separation"] and "FAIL" in rollback["rehearsal"]["functional"]
    assert any("C7b" in d for d in rollback["rehearsal"]["deviations"])
    assert any("C8" in n for n in rollback["rehearsal"]["not_executed"])
    assert any("C7 válido" in c for c in rollback["rehearsal"]["conditions"])
    spend = DOSSIER["f10_7"]["spend_usd"]["A3"]
    assert "upper_bound" not in spend and "no es una cota superior garantizada" in spend["note"]
    assert primary["quality"]["candidate"]["status"] == "fail" and primary["quality"]["candidate"]["origin"] == "real"
    assert primary["quality"]["candidate"]["verdict_sha256"].startswith("ccf9676d")
    assert primary["quality"]["candidate"]["academic_review"]["decision"] == "accepted"
    assert judge["quality"]["candidate"]["status"] == "fail" and judge["quality"]["candidate"][
        "artifact_sha256"
    ].startswith("7ac74146")
    assert by_id["chunker-propositional"]["results"]["quality"]["candidate"]["status"] == "pending"  # A4 diferido
    for task_id in ("catalog-gpt-4o", "chunker-contextual", "academic-gpt5"):  # sin ejecución real
        results = by_id[task_id]["results"]
        assert results["access"]["status"] == "pending" and results["compatibility"]["real"]["status"] == "pending"
        assert results["quality"]["candidate"]["status"] == "pending"
    assert (
        by_id["chunker-contextual"]["candidate"] == "claude-sonnet-5-5"
        and "diferido" in by_id["chunker-contextual"]["deferred"]
    )
    reviews = json.loads((ROOT / "evals/semantic_reviews_s11.json").read_text(encoding="utf-8"))["reviews"]
    assert any(r["verdict_sha256"] == primary["quality"]["candidate"]["verdict_sha256"] for r in reviews)


def test_offline_and_historical_evidence_never_unblock_a_candidate():
    task = copy.deepcopy(DOSSIER["tasks"][0])
    task["candidate"] = "gpt-fictional"
    task["results"]["access"] = _real_access("gpt-fictional")
    # Independiente del estado real del expediente: el candidato ficticio no tiene compatibilidad real propia.
    task["results"]["compatibility"]["real"] = {"status": "pending", "origin": None}
    task["results"]["compatibility"]["offline_contract"]["status"] = "pass"
    task["results"]["quality"]["historical"]["status"] = "pass"
    blockers = f10.activation_blockers(task)
    assert any("compatibilidad" in b for b in blockers) and any("calidad" in b for b in blockers)
    assert not any("acceso" in b for b in blockers)  # el acceso confirmado no acredita lo demás


def test_a_fully_accredited_candidate_has_no_blockers_only_with_real_evidence_price_rollback_and_approval():
    task = copy.deepcopy(DOSSIER["tasks"][-1])
    task.update(candidate="gpt-fictional", owner_approval=True, rollback={"accredited": True})
    task["price"]["verified"] = True
    task["results"]["access"] = _real_access("gpt-fictional")
    task["results"]["compatibility"]["real"] = {"status": "pass", "origin": "real"}
    task["results"]["quality"]["candidate"] = {"status": "pass", "origin": "real"}
    assert f10.activation_blockers(task) == []
    task["price"]["verified"] = False
    assert any("tarifa" in b for b in f10.activation_blockers(task))


# --- 4.2 criterios congelados ---------------------------------------------------------------------------------


def test_frozen_criteria_match_the_live_harness_constants():
    assert CRITERIA["frozen_before_collecting_results"] is True
    assert f10.criteria_drift(CRITERIA) == []


def test_criteria_drift_is_detected():
    changed = copy.deepcopy(CRITERIA)
    changed["rag"]["d3"]["min_recall"] = 0.9
    changed["rag"]["ragas"]["tolerance"] = 0.1
    assert len(f10.criteria_drift(changed)) == 2


def test_criteria_keep_the_four_ragas_metrics_and_the_explicit_review_of_a_fail():
    assert CRITERIA["rag"]["ragas"]["fail_requires_explicit_review"] is True
    assert len(CRITERIA["rag"]["ragas"]["metrics"]) == 4
    assert {"cag", "conversation", "chunking", "academic_paths"} <= set(CRITERIA)
    for key in ("cag", "conversation", "chunking"):
        for path in CRITERIA[key]["existing_evidence"]:
            assert (ROOT / path).exists(), path


# --- 4.3 precios -----------------------------------------------------------------------------------------------


def test_historical_prices_and_snapshots_are_preserved_and_candidates_without_price_stay_pending():
    from app.foundation.llm.pricing import AUTHORIZED_SNAPSHOTS, resolve_price

    assert AUTHORIZED_SNAPSHOTS == {"gpt-5-mini-2025-08-07": "gpt-5-mini", "gpt-5-2025-08-07": "gpt-5"}
    settings = Settings(
        llm_provider="openai", openai_api_key="k", _env_file=None,
        model_prices={"gpt-5-mini": {"input": 0.25, "cached_input": 0.025, "output": 2.0}},
    )  # fmt: skip
    assert resolve_price(settings, "gpt-5-mini-2025-08-07") == resolve_price(settings, "gpt-5-mini")
    assert resolve_price(settings, "gpt-fictional-2026-01-01") is None  # sin inferir precios por nombre de snapshot
    budgeted = [t for t in DOSSIER["tasks"] if t["budgeted_route"]]
    assert budgeted and all(not t["price"]["verified"] for t in budgeted)


# --- 4.4 plan de sustitución con configuración ficticia ---------------------------------------------------------


def test_plan_covers_every_task_and_every_task_is_pending():
    tasks = {t["id"]: t for t in DOSSIER["tasks"]}
    assert {p["task"] for p in PLAN["tasks"]} == set(tasks)
    for plan in PLAN["tasks"]:
        pending = f10.plan_blockers(plan, tasks[plan["task"]])
        assert "valores a cambiar sin candidato aprobado" in pending and plan["activation"].startswith("pendiente")
        assert plan["rollback"] and plan["post_check"] and plan["gates"]


def test_a_plan_without_rollback_or_gates_is_reported():
    plan = {
        "task": "x",
        "values_to_change": {"primary_model": "gpt-fictional"},
        "gates": [],
        "rollback": {},
        "post_check": [],
    }
    pending = f10.plan_blockers(plan, DOSSIER["tasks"][0])
    assert {"plan sin gates", "plan sin rollback", "plan sin post_check"} <= set(pending)


async def _next_request_payload_model(mocker, settings, expected: str, label: str) -> None:
    from app.foundation.llm.service import generate_estimation
    from tests._fakes import LONG_TRANSCRIPTION, openai_response, patch_openai, patch_settings

    class NoCache:
        async def get(self, key):
            return None

        async def set(self, key, value):
            return None

    patch_settings(mocker, settings)
    mocker.patch("app.foundation.llm.wrapper.EstimationCache", return_value=NoCache())
    create = patch_openai(mocker, openai_response("ok", model=expected))
    await generate_estimation(f"{LONG_TRANSCRIPTION} {label}")
    assert create.await_args.kwargs["model"] == expected


async def test_the_procedure_applies_verifies_and_reverts_with_a_fictitious_configuration(mocker, monkeypatch):
    """Aplicar por PUT atómico, verificar la siguiente solicitud y revertir; sin red ni proveedores."""
    from app.dependencies import get_runtime_config
    from app.foundation.llm.runtime_config import RuntimeModelConfig, effective_settings
    from app.main import app

    monkeypatch.setattr(lifecycle, "utc_today", lambda: date(2026, 12, 7))
    server = fakeredis.FakeServer()
    mocker.patch(
        "app.foundation.llm.runtime_config.Redis.from_url",
        side_effect=lambda url, **kw: FakeAsyncRedis(server=server, decode_responses=kw.get("decode_responses", False)),
    )
    settings = Settings(
        llm_provider="openai", openai_api_key="k", redis_url="redis://fake:6379/0", _env_file=None,
        available_models="gpt-4o-mini,gpt-fictional-new",
    )  # fmt: skip
    app.dependency_overrides[get_runtime_config] = lambda: RuntimeModelConfig(settings)
    try:
        with TestClient(app) as client:
            before = client.get("/api/v1/config/models").json()["models"]["primary_model"]["effective"]
            approved = client.put("/api/v1/config/models", json={"models": {"primary_model": "gpt-fictional-new"}})
            assert approved.status_code == 200
            assert (await effective_settings(settings)).effective_model() == "gpt-fictional-new"  # siguiente solicitud
            # Comprobación posterior: la generación REAL siguiente envía el modelo aprobado al SDK (fake) y, tras
            # revertir, el anterior.
            await _next_request_payload_model(mocker, settings, "gpt-fictional-new", "texto uno")
            reverted = client.put("/api/v1/config/models", json={"models": {"primary_model": before}})
            assert reverted.status_code == 200
            assert (await effective_settings(settings)).effective_model() == before
            await _next_request_payload_model(mocker, settings, before, "texto dos")
            client.put("/api/v1/config/models", json={"models": {"primary_model": None}})
            assert not client.get("/api/v1/config/models").json()["models"]["primary_model"]["overridden"]
    finally:
        app.dependency_overrides.clear()


def test_nothing_in_the_dossier_or_plan_contains_secrets():
    text = (ROOT / "evals/f10_migration/dossier.json").read_text() + (
        ROOT / "evals/f10_migration/plan.json"
    ).read_text()
    assert not re.search(r"sk-[A-Za-z0-9]{8,}|OPENAI_API_KEY=|ANTHROPIC_API_KEY=", text)


@pytest.mark.parametrize(
    "mutation",
    [
        {"origin": "simulated"},
        {"authorization_reference": None},
        {"custom_base_url": True},
        {"checked_on": None},
        {"reported_id": "otro"},
        {"model": "otro"},
        {"origin": "historical"},
    ],
)
def test_access_without_verifiable_provenance_never_unblocks_even_if_marked_pass(mutation):
    task = copy.deepcopy(DOSSIER["tasks"][0])
    task["candidate"] = "gpt-fictional"
    task["results"]["access"] = {**_real_access("gpt-fictional"), **mutation}
    assert any("acceso" in b for b in f10.activation_blockers(task))
    task["results"]["access"] = _real_access("gpt-fictional")
    assert not any("acceso" in b for b in f10.activation_blockers(task))


def test_simulated_evidence_marked_as_pass_is_a_shape_error_and_anthropic_probe_stays_pending():
    broken = copy.deepcopy(DOSSIER)
    broken["tasks"][0]["results"]["access"].update(status="pass", origin="simulated")
    assert any("simulada" in e for e in f10.validate_dossier_shape(broken))

    async def retrieve(model):
        return {"id": model}

    record = asyncio.run(f10.probe_model_access(retrieve, "claude-x", provider="anthropic", today=TODAY))
    assert record["status"] == "pending" and record["error_type"] == "ProviderProbeNotImplemented"


def test_the_real_probe_cli_reuses_the_existing_models_retrieve_and_refuses_a_custom_base_url(monkeypatch, capsys):
    monkeypatch.setenv("F10_PROBE_AUTH_REFERENCE", "owner-ref")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-real-looking-key")
    monkeypatch.setenv("OPENAI_BASE_URL", "http://127.0.0.1:9/v1")
    assert f10.main(["gpt-x"]) == 2 and "OPENAI_BASE_URL" in capsys.readouterr().err
    monkeypatch.delenv("OPENAI_BASE_URL")

    async def fake_retrieve(model):
        return {"id": model}

    import task_recovery_real

    monkeypatch.setattr(
        task_recovery_real.RealDeps,
        "production",
        classmethod(lambda cls, **kw: SimpleNamespace(models_retrieve=fake_retrieve)),
    )
    record = asyncio.run(f10.run_real_probe("gpt-x", "owner-ref"))
    assert (
        record["origin"] == "real"
        and record["authorization_reference"] == "owner-ref"
        and record["custom_base_url"] is False
    )


def test_the_probe_cli_resolves_the_service_package_without_pythonpath(tmp_path):
    """Regresión F10.7 A1: `python scripts/f10_migration.py` fallaba con `ModuleNotFoundError: app` antes de llamar. En un
    intérprete aislado (`-I`: sin PYTHONPATH ni el directorio actual) y fuera de la raíz, el helper importa `RealDeps`."""
    import subprocess

    code = (
        "import runpy, sys; "
        f"ns = runpy.run_path({str(ROOT / 'scripts' / 'f10_migration.py')!r}, run_name='f10'); "
        "print(ns['_real_deps_class']().__name__)"
    )
    done = subprocess.run([sys.executable, "-I", "-c", code], cwd=tmp_path, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-800:]
    assert done.stdout.strip().splitlines()[-1] == "RealDeps"


def test_dossier_does_not_attribute_the_archived_s11_baseline_to_gpt_4o_mini():
    by_id = {t["id"]: t for t in DOSSIER["tasks"]}
    for task_id in ("primary-openai", "judge-ragas"):
        historical = by_id[task_id]["results"]["quality"]["historical"]
        assert historical["status"] == "pending" and historical["reference"] is None
        assert "gpt-6-luna" in historical["note"]
    import json

    baseline = json.loads((ROOT / "evals/ragas_baseline_s11.json").read_text())
    assert baseline["judge_model"] == "gpt-6-luna" and baseline["manifest"]["models"]["llm_model"] == "gpt-6-luna"


# --- Procedencia de compatibilidad y manifiesto con fallback, caché y muestras ---------------------------------------


def test_historical_compatibility_marked_pass_never_unblocks_a_candidate():
    task = copy.deepcopy(DOSSIER["tasks"][0])
    task.update(candidate="gpt-fictional", owner_approval=True, rollback={"accredited": True})
    task["price"]["verified"] = True
    task["results"]["access"] = _real_access("gpt-fictional")
    task["results"]["quality"]["candidate"] = {"status": "pass", "origin": "real"}
    task["results"]["compatibility"]["real"] = {"status": "pass", "origin": "historical"}
    assert any("compatibilidad" in b for b in f10.activation_blockers(task))
    task["results"]["compatibility"]["real"] = {"status": "pass", "origin": "real"}
    assert f10.activation_blockers(task) == []


async def test_manifest_summary_declares_the_primary_target_and_lists_the_observed_attempts():
    import eval_ragas_s11 as collect

    from app.foundation.llm.wrapper import Completion
    from tests._fakes import anthropic_settings

    cfg = anthropic_settings(openai_api_key="sk-test", fallback_provider="openai", fallback_model="gpt-4o-mini")
    answers = iter(
        [
            Completion(
                text="a", model="gpt-4o-mini-2024-07-18", provider="openai", finish_reason="stop",
                sent_payload={"model": "gpt-4o-mini", "temperature": 0.3, "max_completion_tokens": 9},
            ),
            Completion(text="b", model="gpt-4o-mini-2024-07-18", provider="openai", finish_reason="stop", cache_hit=True),
        ]
    )  # fmt: skip

    async def generate(messages, **options):
        return next(answers)

    observed = collect.ObservedModels()
    wrapped = observed.wrap(generate)
    await wrapped([])
    await wrapped([])
    summary = {e["served_from_cache"]: e for e in observed.summary()}
    assert summary[False]["requested"] == "gpt-4o-mini" and summary[False]["options"] == {
        "temperature": 0.3, "max_completion_tokens": 9,
    }  # fmt: skip
    assert summary[True]["requested"] == "(acierto de caché)" and summary[True]["options"] == {}
    manifest = collect.evaluation_manifest(
        cfg, samples=1, judge_model="x", corpus=None, observed_models=observed.summary()
    )
    # Con intentos observados el resumen se deriva de ellos (aquí un intento OpenAI con temperatura)...
    assert manifest["llm"]["temperature_sent"] is True and manifest["llm"]["source"] == "observed"
    # ...y sin ellos es la configuración del primario (Claude): sin temperatura.
    configured = collect.evaluation_manifest(cfg, samples=1, judge_model="x", corpus=None)["llm"]
    assert configured["temperature_sent"] is False and configured["source"] == "configuration"
    assert (
        manifest["models"]["fallback"] == ["openai", "gpt-4o-mini"]
        and manifest["models"]["observed"] == observed.summary()
    )


def test_manifest_without_a_fallback_keeps_the_historical_shape_for_openai_and_claude():
    import eval_ragas_s11 as collect

    from tests._fakes import anthropic_settings, openai_settings

    openai = collect.evaluation_manifest(openai_settings(), samples=1, judge_model="x", corpus=None)
    assert openai["llm"]["temperature_sent"] is True and openai["models"]["fallback"] is None
    claude = collect.evaluation_manifest(anthropic_settings(), samples=1, judge_model="x", corpus=None)
    assert claude["llm"]["temperature_sent"] is False


# --- Cuarta ronda: destino efectivo en el manifiesto y hash del artefacto realmente puntuado ---------------------------


def test_the_score_file_route_records_the_hash_of_the_consumed_artifact_in_every_result(tmp_path, monkeypatch):
    import hashlib

    import score_ragas_s11 as scorer

    samples = tmp_path / "samples.list.json"
    samples.write_text(json.dumps([{"id": "G1", "user_input": "q", "response": "r", "retrieved_contexts": ["c"]}]))
    monkeypatch.setattr(scorer, "has_real_key", lambda: True)
    monkeypatch.setattr(scorer, "score_samples", lambda samples, metrics, usage=None: [{m: 1.0 for m in metrics}])
    out, usage = tmp_path / "scores.json", tmp_path / "usage.json"
    assert scorer.main([str(samples), "--out", str(out), "--usage-out", str(usage)]) == 0
    digest = hashlib.sha256(samples.read_bytes()).hexdigest()
    rows = json.loads(out.read_text())
    assert rows[0]["samples_artifact_sha256"] == digest and rows[0]["scores"]["faithfulness"] == 1.0
    assert json.loads(usage.read_text())["samples_artifact_sha256"] == digest


def test_the_gate_evidence_route_records_the_hash_of_the_samples_file_it_wrote(tmp_path):
    import hashlib

    import eval_generation_s11 as gate
    import eval_ragas_s11 as collect

    collected = collect.Collected(
        samples=[{"id": "G1", "user_input": "q", "response": "r", "retrieved_contexts": ["c"]}]
    )
    rows = [{"faithfulness": 1.0, "answer_relevancy": 1.0, "context_precision": 1.0, "context_recall": 1.0}]
    gate.write_gate_evidence(
        tmp_path, manifest={}, collected=collected, rows=rows, baseline=dict.fromkeys(rows[0], 1.0), tolerance=0.05,
        usage=None, verdict=gate.GateVerdict(passed=True),
    )  # fmt: skip
    scores = json.loads((tmp_path / "scores.json").read_text())
    assert scores["samples_artifact_sha256"] == hashlib.sha256((tmp_path / "samples.json").read_bytes()).hexdigest()


def test_judge_comparability_through_the_real_score_file_route(tmp_path, monkeypatch):
    """Dos jueces con la ruta real de `score_ragas_s11.py` (puntuador falso) sobre el mismo archivo, y otro distinto."""
    import score_ragas_s11 as scorer

    def make(name, response):
        path = tmp_path / name
        path.write_text(
            json.dumps(
                [
                    {"id": i, "user_input": "q", "response": response, "retrieved_contexts": ["c"], "reference": "r"}
                    for i in ("G1", "G2")
                ]
            )
        )
        return path

    monkeypatch.setattr(scorer, "has_real_key", lambda: True)

    def run(path, name, rows_fn):
        monkeypatch.setattr(scorer, "score_samples", rows_fn)
        out = tmp_path / f"scores-{name}.json"
        assert scorer.main([str(path), "--out", str(out)]) == 0
        return json.loads(out.read_text())

    complete = lambda samples, metrics, usage=None: [{m: 1.0 for m in metrics} for _ in samples]  # noqa: E731
    holes = lambda samples, metrics, usage=None: [{m: None for m in metrics} for _ in samples]  # noqa: E731
    first, second = make("a.json", "uno"), make("b.json", "dos")
    review = {"decision": "accepted", "reviewer": "p", "date": "2026-12-07", "artifact_sha256": f10_sha256(first)}
    base, cand, foreign, empty = (
        run(first, "b", complete),
        run(first, "c", complete),
        run(second, "f", complete),
        run(first, "e", holes),
    )
    assert f10.validate_judge_comparison({"review": review}, first, base, cand) == []
    assert f10.validate_judge_comparison({"review": review}, first, base, foreign)  # otro artefacto
    assert f10.validate_judge_comparison({"review": review}, first, base, empty)  # sin puntuación efectiva
    assert f10.validate_judge_comparison({"review": review}, first, base, [{"id": "G1", "scores": {}}])  # sin hash


# --- Quinta ronda: puntuaciones efectivamente producidas, completas y vinculadas al artefacto ----------------------------


def _full_artifact(tmp_path, name="s.json", ids=("G1", "G2"), response="r"):
    path = tmp_path / name
    samples = [
        {"id": i, "user_input": "q", "response": response, "retrieved_contexts": ["c"], "reference": "ref"} for i in ids
    ]
    path.write_text(json.dumps({"manifest": {}, "samples": samples, "checks": [], "failures": []}), encoding="utf-8")
    return path


_FULL = {"faithfulness": 1.0, "answer_relevancy": 1.0, "context_precision": 1.0, "context_recall": 1.0}


def _rows(path, ids=("G1", "G2"), scores=None, digest=None):
    digest = digest or f10_sha256(path)
    return [
        {"id": i, "scores": dict(_FULL if scores is None else scores), "samples_artifact_sha256": digest} for i in ids
    ]


def _gate(path, ids=("G1", "G2"), scores=None, digest=None, means=True):
    digest = digest or f10_sha256(path)
    per_query = [{"id": i, "scores": dict(_FULL if scores is None else scores)} for i in ids]
    return {"samples_artifact_sha256": digest, "per_query": per_query, "means": dict(_FULL) if means else None}


def _review_for(path):
    return {
        "decision": "accepted",
        "reviewer": "propietario",
        "date": "2026-12-07",
        "artifact_sha256": f10_sha256(path),
    }


@pytest.mark.parametrize("shape", ["file", "gate"])
def test_complete_scores_bound_to_the_artifact_are_comparable_through_both_routes(tmp_path, shape):
    art = _full_artifact(tmp_path)
    make = _rows if shape == "file" else _gate
    assert f10.validate_judge_comparison({"review": _review_for(art)}, art, make(art), make(art)) == []


@pytest.mark.parametrize("shape", ["file", "gate"])
@pytest.mark.parametrize(
    "case",
    [
        "empty",
        "no_scores",
        "missing_metric",
        "none_metric",
        "nan_metric",
        "bool_metric",
        "inf_metric",
        "missing_row",
        "extra_row",
        "other_ids",
        "other_artifact",
    ],  # fmt: skip
)
def test_empty_incomplete_or_foreign_scores_are_rejected_through_both_routes(tmp_path, shape, case):
    art, other = _full_artifact(tmp_path), _full_artifact(tmp_path, "other.json", response="otra respuesta")
    make = _rows if shape == "file" else _gate
    good = make(art)
    bad = {
        "empty": [] if shape == "file" else {**good, "per_query": [], "means": None},
        "no_scores": make(art, scores={}),
        "missing_metric": make(art, scores={k: v for k, v in _FULL.items() if k != "context_recall"}),
        "none_metric": make(art, scores={**_FULL, "faithfulness": None}),
        "nan_metric": make(art, scores={**_FULL, "answer_relevancy": float("nan")}),
        "bool_metric": make(art, scores={**_FULL, "faithfulness": True}),
        "inf_metric": make(art, scores={**_FULL, "context_precision": float("inf")}),
        "extra_row": make(art, ids=("G1", "G2", "G3")),
        "missing_row": make(art, ids=("G1",)),
        "other_ids": make(art, ids=("G1", "G9")),
        "other_artifact": make(art, digest=f10_sha256(other)),
    }[case]
    assert f10.validate_judge_comparison({"review": _review_for(art)}, art, good, bad), case
    assert f10.validate_judge_comparison({"review": _review_for(art)}, art, bad, good), case


def test_a_gate_without_scores_writes_no_artifact_hash_and_is_not_evidence(tmp_path):
    """Una recolección incompleta sale antes de puntuar: `scores.json` no puede presentarse como puntuación del artefacto."""
    import eval_generation_s11 as gate
    import eval_ragas_s11 as collect

    collected = collect.Collected(
        samples=[{"id": "G1", "user_input": "q", "response": "r", "retrieved_contexts": ["c"]}]
    )
    collected.failures.append({"id": "G2", "error_type": "GenerationError"})
    verdict, rows = gate.evaluate_gate(collected, lambda s, m: pytest.fail("no se puntúa"), {})
    assert rows is None and verdict.passed is False and verdict.integrity
    gate.write_gate_evidence(
        tmp_path, manifest={}, collected=collected, rows=rows, baseline={}, tolerance=0.05, usage=None, verdict=verdict
    )
    scores = json.loads((tmp_path / "scores.json").read_text())
    assert "samples_artifact_sha256" not in scores and scores["per_query"] == [] and scores["means"] is None
    art = tmp_path / "samples.json"
    assert f10.validate_judge_comparison({"review": _review_for(art)}, art, scores, scores)


def test_a_gate_scorer_that_returns_extra_rows_keeps_the_integrity_failure_and_is_not_comparable(tmp_path):
    """Tres filas para dos muestras: antes `zip` truncaba la tercera y el resultado parecía completo."""
    import eval_generation_s11 as gate
    import eval_ragas_s11 as collect

    samples = [
        {"id": i, "user_input": "q", "response": "r", "retrieved_contexts": ["c"], "reference": "ref"}
        for i in ("G1", "G2")
    ]
    collected = collect.Collected(samples=samples)
    rows = [dict(_FULL), dict(_FULL), dict(_FULL)]  # una fila de MÁS
    verdict, scored = gate.evaluate_gate(collected, lambda s, m: rows, dict(_FULL))
    assert verdict.exit_code == 1 and verdict.integrity == ["se puntuaron 3 filas para 2 muestras"]
    gate.write_gate_evidence(
        tmp_path,
        manifest={},
        collected=collected,
        rows=scored,
        baseline=dict(_FULL),
        tolerance=0.05,
        usage=None,
        verdict=verdict,
    )
    scores = json.loads((tmp_path / "scores.json").read_text())
    persisted = json.loads((tmp_path / "verdict.json").read_text())
    assert persisted["exit_code"] == 1 and persisted["verdict"]["passed"] is False  # ya no `passed: true` con exit 1
    assert persisted["verdict"]["integrity"] == ["se puntuaron 3 filas para 2 muestras"]
    assert len(scores["per_query"]) == 3  # no se trunca: la fila sobrante consta
    art = tmp_path / "samples.json"
    complete = _gate(art)
    assert f10.validate_judge_comparison({"review": _review_for(art)}, art, scores, complete)
    assert f10.validate_judge_comparison({"review": _review_for(art)}, art, complete, scores)


# --- Séptima ronda: una única decisión del gate, con la integridad antes que los umbrales -------------------------------

_GATE_BASELINE = {"faithfulness": 0.90, "answer_relevancy": 0.85, "context_precision": 0.80, "context_recall": 0.75}


def _with(**overrides):
    """Filas completas por muestra con la primera fila alterada (`metric=_MISSING` la elimina)."""

    def scorer(samples, metrics):
        rows = [{m: 1.0 for m in metrics} for _ in samples]
        for metric, value in overrides.items():
            if value is _MISSING:
                rows[0].pop(metric)
            else:
                rows[0][metric] = value
        return rows

    return scorer


_MISSING = object()
_GATE_CASES = {
    # caso: (puntuador, ¿PASS?, ¿fallo de integridad?)
    "E01 válido sobre los umbrales": (_with(), True, False),
    "E02 válido bajo el umbral": (_with(faithfulness=0.50), False, False),  # media 0,75: cae 0,15 > 0,05
    "E03 tres filas para dos muestras": (lambda s, m: [{k: 1.0 for k in m} for _ in range(len(s) + 1)], False, True),
    "E04 una fila para dos muestras": (lambda s, m: [{k: 1.0 for k in m} for _ in s[:-1]], False, True),
    "E05 sin puntuaciones": (lambda s, m: [], False, True),
    "E06 métrica ausente": (_with(context_recall=_MISSING), False, True),
    "E07 métrica None": (_with(faithfulness=None), False, True),
    "E08 métrica NaN": (_with(answer_relevancy=float("nan")), False, True),
    "E09 métrica +inf": (_with(faithfulness=float("inf")), False, True),
    "E10 métrica -inf": (_with(context_precision=float("-inf")), False, True),
    "E11 métrica True": (_with(faithfulness=True), False, True),
    "E12 métrica False": (_with(context_recall=False), False, True),
    "E13 métrica no numérica": (_with(answer_relevancy="alta"), False, True),
}


def _run_gate_with_evidence(tmp_path, monkeypatch, scorer, generator=None):
    """El gate real (`main --gate --evidence-dir`) sobre dos consultas del golden set, con estimador y puntuador falsos."""
    import eval_generation_s11 as gate

    from tests._grounded import BRIEF, FakeRetriever, ScriptedGenerator, build_estimator, estimate_payload

    golden = gate.load_golden()[:2]
    monkeypatch.setattr(gate, "load_golden", lambda: golden)
    baseline = tmp_path / "baseline.json"
    baseline.write_text(json.dumps({"metrics": _GATE_BASELINE}), encoding="utf-8")
    generator = generator or ScriptedGenerator(*([BRIEF, estimate_payload(source_ids=(1,))] * 2))
    evidence = tmp_path / "gate"
    code = gate.main(
        ["--gate", "--no-judge", "--baseline", str(baseline), "--evidence-dir", str(evidence)],
        estimator=build_estimator(generator, FakeRetriever()),
        scorer=scorer,
    )
    read = lambda name: json.loads((evidence / name).read_text(encoding="utf-8"))  # noqa: E731
    return code, read("scores.json"), read("verdict.json"), evidence / "samples.json"


@pytest.mark.parametrize("case", list(_GATE_CASES))
def test_the_gate_return_code_and_persisted_verdict_are_one_decision(tmp_path, monkeypatch, case):
    """`run_gate`/`main`, `scores.json`, `verdict.json` y el comparador cuentan lo mismo. Con el código previo a esta ronda
    E03 persistía `exit_code: 1` con `passed: true` y sin motivo, E09/E11 daban PASS y E13 abortaba al calcular medias."""
    scorer, passes, integrity = _GATE_CASES[case]
    code, scores, verdict, artifact = _run_gate_with_evidence(tmp_path, monkeypatch, scorer)
    decided = verdict["verdict"]
    assert code == (0 if passes else 1) and verdict["exit_code"] == code, case
    assert decided["passed"] is passes, case  # nunca un FAIL persistido como PASS
    assert verdict["tolerance"] == 0.05 and verdict["baseline"] == _GATE_BASELINE  # criterios intactos
    if integrity:
        assert decided["integrity"] and set(decided["integrity"]) <= set(decided["failures"]), case  # motivo conservado
        assert scores["means"] is None, case  # ningún agregado aparente sobre una puntuación inválida
    else:
        assert decided["integrity"] == [] and scores["means"] is not None, case
    if not passes and not integrity:
        assert any("faithfulness" in reason for reason in decided["failures"]), case  # E02: FAIL por umbral, con causa
    review = {"review": _review_for(artifact)}
    complete = _gate(artifact)
    comparison = f10.validate_judge_comparison(review, artifact, scores, complete)
    # Solo una puntuación íntegra acredita comparabilidad (también la de un FAIL por umbral: se puntuó de verdad).
    assert (comparison == []) is (not integrity), (case, comparison)
    # E15: la misma evidencia frente a un artefacto que no es el que se puntuó nunca es comparable.
    foreign = _full_artifact(tmp_path, "foreign.json", ids=("G1", "G2"), response="otra")
    assert f10.validate_judge_comparison({"review": _review_for(foreign)}, foreign, scores, _gate(foreign)), case


def test_non_finite_and_invalid_scores_stay_observable_in_the_persisted_evidence(tmp_path, monkeypatch):
    code, scores, verdict, _ = _run_gate_with_evidence(tmp_path, monkeypatch, _with(faithfulness=float("inf")))
    assert code == 1 and verdict["verdict"]["passed"] is False
    assert scores["per_query"][0]["scores"]["faithfulness"] == float("inf")  # no se sustituye por 0 ni se descarta
    assert any("faithfulness" in reason for reason in verdict["verdict"]["integrity"])
    (tmp_path / "extra").mkdir()
    code, scores, verdict, _ = _run_gate_with_evidence(
        tmp_path / "extra", monkeypatch, _GATE_CASES["E03 tres filas para dos muestras"][0]
    )
    assert code == 1 and verdict["exit_code"] == 1 and verdict["verdict"]["passed"] is False
    # La fila sobrante consta, sin truncar.
    assert len(scores["per_query"]) == 3 and scores["per_query"][2]["id"] is None
    assert any("3 filas para 2 muestras" in reason for reason in verdict["verdict"]["integrity"])
    import eval_generation_s11 as gate

    with pytest.raises(ValueError):  # ni siquiera un llamador directo puede construir un PASS con fallos de integridad
        gate.GateVerdict(passed=True, integrity=["se puntuaron 3 filas para 2 muestras"])


def test_an_incomplete_collection_is_a_persisted_fail_without_scoring(tmp_path, monkeypatch):
    """E14: la recolección incompleta no llega al puntuador, persiste `passed=false` con su motivo y no acredita nada."""
    from tests._grounded import BRIEF, ScriptedGenerator

    calls = []

    def scorer(samples, metrics):
        calls.append(samples)
        return [{m: 1.0 for m in metrics} for _ in samples]

    broken = ScriptedGenerator(BRIEF, RuntimeError("caído"), BRIEF, RuntimeError("caído"))
    code, scores, verdict, artifact = _run_gate_with_evidence(tmp_path, monkeypatch, scorer, broken)
    assert code == 1 and calls == [] and verdict["exit_code"] == 1
    assert verdict["verdict"]["passed"] is False
    assert any("recolección incompleta" in reason for reason in verdict["verdict"]["integrity"])
    assert "samples_artifact_sha256" not in scores and scores["per_query"] == [] and scores["means"] is None
    assert f10.validate_judge_comparison({"review": _review_for(artifact)}, artifact, scores, _gate(artifact))
