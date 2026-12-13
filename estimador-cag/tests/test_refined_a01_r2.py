"""A01-R2 · Remediación de H03–H05 de la auditoría A01 de Session 13 – Refined. Offline.

* H03: un `reasoning_effort` explícito por llamada que algún destino de la cadena (primario o fallback) no recibiría o
  rechazaría falla cerrado ANTES de leer la caché y de llamar al SDK.
* H04: la continuación local de la recuperación exige soporte POSITIVO del destino exacto (`lifecycle.supports`). Ningún
  modelo real está acreditado; las pruebas solo registran IDs ficticios (ver también `test_refined_b03.py`).
* H05: Refined congela el destino efectivo de la síntesis y sus opciones, también con `synthesis_model=None`. Los
  consumidores históricos (`estimate_all`) no cambian.

H06 (semántica del reducer, R05 enmendado) se acredita con `tests/test_refined_state_b01.py`, sin cambios.

Los SDK se sustituyen por dobles (`AsyncMock`) y la caché por un `get` vigilado: no hay red ni claves reales. Las
pruebas acreditan contratos de ingeniería, no la compatibilidad real de ningún modelo con ningún modo.
"""

from __future__ import annotations

import json
from datetime import date
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from openai import APIConnectionError

from app.config import Settings
from app.domain.refined.classification import make_structure_step
from app.domain.refined.steps import make_resolve_options_step
from app.foundation.llm import lifecycle, runtime_config
from app.foundation.llm.cache import EstimationCache
from app.foundation.llm.lifecycle import ModelUnavailable
from app.foundation.llm.runtime_config import GenerationTarget
from app.foundation.llm.service import generate_from_messages, without_provider_storage
from app.generation.rag.schemas import EstimationQuery
from app.generation.rag.task_hours import TaskHoursEstimator, TaskHoursOptions
from tests._fakes import anthropic_response, openai_response, patch_settings
from tests._task_recovery import LOCAL_MODEL, ScriptedRetriever, local_continuation_entry, task_chunk

MSGS = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
BRIEF = EstimationQuery(function="Gestión de reservas")
CONNECTION_ERROR = APIConnectionError(request=httpx.Request("POST", "https://provider.invalid"))


class Wire:
    """Dobles de los dos SDK y de la caché: registran despachos y lecturas."""

    def __init__(self, mocker, *, openai=(), anthropic=()):
        self.openai = AsyncMock(side_effect=list(openai))
        self.anthropic = AsyncMock(side_effect=list(anthropic))
        oclient, aclient = MagicMock(), MagicMock()
        oclient.chat.completions.create = self.openai
        aclient.messages.create = self.anthropic
        mocker.patch("app.foundation.llm.service.AsyncOpenAI", return_value=oclient)
        mocker.patch("app.foundation.llm.service.AsyncAnthropic", return_value=aclient)
        self.cache_get = mocker.patch.object(EstimationCache, "get", new=AsyncMock(return_value=None))
        mocker.patch.object(EstimationCache, "set", new=AsyncMock())

    @property
    def dispatches(self) -> int:
        return self.openai.await_count + self.anthropic.await_count


def cfg(**kw) -> Settings:
    base = {"llm_provider": "openai", "openai_api_key": "sk-test", "anthropic_api_key": "sk-ant-test"}
    return Settings(_env_file=None, **{**base, **kw})


# ---------------------------------------------------------------------------------------------------------------
# H03 · Esfuerzo explícito incompatible: bloqueo antes de la caché y del SDK
# ---------------------------------------------------------------------------------------------------------------


class TestExplicitEffort:
    @pytest.mark.parametrize(
        ("settings", "model"),
        [
            # Primario Anthropic: el adaptador descartaría el esfuerzo en silencio.
            (cfg(llm_provider="anthropic", openai_api_key=None), None),
            # Modelo de tarea de Anthropic bajo un proveedor OpenAI.
            (cfg(llm_send_temperature=False), "claude-haiku-4-5"),
            # Fallback Anthropic tras un primario OpenAI compatible.
            (
                cfg(
                    llm_model="gpt-5-mini",
                    llm_send_temperature=False,
                    fallback_provider="anthropic",
                    fallback_model="claude-haiku-4-5",
                ),
                None,
            ),
        ],
        ids=["anthropic-primary", "anthropic-task-model", "anthropic-fallback"],
    )
    async def test_destination_that_would_drop_the_effort_is_blocked(self, mocker, settings, model):
        patch_settings(mocker, settings)
        wire = Wire(mocker, openai=[openai_response("ok")], anthropic=[anthropic_response("ok")])
        with pytest.raises(ModelUnavailable) as exc:
            await generate_from_messages(MSGS, model=model, reasoning_effort="high")
        assert "reasoning_effort" in exc.value.detail and "sk-" not in exc.value.detail
        assert wire.cache_get.await_count == 0 and wire.dispatches == 0

    async def test_incompatible_fallback_is_blocked_before_the_primary_is_dispatched(self, mocker):
        # Antes de A01-R2: lectura de caché y despacho del primario, y solo después el rechazo del fallback.
        settings = cfg(
            llm_model="gpt-4.1", llm_send_temperature=False, fallback_provider="openai", fallback_model="gpt-5-mini"
        )
        patch_settings(mocker, settings)
        wire = Wire(mocker, openai=[CONNECTION_ERROR, openai_response("ok")])
        with pytest.raises(ModelUnavailable) as exc:
            await generate_from_messages(MSGS, reasoning_effort="xhigh")
        assert "gpt-5-mini" in exc.value.detail and "xhigh" in exc.value.detail
        assert wire.cache_get.await_count == 0 and wire.dispatches == 0

    async def test_structure_step_propagates_the_block_without_substituting_the_model(self, mocker):
        patch_settings(mocker, cfg(llm_provider="anthropic", openai_api_key=None))
        wire = Wire(mocker, anthropic=[anthropic_response("{}")])
        step = make_structure_step(without_provider_storage(generate_from_messages))
        with pytest.raises(ModelUnavailable):
            await step(BRIEF, "medium")
        assert wire.cache_get.await_count == 0 and wire.dispatches == 0

    async def test_compatible_chain_receives_the_effort_on_every_openai_destination(self, mocker):
        settings = cfg(
            llm_model="gpt-5-mini", llm_send_temperature=False, fallback_provider="openai", fallback_model="gpt-5"
        )
        patch_settings(mocker, settings)
        wire = Wire(mocker, openai=[CONNECTION_ERROR, openai_response("ok", model="gpt-5")])
        result = await generate_from_messages(MSGS, reasoning_effort="high")
        assert result.text == "ok" and wire.cache_get.await_count == 1
        assert [call.kwargs["reasoning_effort"] for call in wire.openai.await_args_list] == ["high", "high"]
        assert [call.kwargs["model"] for call in wire.openai.await_args_list] == ["gpt-5-mini", "gpt-5"]

    async def test_without_fallback_only_the_primary_counts(self, mocker):
        settings = cfg(
            llm_model="gpt-5-mini",
            llm_send_temperature=False,
            fallback_provider="anthropic",
            fallback_model="claude-haiku-4-5",
        )
        patch_settings(mocker, settings)
        wire = Wire(mocker, openai=[openai_response("ok")])
        await generate_from_messages(MSGS, reasoning_effort="low", allow_fallback=False)
        assert wire.openai.await_args.kwargs["reasoning_effort"] == "low" and wire.anthropic.await_count == 0

    async def test_global_effort_without_explicit_override_keeps_its_contract(self, mocker):
        # Histórico: `LLM_REASONING_EFFORT` global con primario Anthropic no pasa por el bloqueo explícito.
        patch_settings(mocker, cfg(llm_provider="anthropic", openai_api_key=None, llm_reasoning_effort="high"))
        wire = Wire(mocker, anthropic=[anthropic_response("ok")])
        result = await generate_from_messages(MSGS)
        assert result.text == "ok" and wire.anthropic.await_count == 1


# ---------------------------------------------------------------------------------------------------------------
# H04 · Soporte positivo para la continuación local
# ---------------------------------------------------------------------------------------------------------------


class TestPositiveSupport:
    def test_no_real_model_is_accredited_for_local_continuation(self):
        assert [
            key for key, entry in lifecycle.REGISTRY.items() if lifecycle.LOCAL_CONTINUATION in entry.verified_uses
        ] == []

    @pytest.mark.parametrize(
        ("model", "registry", "expected"),
        [
            ("gpt-4.1", {}, False),  # sin entrada: no es evidencia de soporte
            (LOCAL_MODEL, {("openai", LOCAL_MODEL): local_continuation_entry(verified_uses=frozenset())}, False),
            (LOCAL_MODEL, {("openai", LOCAL_MODEL): local_continuation_entry()}, True),
            (
                LOCAL_MODEL,
                {("openai", LOCAL_MODEL): local_continuation_entry(retires_on=date(2026, 1, 1))},
                False,
            ),
            (
                LOCAL_MODEL,
                {("openai", LOCAL_MODEL): local_continuation_entry(rejected_params=frozenset({"include"}))},
                False,
            ),
        ],
        ids=["unknown", "unverified", "verified", "retired", "rejected-param"],
    )
    def test_supports_requires_an_accredited_entry_without_objections(self, model, registry, expected):
        params = {"include": ["reasoning.encrypted_content"], "store": False}
        assert (
            lifecycle.supports(
                "openai", model, lifecycle.LOCAL_CONTINUATION, params, registry=registry, today=date(2026, 12, 9)
            )
            is expected
        )

    def test_real_gpt5_entry_has_no_objection_but_no_positive_support(self):
        params = {"store": False, "include": ["reasoning.encrypted_content"], "reasoning_effort": "medium"}
        today = date(2026, 12, 9)
        assert lifecycle.problem("openai", "gpt-5", "responses", params, today=today) is None  # antes: suficiente
        assert not lifecycle.supports("openai", "gpt-5", lifecycle.LOCAL_CONTINUATION, params, today=today)


# ---------------------------------------------------------------------------------------------------------------
# H05 · Destino de la síntesis congelado en el snapshot de Refined
# ---------------------------------------------------------------------------------------------------------------


def contradictory_retriever() -> ScriptedRetriever:
    return ScriptedRetriever({"Task: Alpha": [task_chunk(1, 10, 0.10), task_chunk(2, 90, 0.12)]})


class Overrides:
    """Overrides de modelos en runtime que cambian durante la pausa."""

    def __init__(self, mocker) -> None:
        self.value: dict[str, str] = {}

        async def overrides(_self):
            return dict(self.value)

        mocker.patch.object(runtime_config.RuntimeModelConfig, "overrides", new=overrides)


def synthesis_settings(**kw) -> Settings:
    return cfg(synthesis_enabled=True, synthesis_contradiction_threshold=0.0, **kw)


def reason_response(**kw):
    return openai_response(json.dumps({"reason": "Los precedentes discrepan."}), **kw)


class TestFrozenSynthesisTarget:
    async def test_snapshot_freezes_the_inherited_primary_even_without_synthesis_model(self, mocker):
        settings = synthesis_settings(llm_model="gpt-4o", fallback_provider="openai", fallback_model="gpt-4o-mini")
        Overrides(mocker)
        estimator = TaskHoursEstimator(settings, contradictory_retriever(), generate=generate_from_messages)
        options = await make_resolve_options_step(estimator)()
        assert options.synthesis_model is None
        assert options.synthesis_target == GenerationTarget(
            provider="openai",
            model="gpt-4o",
            send_temperature=True,
            reasoning_effort=None,
            fallback_provider="openai",
            fallback_model="gpt-4o-mini",
        )
        assert TaskHoursOptions.model_validate(json.loads(options.model_dump_json())) == options  # checkpoint

    async def test_override_during_the_pause_does_not_change_the_destination(self, mocker):
        settings = synthesis_settings()
        patch_settings(mocker, settings)
        overrides = Overrides(mocker)
        wire = Wire(mocker, openai=[reason_response(), reason_response()])
        estimator = TaskHoursEstimator(settings, contradictory_retriever(), generate=generate_from_messages)
        options = await make_resolve_options_step(estimator)()

        first = await estimator.estimate_task("Ops", "Alpha", None, options)
        overrides.value = {"primary_model": "gpt-4.1"}  # cambio durante la pausa
        second = await estimator.estimate_task("Ops", "Alpha", None, options)

        assert [call.kwargs["model"] for call in wire.openai.await_args_list] == ["gpt-4o-mini", "gpt-4o-mini"]
        assert [call.kwargs.get("temperature") for call in wire.openai.await_args_list] == [0.3, 0.3]
        assert first.hours_range == second.hours_range

    async def test_resume_in_another_process_keeps_the_frozen_options(self, mocker):
        Overrides(mocker)
        before = synthesis_settings(llm_model="gpt-4o", llm_send_temperature=True)
        estimator = TaskHoursEstimator(before, contradictory_retriever(), generate=generate_from_messages)
        stored = (await make_resolve_options_step(estimator)()).model_dump(mode="json")

        after = synthesis_settings(llm_model="gpt-4.1", llm_send_temperature=False, llm_reasoning_effort="low")
        patch_settings(mocker, after)
        wire = Wire(mocker, openai=[reason_response(model="gpt-4o")])
        resumed = TaskHoursEstimator(after, contradictory_retriever(), generate=generate_from_messages)
        await resumed.estimate_task("Ops", "Alpha", None, TaskHoursOptions.model_validate(stored))

        sent = wire.openai.await_args.kwargs
        assert sent["model"] == "gpt-4o" and sent["temperature"] == 0.3 and "reasoning_effort" not in sent

    async def test_frozen_destination_still_passes_f10_before_cache_and_sdk(self, mocker):
        # gpt-5-mini rechaza `temperature` y el destino congelado la envía (F10 lo objeta sin depender de la fecha).
        settings = synthesis_settings(synthesis_model="gpt-5-mini")
        patch_settings(mocker, settings)
        Overrides(mocker)
        wire = Wire(mocker, openai=[reason_response()])
        estimator = TaskHoursEstimator(settings, contradictory_retriever(), generate=generate_from_messages)
        options = await make_resolve_options_step(estimator)()
        estimate = await estimator.estimate_task("Ops", "Alpha", None, options)
        # La síntesis nunca rompe la estimación: motivo de plantilla, sin lectura de caché ni despacho.
        assert estimate.hours_range is not None and wire.cache_get.await_count == 0 and wire.dispatches == 0

    async def test_disabled_synthesis_freezes_no_target(self):
        estimator = TaskHoursEstimator(cfg(synthesis_enabled=False), contradictory_retriever())
        assert (await make_resolve_options_step(estimator)()).synthesis_target is None

    async def test_historical_consumers_keep_resolving_per_call(self, mocker):
        Overrides(mocker)
        seen: list[dict] = []

        async def generate(messages, accept=None, **options):
            seen.append(options)
            return _completion()

        settings = synthesis_settings(synthesis_model="gpt-4o")
        estimator = TaskHoursEstimator(settings, contradictory_retriever(), generate=generate)
        assert (await estimator.resolve_options()).synthesis_target is None
        from app.generation.rag.schemas import TaskHoursModuleInput, TaskHoursTaskInput

        await estimator.estimate_all([TaskHoursModuleInput(name="Ops", tasks=[TaskHoursTaskInput(name="Alpha")])])
        assert seen == [{"max_tokens": 300, "model": "gpt-4o"}]  # opciones históricas, sin `target`

    async def test_model_and_target_must_agree(self):
        target = GenerationTarget(provider="openai", model="gpt-4o", send_temperature=True)
        with pytest.raises(ValueError):
            await generate_from_messages(MSGS, model="gpt-4.1", target=target)


def _completion():
    from app.foundation.llm.wrapper import Completion

    return Completion(text=json.dumps({"reason": "Los precedentes discrepan."}), model="gpt-4o", provider="openai")
