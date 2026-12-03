"""Controls of the REAL evaluation campaign (Session 12, phase 10A), tested with fakes only. The real mode is never run here:
no provider client is built, no credential is real and nothing is billable."""

import asyncio
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.config import Settings
from app.foundation.llm.campaign import (
    REAL_SWITCH_ENV,
    REAL_SWITCH_VALUE,
    STAGE_CAPS,
    STAGE_PLAN,
    BudgetExceeded,
    CampaignAuthorization,
    CampaignLedger,
    CampaignRefused,
    EmbeddingMeter,
    LedgerEntry,
    MeteredResponsesClient,
    authorize_real_run,
    embedding_cost_usd,
    embedding_token_upper_bound,
    metered_generate,
    redact,
)
from app.foundation.llm.wrapper import Completion
from app.generation.rag.embedding.embedder import OpenAIEmbedder
from tests._agent_fakes import FakeResponsesClient, make_response, message_item

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
REAL_KEY = "sk-proj-RealLookingKey1234567890abcdef"
PRICES = {"gpt-5": {"input": 1.25, "cached_input": 0.125, "output": 10.0}, "gpt-5-mini": {"input": 0.25, "output": 2.0}}


def load_script():
    spec = importlib.util.spec_from_file_location("run_s12_campaign", SCRIPTS / "run_s12_campaign.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["run_s12_campaign"] = module  # dataclasses with postponed annotations look the module up
    spec.loader.exec_module(module)
    return module


@pytest.fixture(autouse=True)
def _restore_provider_clients():
    import app.foundation.llm.responses as responses
    import app.foundation.llm.service as service

    saved = (responses.AsyncOpenAI, service.AsyncOpenAI)
    yield
    responses.AsyncOpenAI, service.AsyncOpenAI = saved


def settings(**kw) -> Settings:
    return Settings(llm_provider="openai", openai_api_key=REAL_KEY, _env_file=None, model_prices=PRICES, **kw)


def authorization_file(tmp_path, **overrides) -> Path:
    body = {
        "authorization_reference": "owner-auth-2026-12-02",
        "data_context": "academic",
        "stage": "10A",
        "activity_budgets_usd": {"10.1": 0.10, "1.4": 0.05, "10.2": 0.50},
        "total_cap_usd": 0.65,
        "approved_models": ["gpt-5", "gpt-5-mini", "text-embedding-3-small"],
        "acknowledges_billing": True,
        "issued_on": "2026-12-02",
    }
    body.update(overrides)
    path = tmp_path / "authorization.json"
    path.write_text(json.dumps({k: v for k, v in body.items() if v is not None}), encoding="utf-8")
    return path


def good_env(**overrides):
    env = {
        REAL_SWITCH_ENV: REAL_SWITCH_VALUE,
        "OPENAI_API_KEY": REAL_KEY,
        "ADAPTIVE_STATEFUL_DATA_CONTEXT": "academic",
        "ADAPTIVE_STATEFUL_AUTHORIZATION_REFERENCE": "owner-auth-2026-12-02",
    }
    env.update(overrides)
    return {k: v for k, v in env.items() if v is not None}


def authorize(tmp_path, env=None, path="default", activity="10.1", **kw):
    out = tmp_path / "evidence"
    return authorize_real_run(
        env if env is not None else good_env(),
        authorization_file(tmp_path) if path == "default" else path,
        stage="10A",
        activity=activity,
        configured_models=kw.get("models", {"probe": "gpt-5-mini", "agent": "gpt-5"}),
        priced_models=set(PRICES),
        evidence_dir=out,
    )


# --- the guard: closed by default, every condition separately ------------------------------------------------------------------


def test_the_plan_requests_each_billable_operation_once_and_the_10A_caps_are_the_proposed_ones():
    assert STAGE_CAPS == {"10A": 0.65, "10B": 1.5, "10C": 5.0, "10D": 4.8, "ACADEMIC": 0.5}
    assert round(sum(STAGE_CAPS.values()), 2) == 12.45  # 15.05 proposed before the reuse of shared executions
    assert STAGE_PLAN["10A"] == {"10.1": 0.10, "1.4": 0.05, "10.2": 0.50}


def test_a_complete_authorization_opens_the_guard_and_holds_no_credential(tmp_path):
    approved = authorize(tmp_path)
    assert approved.activity == "10.1" and approved.authorization.reference == "owner-auth-2026-12-02"
    assert REAL_KEY not in repr(approved) and approved.models == {"probe": "gpt-5-mini", "agent": "gpt-5"}


def test_by_default_nothing_is_authorized_and_every_missing_condition_is_listed(tmp_path):
    with pytest.raises(CampaignRefused) as info:
        authorize_real_run(
            {},
            None,
            stage="10A",
            activity="10.1",
            configured_models={"probe": "gpt-5-mini"},
            priced_models=set(PRICES),
            evidence_dir=tmp_path / "e",
        )
    text = " | ".join(info.value.reasons)
    assert REAL_SWITCH_ENV in text and "authorization file" in text and "OPENAI_API_KEY" in text


@pytest.mark.parametrize(
    ("case", "needle"),
    [
        ("no_switch", REAL_SWITCH_ENV),
        ("wrong_switch", REAL_SWITCH_ENV),
        ("no_file", "authorization file"),
        ("bad_json", "valid JSON"),
        ("no_acknowledgement", "acknowledges_billing"),
        ("bad_context", "data_context"),
        ("commercial_context", "data_context"),
        ("budget_over_plan", "proposed cap"),
        ("total_over_stage", "exceeds the proposed cap"),
        ("budgets_over_total", "more than total_cap_usd"),
        ("other_stage", "stage 10A, not 10B"),
        ("activity_not_approved", "no approved budget"),
        ("dummy_key", "dummy/test key"),
        ("no_key", "OPENAI_API_KEY"),
        ("context_env_mismatch", "ADAPTIVE_STATEFUL_DATA_CONTEXT"),
        ("reference_env_mismatch", "ADAPTIVE_STATEFUL_AUTHORIZATION_REFERENCE"),
        ("no_reference_env", "ADAPTIVE_STATEFUL_AUTHORIZATION_REFERENCE"),
        ("model_not_approved", "no silent substitution"),
        ("model_missing", "no model is chosen implicitly"),
        ("model_without_price", "no configured price"),
        ("evidence_not_empty", "never overwritten"),
        ("redis_configured", "REDIS_URL must be unset"),
        ("bad_date", "ISO date"),
    ],
)
def test_each_unmet_condition_refuses_the_real_run_before_any_client_exists(tmp_path, case, needle, monkeypatch):
    built = []
    monkeypatch.setattr("openai.AsyncOpenAI", lambda *a, **k: built.append(1))
    env, path, models, stage, activity = good_env(), "default", {"probe": "gpt-5-mini"}, "10A", "10.1"
    if case == "no_switch":
        env.pop(REAL_SWITCH_ENV)
    elif case == "wrong_switch":
        env[REAL_SWITCH_ENV] = "1"
    elif case == "no_file":
        path = None
    elif case == "bad_json":
        path = tmp_path / "bad.json"
        path.write_text("{not json", encoding="utf-8")
    elif case == "no_acknowledgement":
        path = authorization_file(tmp_path, acknowledges_billing=None)
    elif case == "bad_context":
        path = authorization_file(tmp_path, data_context="unknown")
    elif case == "commercial_context":
        path = authorization_file(tmp_path, data_context="commercial")
    elif case == "budget_over_plan":
        path = authorization_file(tmp_path, activity_budgets_usd={"10.1": 0.5})
    elif case == "total_over_stage":
        path = authorization_file(tmp_path, total_cap_usd=5.0)
    elif case == "budgets_over_total":
        path = authorization_file(tmp_path, total_cap_usd=0.2)
    elif case == "other_stage":
        stage = "10B"
        path = authorization_file(tmp_path, stage="10A")
    elif case == "activity_not_approved":
        activity = "1.4"
        path = authorization_file(tmp_path, activity_budgets_usd={"10.1": 0.10})
    elif case == "dummy_key":
        env["OPENAI_API_KEY"] = "sk-test-dummy-key-0000000000"
    elif case == "no_key":
        env.pop("OPENAI_API_KEY")
    elif case == "context_env_mismatch":
        env["ADAPTIVE_STATEFUL_DATA_CONTEXT"] = "synthetic"
    elif case == "reference_env_mismatch":
        env["ADAPTIVE_STATEFUL_AUTHORIZATION_REFERENCE"] = "someone-else"
    elif case == "no_reference_env":
        env.pop("ADAPTIVE_STATEFUL_AUTHORIZATION_REFERENCE")
    elif case == "model_not_approved":
        models = {"probe": "gpt-4o"}
    elif case == "model_missing":
        models = {"probe": None}
    elif case == "model_without_price":
        models = {"probe": "gpt-5-mini"}
    elif case == "evidence_not_empty":
        (tmp_path / "evidence").mkdir()
        (tmp_path / "evidence" / "old.json").write_text("{}", encoding="utf-8")
    elif case == "redis_configured":
        env["REDIS_URL"] = "redis://cache:6379"
    elif case == "bad_date":
        path = authorization_file(tmp_path, issued_on="yesterday")
    if path == "default":
        path = authorization_file(tmp_path)
    priced = set() if case == "model_without_price" else set(PRICES)
    with pytest.raises(CampaignRefused) as info:
        authorize_real_run(
            env,
            path,
            stage=stage,
            activity=activity,
            configured_models=models,
            priced_models=priced,
            evidence_dir=tmp_path / "evidence",
        )
    assert needle in " | ".join(info.value.reasons), info.value.reasons
    assert built == []  # nothing was constructed by the guard


def test_a_refusal_never_leaks_the_credential_even_when_the_key_is_in_a_reason(tmp_path):
    exc = CampaignRefused([f"something went wrong with {REAL_KEY}"])
    assert REAL_KEY not in str(exc) and "sk-***" in str(exc)
    assert redact(f"key={REAL_KEY}&x") == "key=sk-***&x"


def test_the_authorization_is_loaded_from_an_owner_file_and_validated_strictly(tmp_path):
    loaded = CampaignAuthorization.load(authorization_file(tmp_path))
    assert loaded.total_cap_usd == 0.65 and loaded.activity_budgets_usd["10.2"] == 0.50
    with pytest.raises(CampaignRefused, match="subset"):
        CampaignAuthorization.load(authorization_file(tmp_path, approved_models=["gpt-4o"]))


# --- the script: modes never mix and the real mode is closed by default -----------------------------------------------------------


def run_cli(argv, env, tmp_path, factories=None):
    module = load_script()
    return module, module.main(argv, env=env, factories=factories)


def test_the_real_mode_without_the_switch_is_refused_and_no_client_is_built(tmp_path, capsys, monkeypatch):
    built = []
    monkeypatch.setattr("openai.AsyncOpenAI", lambda *a, **k: built.append(1))
    argv = ["run", "--mode", "real", "--stage", "10A", "--activity", "10.1", "--out", str(tmp_path / "e")]
    _, code = run_cli(argv, {"OPENAI_API_KEY": REAL_KEY}, tmp_path)
    assert code == 2 and built == []
    err = capsys.readouterr().err
    assert "REAL MODE REFUSED (nothing was called)" in err and REAL_KEY not in err


def test_the_default_mode_is_simulated_and_has_no_fallback_to_the_real_one(tmp_path, capsys, monkeypatch):
    built = []
    monkeypatch.setattr("openai.AsyncOpenAI", lambda *a, **k: built.append(1))
    argv = ["run", "--stage", "10A", "--activity", "10.1", "--out", str(tmp_path / "e")]
    _, code = run_cli(argv, good_env(), tmp_path)  # even with a fully valid real environment
    assert code == 2 and built == [] and "scripted doubles" in capsys.readouterr().err


def test_check_evaluates_the_guard_only_and_builds_no_client(tmp_path, capsys, monkeypatch):
    built = []
    monkeypatch.setattr("openai.AsyncOpenAI", lambda *a, **k: built.append(1))
    auth = authorization_file(tmp_path)
    monkeypatch.setenv("MODEL_PRICES", json.dumps(PRICES))
    argv = ["check", "--stage", "10A", "--activity", "10.1", "--authorization", str(auth), "--out", str(tmp_path / "e")]
    _, code = run_cli(argv, good_env(), tmp_path)
    out = capsys.readouterr()
    assert code == 0 and "AUTHORIZED" in out.out and "No client was built" in out.out and built == []
    assert REAL_KEY not in out.out + out.err


def test_plan_prints_the_commands_without_any_credential(capsys):
    assert load_script().main(["plan"], env={}) == 0
    out = capsys.readouterr().out
    assert "scripts/run_s12_campaign.py check --stage 10A --activity 10.1" in out
    assert "verification/verify-ragas-s11.sh s12-probe" in out and "s12-retrieval" in out and "s12-agent-debug" in out
    assert "estimador-cag/.env" in out and "OPENAI_API_KEY=" not in out and "sk-" not in out
    assert "sk-" not in out.replace("sk-***", "") and "proposals, not authorizations" in out


def test_an_activity_outside_the_stage_is_rejected(tmp_path, capsys):
    argv = ["check", "--stage", "10A", "--activity", "10.7", "--out", str(tmp_path / "e")]
    _, code = run_cli(argv, good_env(), tmp_path)
    assert code == 2 and "not part of stage 10A" in capsys.readouterr().err


def test_the_stub_protections_of_the_existing_harness_are_untouched():
    spec = importlib.util.spec_from_file_location("run_agent_s12", SCRIPTS / "run_agent_s12.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.main([]) == 2  # still refuses without --stub


# --- ledger -----------------------------------------------------------------------------------------------------------------


def entry(activity="10.1", cost=0.01, charged=None, basis="measured", note="", status="ok"):
    return LedgerEntry(
        activity,
        "responses",
        "gpt-5-mini",
        None,
        1,
        10,
        10,
        0,
        0,
        basis,
        cost,
        cost if charged is None else charged,
        status,
        note=note,
    )


def ledger(tmp_path, **kw):
    return CampaignLedger(
        tmp_path / "ledger.jsonl",
        activity_budgets_usd=kw.get("budgets", {"10.1": 0.10, "1.4": 0.05}),
        total_cap_usd=kw.get("total", 0.12),
    )


def test_the_ledger_refuses_a_call_whose_worst_case_exceeds_the_activity_or_the_cumulative_budget(tmp_path):
    led = ledger(tmp_path)
    led.preflight("10.1", 0.10)  # exactly the budget fits
    with pytest.raises(BudgetExceeded, match="exceeds the remaining"):
        led.preflight("10.1", 0.1001)
    led.record(entry("10.1", 0.09))
    led.preflight("1.4", 0.03)  # activity has room (0.05), the cumulative cap leaves 0.03
    with pytest.raises(BudgetExceeded):
        led.preflight("1.4", 0.0301)  # cumulative cap 0.12 - 0.09
    with pytest.raises(BudgetExceeded, match="no approved budget"):
        led.preflight("10.2", 0.001)


def test_unknown_cost_is_charged_at_its_worst_case_and_never_as_zero(tmp_path):
    led = ledger(tmp_path)
    led.record(entry(cost=None, charged=0.04, basis="upper_bound"))
    assert led.spent("10.1") == 0.04 and led.summary()["unknown_cost_calls"] == 1
    assert led.summary()["calls_by_basis"] == {"upper_bound": 1}


def test_the_ledger_is_append_only_redacted_and_never_overwrites_evidence(tmp_path):
    led = ledger(tmp_path)
    led.record(entry(note=f"provider echoed {REAL_KEY}"))
    text = (tmp_path / "ledger.jsonl").read_text(encoding="utf-8")
    assert REAL_KEY not in text and "sk-***" in text and len(text.splitlines()) == 1
    with pytest.raises(CampaignRefused, match="never overwritten"):
        ledger(tmp_path)  # a second ledger over the same file


def test_the_stop_policy_ends_an_activity_at_80_percent_without_progress(tmp_path):
    led = ledger(tmp_path, budgets={"10.2": 0.50}, total=0.65)
    led.record(entry("10.2", 0.39))
    assert led.should_stop("10.2", progress=False) is False  # 78 %
    led.record(entry("10.2", 0.02))
    assert led.should_stop("10.2", progress=False) is True and led.should_stop("10.2", progress=True) is False


# --- meters wrap the existing clients ---------------------------------------------------------------------------------------


def run(coro):
    return asyncio.run(coro)


def test_the_metered_responses_client_gates_before_the_call_and_records_the_measured_usage(tmp_path):
    led = ledger(tmp_path, budgets={"10.1": 0.10}, total=0.10)
    fake = FakeResponsesClient(
        [make_response([message_item("OK")], input_tokens=100, output_tokens=50, model="gpt-5-mini")]
    )
    client = MeteredResponsesClient(settings(), led, "10.1", client=fake)
    result = run(client.create(model="gpt-5-mini", input="hi", max_output_tokens=200, store=False))
    assert result.text == "OK" and len(fake.requests) == 1
    (e,) = led.entries
    assert e.basis == "measured" and e.input_tokens == 100 and e.output_tokens == 50 and e.charged_usd == e.cost_usd > 0


def test_a_call_that_cannot_be_bounded_or_does_not_fit_is_never_sent(tmp_path):
    led = ledger(tmp_path, budgets={"10.1": 0.0005}, total=0.0005)
    fake = FakeResponsesClient([make_response([message_item("OK")])])
    client = MeteredResponsesClient(settings(), led, "10.1", client=fake)
    with pytest.raises(BudgetExceeded, match="without max_output_tokens"):
        run(client.create(model="gpt-5-mini", input="hi", store=False))
    with pytest.raises(BudgetExceeded, match="exceeds the remaining"):
        run(client.create(model="gpt-5-mini", input="hi", max_output_tokens=100_000, store=False))
    with pytest.raises(BudgetExceeded, match="no configured price"):
        run(client.create(model="unpriced-model", input="hi", max_output_tokens=10, store=False))
    assert fake.requests == [] and led.entries == []  # nothing was sent and nothing was charged


def test_a_failed_call_is_charged_at_its_worst_case(tmp_path):
    led = ledger(tmp_path, budgets={"10.1": 0.10}, total=0.10)
    client = MeteredResponsesClient(settings(), led, "10.1", client=FakeResponsesClient([RuntimeError("boom")]))
    with pytest.raises(Exception, match="boom|LLM provider"):
        run(client.create(model="gpt-5-mini", input="hi", max_output_tokens=200, store=False))
    (e,) = led.entries
    assert e.basis == "upper_bound" and e.cost_usd is None and e.charged_usd > 0 and e.status.startswith("error")


def test_a_chained_call_adds_the_context_the_provider_reported_to_its_input_bound(tmp_path):
    led = ledger(tmp_path, budgets={"10.1": 0.10}, total=0.10)
    first = make_response(
        [message_item("a")], response_id="r1", input_tokens=5000, output_tokens=1000, model="gpt-5-mini"
    )
    second = make_response(
        [message_item("b")], response_id="r2", input_tokens=7000, output_tokens=10, model="gpt-5-mini"
    )
    fake = FakeResponsesClient([first, second])
    client = MeteredResponsesClient(settings(), led, "10.1", client=fake)
    run(client.create(model="gpt-5-mini", input="hi", max_output_tokens=100, store=True))
    before = led.remaining("10.1")
    run(client.create(model="gpt-5-mini", input="more", max_output_tokens=100, previous_response_id="r1", store=True))
    assert len(fake.requests) == 2 and led.remaining("10.1") < before  # second call recorded too


def test_metered_generate_records_chat_calls_and_a_cache_hit_costs_nothing(tmp_path):
    led = ledger(tmp_path, budgets={"10.7": 1.5}, total=1.5)

    async def fake_generate(messages, *args, **options):
        return Completion(
            text="{}",
            model="gpt-5-mini",
            provider="openai",
            input_tokens=100,
            output_tokens=50,
            request_cost_usd=0.0001,
            cache_hit=options.get("hit", False),
        )

    gen = metered_generate(fake_generate, led, "10.7", settings())
    run(gen([{"role": "user", "content": "x"}], model="gpt-5-mini", max_tokens=100))
    run(gen([{"role": "user", "content": "x"}], model="gpt-5-mini", max_tokens=100, hit=True))
    assert [e.charged_usd for e in led.entries] == [0.0001, 0.0] and led.entries[1].status == "cache_hit"
    with pytest.raises(BudgetExceeded, match="without max_tokens"):
        run(gen([{"role": "user", "content": "x"}], model="gpt-5-mini"))


# --- embeddings: measured, estimated and upper bound are different things ----------------------------------------------------------


def test_embedding_upper_bound_is_the_utf8_size_capped_by_the_api_limit_and_it_covers_any_character():
    assert embedding_token_upper_bound("hello") == 5
    assert (
        embedding_token_upper_bound("\U0001f600" * 2000) == 8000
    )  # 4 bytes per character: far above 1 token per 3 chars
    assert embedding_token_upper_bound("a" * 50_000) == 8192  # the API rejects a longer input
    assert embedding_cost_usd("text-embedding-3-small", 1_000_000) == 0.02
    assert embedding_cost_usd("another-model", 10) is None  # an unpriced model is unknown, not free


def test_the_embedder_hook_receives_the_provider_reported_tokens_only_when_they_exist():
    seen = []

    class SDK:
        def __init__(self, usage):
            self.embeddings = self
            self._usage = usage

        async def create(self, **kw):
            data = [SimpleNamespace(index=i, embedding=[0.0]) for i in range(len(kw["input"]))]
            return SimpleNamespace(data=data, usage=self._usage)

    run(
        OpenAIEmbedder(
            SDK(SimpleNamespace(prompt_tokens=42)), model="m", dimensions=1, on_usage=seen.append
        ).embed_texts(["a"])
    )
    run(OpenAIEmbedder(SDK(None), model="m", dimensions=1, on_usage=seen.append).embed_texts(["a"]))
    run(OpenAIEmbedder(SDK(SimpleNamespace(prompt_tokens=7)), model="m", dimensions=1).embed_texts(["a"]))  # no hook
    assert seen == [42]  # a response without usage reports nothing: it is never invented


def test_the_embedding_meter_charges_the_measured_tokens_and_refuses_what_cannot_fit(tmp_path):
    led = ledger(tmp_path, budgets={"1.4": 0.05}, total=0.05)
    meter = EmbeddingMeter(led, "1.4", "text-embedding-3-small")
    meter.preflight(["short query"])
    meter(1000)
    (e,) = led.entries
    assert e.operation == "embeddings" and e.basis == "measured" and e.input_tokens == 1000
    assert e.charged_usd == embedding_cost_usd("text-embedding-3-small", 1000)
    tiny = EmbeddingMeter(
        ledger(tmp_path.with_name("x") / "sub", budgets={"1.4": 1e-9}, total=1e-9), "1.4", "text-embedding-3-small"
    )
    with pytest.raises(BudgetExceeded):
        tiny.preflight(["a long enough query to exceed one nano dollar"])
    with pytest.raises(BudgetExceeded, match="no price"):
        EmbeddingMeter(led, "1.4", "unpriced").preflight(["x"])


def test_the_ingestion_of_the_original_corpus_is_covered_by_the_stage_cap_even_at_the_guaranteed_bound():
    # measured offline with the repository's own chunker: 52 chunks, 4 126 tokens (local tokenizer) and 19 385 UTF-8 bytes
    estimate, bound = 4126, 19385
    assert embedding_cost_usd("text-embedding-3-small", estimate) < embedding_cost_usd("text-embedding-3-small", bound)
    assert (
        embedding_cost_usd("text-embedding-3-small", bound) < STAGE_PLAN["10A"]["1.4"] / 100
    )  # < 1 % of the 1.4 budget


# --- activities over fakes -----------------------------------------------------------------------------------------------------


class FakeSDK(FakeResponsesClient):
    """SDK-like object: `.responses.create` (scripted) and `.chat.completions.create` (with a temperature rule)."""

    def __init__(self, script, *, reject_temperature=(), missing=()):
        super().__init__(script)
        self.reject_temperature, self.missing = set(reject_temperature), set(missing)
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._chat))
        self.chat_calls = []

    async def _chat(self, **kw):
        self.chat_calls.append(kw)
        if kw["model"] in self.missing:
            raise SimpleNamespace_Error(404)
        if "temperature" in kw and kw["model"] in self.reject_temperature:
            raise SimpleNamespace_Error(400)
        return SimpleNamespace(usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5))


class SimpleNamespace_Error(Exception):
    def __init__(self, status):
        super().__init__("provider body that must never be reported")
        self.status_code = status


def probe_script(models=("gpt-5-mini", "gpt-5")):
    return [
        make_response([message_item("OK")], input_tokens=20, output_tokens=30, model=m, response_id=f"r{i}")
        for i, m in enumerate(models)
    ]


def test_the_probe_covers_both_models_records_every_call_and_reports_only_the_error_class(tmp_path):
    module = load_script()
    led = ledger(tmp_path, budgets={"10.1": 0.10}, total=0.65)
    sdk = FakeSDK(probe_script(), reject_temperature={"gpt-5-mini"})
    result = run(module.activity_probe(sdk, settings(), led))
    assert set(result["models"]) == {"gpt-5-mini", "gpt-5"} and result["verdict"]["all_models_available"] is True
    assert result["verdict"]["temperature_rejected_by"] == ["gpt-5-mini"]
    assert result["models"]["gpt-5-mini"]["chat"]["with_temperature"] == {
        "accepted": False,
        "error_type": "SimpleNamespace_Error",
        "status_code": 400,
    }
    assert "provider body" not in json.dumps(result)
    assert len(led.entries) == 6 and led.spent("10.1") < 0.10  # 2 models x (responses + two chat variants)
    assert [e.model for e in led.entries] == ["gpt-5-mini"] * 3 + ["gpt-5"] * 3


def test_a_missing_model_stops_the_campaign_without_any_substitution(tmp_path):
    module = load_script()
    led = ledger(tmp_path, budgets={"10.1": 0.10}, total=0.65)
    script = [RuntimeError("model_not_found"), *probe_script(("gpt-5",))]
    result = run(module.activity_probe(FakeSDK(script, missing={"gpt-5-mini"}), settings(), led))
    assert result["verdict"]["unavailable"] == ["gpt-5-mini"] and result["verdict"]["stop_without_substitution"] is True
    assert set(result["models"]) == {"gpt-5-mini", "gpt-5"}  # nothing was tried in its place


def test_the_probe_is_stopped_by_the_budget_before_a_call_that_does_not_fit(tmp_path):
    module = load_script()
    led = ledger(tmp_path, budgets={"10.1": 0.0001}, total=0.65)
    sdk = FakeSDK(probe_script())
    with pytest.raises(BudgetExceeded):
        run(module.activity_probe(sdk, settings(), led))
    assert sdk.requests == [] and sdk.chat_calls == []


def hit(label, content, distance=0.3):
    from app.generation.agentic.reference_ledger import ReferenceHit

    return ReferenceHit(source_id=1, hours=100.0, content=content, component_label=label, distance=distance)


class FakeSearcher:
    def __init__(self, by_keyword):
        self.by_keyword, self.queries = by_keyword, []

    async def search(self, spec):
        self.queries.append((spec.component_name, spec.query))
        hits = tuple(self.by_keyword.get(spec.component_name, ()))
        return SimpleNamespace(hits=hits)


def test_the_retrieval_activity_applies_the_criteria_fixed_in_advance_and_reports_what_comes_out():
    module = load_script()
    searcher = FakeSearcher(
        {
            "backend": [
                hit("Auth service", "Estimated hours: 120"),
                hit("Ledger service", "x"),
                hit("Unrelated", "other"),
            ],
            "analytics": [hit("KPI panel", "dashboard"), hit("Reports", "report")],
        }
    )
    result = run(module.activity_retrieval(searcher))
    assert result["components"]["backend"]["meets_criterion"] is True
    assert (
        result["components"]["sap"]["meets_criterion"] is True
        and result["components"]["mobile"]["meets_criterion"] is True
    )
    assert result["automatic_criteria_met"] is True and len(searcher.queries) == 12
    bad = run(module.activity_retrieval(FakeSearcher({"sap": [hit("SAP connector", "SAP IDoc")]})))
    assert bad["components"]["sap"]["meets_criterion"] is False  # an unexpected SAP hit is reported, not hidden
    assert bad["components"]["backend"]["meets_criterion"] is False and bad["automatic_criteria_met"] is False


def test_the_retrieval_expectations_do_not_contain_the_dataset_components():
    module = load_script()
    from app.generation.agentic.router_evaluation import load_dataset

    dataset = load_dataset()
    expected_names = {c.name.casefold() for case in dataset.cases for c in case.expected_components}
    queries = {q.casefold() for spec in module.RETRIEVAL_EXPECTATIONS.values() for q in spec["queries"]}
    assert not expected_names & queries


def test_the_agent_debug_is_bounded_to_five_runs_and_never_receives_expected_components(tmp_path):
    module = load_script()
    from app.generation.agentic.router_evaluation import load_dataset

    case = next(c for c in load_dataset().cases if c.id == module.SIMPLE_CASE)
    seen = []

    class Router:
        async def classify(self, transcript):
            seen.append(transcript)
            return SimpleNamespace(manifest="manifest")

    class Trace:
        steps = []

    class Collab:
        router = Router()
        transcript = case.transcript

        async def run_agent(self, text, routed):
            return SimpleNamespace(
                stopped_reason="completed",
                error_kind=None,
                trace=Trace,
                iterations=3,
                tool_calls=4,
                cost_usd=0.01,
                duration_ms=5,
                model="gpt-5-mini",
                input_tokens=10,
                output_tokens=5,
            )

    led = ledger(tmp_path, budgets={"10.2": 0.50}, total=0.65)
    result = run(module.activity_agent_debug(Collab(), led, runs=50))
    assert result["max_runs"] == 5 and result["executed"] == 5 and len(seen) == 5
    assert set(seen) == {case.transcript}  # only the transcript reaches the classifier
    stops = ledger(tmp_path.with_name("y") / "z", budgets={"10.2": 0.50}, total=0.65)
    stops.record(entry("10.2", 0.41))
    assert run(module.activity_agent_debug(Collab(), stops))["runs"][0]["skipped"].startswith("stop policy")


def test_the_simulated_run_goes_through_the_same_ledger_and_cannot_build_a_provider_client(tmp_path, capsys):
    module = load_script()

    async def probe_factory(led):
        return await module.activity_probe(FakeSDK(probe_script()), settings(), led)

    argv = ["run", "--mode", "simulated", "--stage", "10A", "--activity", "10.1", "--out", str(tmp_path / "sim")]
    assert module.main(argv, env={}, factories={"10.1": probe_factory}) == 0
    printed = capsys.readouterr().out
    payload = json.loads(printed[printed.index("{\n") :])  # structured log lines may precede the JSON report
    assert (
        payload["mode"] == "simulated" and payload["real_clients_constructed"] == [] and payload["ledger"]["calls"] == 6
    )
    import app.foundation.llm.service as service

    with pytest.raises(RuntimeError, match="blocked in simulated mode"):
        service.AsyncOpenAI(api_key="x")


def test_the_router_activity_runs_three_independent_repetitions_and_aggregates_without_picking_the_best(tmp_path):
    module = load_script()
    from tests.test_router_dataset import DATASET, LabelledGenerator, classify_with

    wrong = ["c03_long_homogeneous", "c04_short_heterogeneous", "c05_related_components"]
    plan = [LabelledGenerator(), LabelledGenerator(wrong_strategy=wrong), LabelledGenerator()]
    state = {"i": -1, "calls": 0}

    class Router:
        async def classify(self, text):
            state["calls"] += 1
            if (state["calls"] - 1) % 14 == 0:
                state["i"] += 1
            return await classify_with(plan[state["i"]])(text)

    led = ledger(tmp_path, budgets={"10.7": 1.5}, total=1.5)
    result = run(module.activity_router(Router(), DATASET, led))
    assert result["repetitions_complete"] == 3 and state["calls"] == 42  # 14 cases x 3, nothing selected
    assert result["complete"] is True and result["classifications_completed"] == 42 and len(result["records"]) == 42
    assert result["aggregate"]["all_repetitions_pass"] is False
    assert result["aggregate"]["worst_repetition_accuracy"] < 0.85 and result["verdict"] == "FAIL"


def test_a_repetition_served_from_the_completions_cache_is_invalid(tmp_path):
    module = load_script()
    from tests.test_router_dataset import DATASET, LabelledGenerator, classify_with

    led = ledger(tmp_path, budgets={"10.7": 1.5}, total=1.5)
    real = classify_with(LabelledGenerator())

    class Router:
        async def classify(self, text):
            led.record(entry("10.7", 0.0, status="cache_hit"))
            return await real(text)

    result = run(module.activity_router(Router(), DATASET, led))
    assert result["stop"]["reason"] == "cached_completion" and result["complete"] is False
    assert result["classifications_completed"] == 1 and result["verdict"].startswith("INCOMPLETE")


def test_the_router_activity_has_its_own_model_check_in_the_real_guard():
    module = load_script()
    assert module._configured_models(settings(complexity_classifier_model="gpt-5-mini"), "10.7") == {
        "classifier": "gpt-5-mini"
    }


def test_every_retrieval_query_keeps_what_the_owner_needs_to_read_the_hits_and_the_review_stays_pending(tmp_path):
    module = load_script()
    from app.generation.agentic.estimation_tools import SearchOutcome

    class Searcher:
        async def search(self, spec):
            hits = (
                hit("Auth service", "Estimated hours: 120", 0.31),
                hit("Auth service", "Estimated hours: 120", 0.32),
            )
            return SearchOutcome(
                hits=hits, applied={"top_k": 5, "search_mode": "vector"}, retrieved=7, excluded_without_usable_hours=1
            )

    led = ledger(tmp_path, budgets={"1.4": 0.05}, total=0.05)
    meter = EmbeddingMeter(led, "1.4", "text-embedding-3-small")

    class Metered(Searcher):
        async def search(self, spec):
            meter(12)  # what the embedder hook reports for this query
            return await super().search(spec)

    result = run(module.activity_retrieval(Metered(), led))
    row = result["components"]["backend"]["rows"][0]
    assert row["applied"] == {"top_k": 5, "search_mode": "vector"} and row["retrieved_before_exclusions"] == 7
    assert row["excluded_without_usable_hours"] == 1 and row["embedding_tokens_measured_by_provider"] == 12
    first = row["hits"][0]
    assert first["source_id"] == 1 and first["canonical_hours"] == 100.0 and first["vector_distance"] == 0.31
    assert first["excerpt"] and first["duplicate_historical_component"] is True and first["lexical_only"] is False
    assert result["semantic_review"].startswith("PENDING")


# --- phase 10A resumption: the ledger is never restarted, and the hybrid configuration is proved before any billable call ----------


def consolidated(tmp_path, **overrides):
    body = {
        "reference": "owner-auth-2026-12-02",
        "cap_usd": 0.65,
        "activities": {
            "10.1": {"conservative_charge_usd": 0.00958},
            "1.4": {"conservative_charge_usd": 0.00038906},
            "10.2": {"conservative_charge_usd": 0.0},
        },
        "sources": {},
        "reserves": {},
    }
    body.update(overrides)
    path = tmp_path / "stage-10A-ledger.json"
    path.write_text(json.dumps(body), encoding="utf-8")
    return path


def test_a_resumed_run_starts_from_what_was_already_charged_and_never_from_zero(tmp_path):
    from app.foundation.llm.campaign import load_carried

    carried = load_carried(consolidated(tmp_path), reference="owner-auth-2026-12-02", cap_usd=0.65)
    led = CampaignLedger(
        tmp_path / "l.jsonl",
        activity_budgets_usd={"10.1": 0.10, "1.4": 0.05, "10.2": 0.5},
        total_cap_usd=0.65,
        carried_usd=carried,
    )
    assert led.spent("1.4") == 0.00038906 and led.remaining("1.4") == pytest.approx(0.04961094)
    assert (
        led.spent() == pytest.approx(0.00996906) and led.summary()["carried_from_earlier_runs_usd"]["10.1"] == 0.00958
    )
    led.preflight("1.4", 0.0496)  # fits what is left
    with pytest.raises(BudgetExceeded):
        led.preflight("1.4", 0.0497)  # would fit a fresh 0.05, but not the remaining balance
    led.record(entry("1.4", 0.01))
    assert led.spent("1.4") == pytest.approx(0.01038906) and led.remaining("1.4") == pytest.approx(0.03961094)


@pytest.mark.parametrize(
    ("overrides", "needle"),
    [
        ({"reference": "someone-else"}, "another authorization"),
        ({"cap_usd": 1.0}, "authorized cap"),
        ({"activities": {"1.4": {"conservative_charge_usd": 0.7}}}, "exceeds"),
        ({"activities": {"1.4": {}}}, "malformed"),
    ],
)
def test_a_carried_ledger_of_another_authorization_or_beyond_the_cap_is_refused(tmp_path, overrides, needle):
    from app.foundation.llm.campaign import load_carried

    with pytest.raises(CampaignRefused, match=needle):
        load_carried(consolidated(tmp_path, **overrides), reference="owner-auth-2026-12-02", cap_usd=0.65)
    with pytest.raises(CampaignRefused, match="missing"):
        load_carried(tmp_path / "absent.json", reference="x", cap_usd=0.65)


class FakeReranker:
    def __init__(self, fail=False):
        self.fail, self.loaded = fail, False

    async def load(self):
        if self.fail:
            raise OSError("no weights")
        self.loaded = True

    async def score(self, query, documents):
        return [0.9, 0.1][: len(documents)]


def test_the_hybrid_configuration_is_proved_before_any_billable_call_and_every_deviation_is_listed():
    module = load_script()
    ok = run(
        module.verify_hybrid_rerank_config(
            settings(retrieval_search_mode="hybrid", reranker_enabled=True), FakeReranker()
        )
    )
    assert ok["search_mode"] == "hybrid" and ok["rerank"] is True and ok["reranker_loaded"] is True and ok["top_k"] == 5
    with pytest.raises(RuntimeError) as info:
        run(module.verify_hybrid_rerank_config(settings(), FakeReranker()))  # the operational defaults
    assert "not 'hybrid'" in str(info.value) and "reranking is disabled" in str(info.value)
    with pytest.raises(RuntimeError, match="top_k is 7"):
        run(
            module.verify_hybrid_rerank_config(
                settings(retrieval_search_mode="hybrid", reranker_enabled=True, agent_search_top_k=7), FakeReranker()
            )
        )
    with pytest.raises(RuntimeError, match="cannot be loaded"):
        run(
            module.verify_hybrid_rerank_config(
                settings(retrieval_search_mode="hybrid", reranker_enabled=True), FakeReranker(fail=True)
            )
        )


def test_the_operational_defaults_are_still_vector_without_reranking():
    s = settings()
    assert s.retrieval_search_mode == "vector" and s.reranker_enabled is False  # the evaluation sets them per run only


def _result(hits_by_query):
    comps = {}
    for component in ("backend", "sap", "mobile", "analytics"):
        rows = []
        for n in range(1, 4):
            ids = hits_by_query.get(f"{component}-{n}", [])
            hits = [
                {
                    "source_id": i,
                    "budget_id": f"B{i}",
                    "document_id": i,
                    "historical_component": f"C{i}",
                    "canonical_hours": 100.0,
                    "vector_distance": 0.4,
                    "lexical_only": False,
                    "rerank_score": 0.5,
                    "excerpt": f"text {i}",
                    "sector": "x",
                    "project_year": 2024,
                    "chunk_type": "budget_component",
                    "keyword_proxy_matched": [],
                    "duplicate_historical_component": False,
                }
                for i in ids
            ]
            rows.append(
                {
                    "query": f"{component} q{n}",
                    "returned": len(ids),
                    "relevant": 0,
                    "precision_at_k": 0.0,
                    "hits": hits,
                    "duration_ms": 10,
                    "embedding_tokens_measured_by_provider": 5,
                    "embedding_cost_usd": 1e-7,
                    "applied": {},
                }
            )
        comps[component] = {
            "expected": "covered",
            "queries_with_a_relevant_hit": 0.0,
            "mean_precision_at_k": 0.0,
            "meets_criterion": True,
            "rows": rows,
        }
    return {"result": {"components": comps, "automatic_criteria_met": True}}


def test_the_comparison_reports_new_removed_moved_and_previously_empty_references_and_keeps_both_runs(tmp_path):
    cmp = importlib_load("compare_retrieval_s12")
    base = _result({"backend-1": [], "backend-2": [1, 2, 3], "mobile-1": [26]})
    hyb = _result({"backend-1": [4], "backend-2": [2, 1, 5], "mobile-1": []})
    (tmp_path / "a.json").write_text(json.dumps(base), encoding="utf-8")
    (tmp_path / "b.json").write_text(json.dumps(hyb), encoding="utf-8")
    review = tmp_path / "r.json"
    review.write_text(
        json.dumps({"backend-2": {"1": {"grade": "relevant", "why": "an authentication backend"}}}), encoding="utf-8"
    )
    out = tmp_path / "out"
    assert (
        cmp.main(
            [
                "--baseline",
                str(tmp_path / "a.json"),
                "--hybrid",
                str(tmp_path / "b.json"),
                "--out",
                str(out),
                "--review",
                str(review),
            ]
        )
        == 0
    )
    matrix = json.loads((out / "comparison-matrix.json").read_text(encoding="utf-8"))
    by_id = {q["id"]: q for q in matrix["queries"]}
    assert by_id["backend-1"]["previously_empty"] is True and by_id["backend-1"]["new_in_hybrid"] == [4]
    assert by_id["backend-2"]["new_in_hybrid"] == [5] and by_id["backend-2"]["removed_in_hybrid"] == [3]
    assert by_id["backend-2"]["rank_changes"] == {"1": {"baseline": 1, "hybrid": 2}, "2": {"baseline": 2, "hybrid": 1}}
    assert by_id["mobile-1"]["still_empty"] is True and by_id["mobile-1"]["removed_in_hybrid"] == [26]
    assert len(matrix["queries"]) == 12 and "No claim that the hybrid" in matrix["note"]
    sheet = (out / "review-sheet.md").read_text(encoding="utf-8")
    assert "an authentication backend" in sheet and "| pending |" in sheet and "owner" in sheet
    assert json.loads((tmp_path / "a.json").read_text(encoding="utf-8")) == base  # the inputs are never modified
    assert (
        cmp.main(["--baseline", str(tmp_path / "a.json"), "--hybrid", str(tmp_path / "b.json"), "--out", str(out)]) == 2
    )


def test_the_comparison_refuses_runs_that_do_not_share_the_same_queries(tmp_path):
    cmp = importlib_load("compare_retrieval_s12")
    base, hyb = _result({}), _result({})
    hyb["result"]["components"]["backend"]["rows"][0]["query"] = "a different query"
    with pytest.raises(ValueError, match="same queries"):
        cmp.build_matrix(base, hyb)


def importlib_load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_the_real_run_builds_its_ledger_resuming_the_carried_charges_and_refuses_a_foreign_one(tmp_path):
    """Regression: the first hybrid run of 1.4 did NOT inherit the ledger because the wiring was missing and no test
    exercised the real path's ledger construction."""
    module = load_script()
    approved = authorize(tmp_path, activity="1.4")
    write_original(tmp_path, "orig-10.1", "10.1", [0.00958])
    write_original(tmp_path, "orig-1.4", "1.4", [0.00038906])
    from app.foundation.llm.campaign import reconcile_ledgers

    rec = reconcile_ledgers(tmp_path, exclude=approved.evidence_dir)
    args = SimpleNamespace(carry_ledger=str(consolidated(tmp_path, sources=rec["sources"], reserves=rec["reserves"])))
    led = module.build_ledger(approved, args)
    assert led.carried["1.4"] == 0.00038906 and led.spent() == pytest.approx(0.00996906)
    assert led.remaining("1.4") == pytest.approx(0.04961094)
    other, third = tmp_path / "other", tmp_path / "third"
    other.mkdir()
    third.mkdir()
    fresh = module.build_ledger(authorize(other, activity="1.4"), SimpleNamespace(carry_ledger=None))
    assert fresh.carried == {} and fresh.spent() == 0
    with pytest.raises(CampaignRefused, match="another authorization"):
        module.build_ledger(
            authorize(third, activity="1.4"),
            SimpleNamespace(carry_ledger=str(consolidated(tmp_path, reference="someone-else"))),
        )


# --- phase 10A handoff: the resumption is proved through the REAL execution path (main -> run_real -> ledger -> meter) ----------

REFERENCE = "owner-auth-2026-12-02"
AUTHORIZED = {"10.1": 0.10, "1.4": 0.05, "10.2": 0.50}


def carried_body(**charges):
    """The cumulative ledger as the evidence directory holds it (same shape and the same figures as the real one)."""
    base = {"10.1": 0.00958, "1.4": 0.00039042, "10.2": 0.0}
    base.update(charges)
    return {
        "stage": "10A",
        "reference": REFERENCE,
        "cap_usd": 0.65,
        "activities": {a: {"budget_usd": AUTHORIZED[a], "conservative_charge_usd": c} for a, c in base.items()},
        "sources": {},
        "reserves": {},
    }


class ProviderCalls:
    """A fake provider that counts every call: a refusal must leave it at zero."""

    def __init__(self, tokens=7):
        self.tokens, self.created, self.clients_built = tokens, 0, 0
        self.embeddings = SimpleNamespace(create=self._create)

    async def _create(self, *, model, input, dimensions):  # noqa: A002
        self.created += 1
        data = [SimpleNamespace(index=i, embedding=[0.0]) for i, _ in enumerate(input)]
        return SimpleNamespace(usage=SimpleNamespace(prompt_tokens=self.tokens), data=data)

    def forbid_clients(self, monkeypatch):
        def _no_client(*_a, **_k):
            self.clients_built += 1
            raise AssertionError("a real provider client was built")

        monkeypatch.setattr("openai.AsyncOpenAI", _no_client)


def backed_by_originals(root, body):
    """Writes original ledgers whose entries add up to the charges the carried `body` claims, and declares them: a
    carried ledger is only accepted when the originals on disk support it. Bodies that are tampered with keep their
    tampering (only `sources` and `reserves` are filled)."""
    from app.foundation.llm.campaign import reconcile_ledgers

    if body.get("sources"):  # the test brought its own (possibly tampered) declaration
        return body
    for activity, data in (body.get("activities") or {}).items() if isinstance(body.get("activities"), dict) else []:
        charge = data.get("conservative_charge_usd") if isinstance(data, dict) else None
        if (
            isinstance(charge, (int, float))
            and charge > 0
            and not (root / f"orig-{activity}" / "ledger.jsonl").exists()
        ):
            write_original(root, f"orig-{activity}", activity, [charge])
    rec = reconcile_ledgers(root) if root.exists() else {"sources": {}, "reserves": {}}
    return {**body, "sources": rec["sources"], "reserves": rec["reserves"]}


class FakeOutcome:
    hits: list = []
    applied = {"top_k": 5, "search_mode": "hybrid"}
    retrieved = 0
    excluded_without_usable_hours = 0


def real_cli(tmp_path, monkeypatch, *, activity="1.4", carry="default", hybrid=True, tokens=7, body=None):
    """Runs `main(... --mode real ...)` for real: the guard, `run_real`, `build_ledger`, the ledger file and the evidence
    file are the production ones. Only the provider (counting fake), the database and the cross-encoder are doubles."""
    module = load_script()
    provider = ProviderCalls(tokens)
    provider.forbid_clients(monkeypatch)
    monkeypatch.setenv("MODEL_PRICES", json.dumps(PRICES))
    monkeypatch.setenv("COMPLEXITY_CLASSIFIER_MODEL", "gpt-5-mini")
    monkeypatch.setenv("AGENT_MODEL", "gpt-5-mini")
    monkeypatch.setenv("RETRIEVAL_SEARCH_MODE", "hybrid" if hybrid else "vector")
    monkeypatch.setenv("RERANKER_ENABLED", "true" if hybrid else "false")
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.setattr("app.generation.rag.retrieval.reranker.CrossEncoderReranker", lambda *_a, **_k: FakeReranker())
    searches = []

    def factory(settings, ledger, act, reranker=None):
        embedder = module._metered_embedder(settings, ledger, act, client=provider)

        class Searcher:
            async def search(self, spec):
                searches.append(spec.query)
                await embedder.embed_one(spec.query)  # the real gate and the real meter
                return FakeOutcome()

        return Searcher()

    monkeypatch.setattr(module, "_isolated_searcher", factory)
    carry_path = None
    if carry == "default":
        carry_path = tmp_path / "carried.json"
        carry_path.write_text(
            json.dumps(backed_by_originals(tmp_path / "evidence", body or carried_body())), encoding="utf-8"
        )
    elif carry is not None:
        carry_path = carry
    out = tmp_path / "evidence" / f"s12-{activity}"
    argv = [
        "run",
        "--mode",
        "real",
        "--stage",
        "10A",
        "--activity",
        activity,
        "--authorization",
        str(authorization_file(tmp_path)),
        "--out",
        str(out),
    ]
    if hybrid and activity == "1.4":
        argv += ["--retrieval-variant", "hybrid_rerank"]
    if carry_path is not None:
        argv += ["--carry-ledger", str(carry_path)]
    return module, provider, searches, out, argv


def test_the_real_path_resumes_the_cumulative_ledger_from_the_script_down_to_the_campaign_book(
    tmp_path, monkeypatch, capsys
):
    module, provider, searches, out, argv = real_cli(tmp_path, monkeypatch)
    code = module.main(argv, env=good_env())
    assert code == 0 and len(searches) == 12 and provider.created == 12 and provider.clients_built == 0
    payload = json.loads((out / "result-1.4.json").read_text(encoding="utf-8"))
    ledger_summary = payload["ledger"]
    # nothing restarted: the carried charges are the starting point of every figure
    assert payload["result"]["carried_budget_start_usd"] == {"10.1": 0.00958, "1.4": 0.00039042, "10.2": 0.0}
    own = 12 * round(7 / 1_000_000 * 0.02, 9)
    assert ledger_summary["by_activity"]["1.4"]["charged_usd"] == pytest.approx(0.00039042 + own, abs=1e-12)
    assert ledger_summary["total_charged_usd"] == pytest.approx(0.00958 + 0.00039042 + own, abs=1e-12)
    # individual caps preserved and the ingestion is not counted twice: the book has only the 12 query charges
    assert ledger_summary["by_activity"]["1.4"]["budget_usd"] == 0.05 and ledger_summary["total_cap_usd"] == 0.65
    lines = [json.loads(x) for x in (out / "ledger.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 12 and {x["operation"] for x in lines} == {"embeddings"}
    assert sum(x["charged_usd"] for x in lines) == pytest.approx(own, abs=1e-12)
    assert payload["result"]["effective_config_preflight"]["search_mode"] == "hybrid"
    assert REAL_KEY not in capsys.readouterr().out + json.dumps(payload)


def test_money_keeps_nine_decimals_through_the_resumption(tmp_path, monkeypatch):
    module, _, _, out, argv = real_cli(tmp_path, monkeypatch, tokens=1)
    assert module.main(argv, env=good_env()) == 0
    summary = json.loads((out / "result-1.4.json").read_text(encoding="utf-8"))["ledger"]
    # 1 token costs 2e-8 USD: twelve of them are 2.4e-7, which must not be rounded away at six decimals
    assert summary["by_activity"]["1.4"]["charged_usd"] == pytest.approx(0.00039042 + 12 * 2e-8, abs=1e-12)
    assert summary["by_activity"]["1.4"]["charged_usd"] != round(summary["by_activity"]["1.4"]["charged_usd"], 6)


@pytest.mark.parametrize("activity", ["1.4", "10.2"])
def test_a_run_that_must_resume_is_refused_without_a_carried_ledger_and_the_provider_is_never_called(
    tmp_path, monkeypatch, capsys, activity
):
    module, provider, searches, out, argv = real_cli(tmp_path, monkeypatch, activity=activity, carry=None)
    assert module.main(argv, env=good_env()) == 2
    assert "needs --carry-ledger" in capsys.readouterr().err
    assert (
        provider.created == 0 and provider.clients_built == 0 and searches == [] and not (out / "ledger.jsonl").exists()
    )


def test_the_first_baseline_run_needs_no_carry_because_it_is_not_a_resumption(tmp_path, monkeypatch):
    module, provider, searches, out, argv = real_cli(tmp_path, monkeypatch, hybrid=False, carry=None)
    assert module.main(argv, env=good_env()) == 0 and len(searches) == 12
    summary = json.loads((out / "result-1.4.json").read_text(encoding="utf-8"))["ledger"]
    assert summary["carried_from_earlier_runs_usd"] == {}


@pytest.mark.parametrize(
    ("label", "mutate", "needle"),
    [
        ("another reference", lambda b: b.update(reference="someone-else"), "another authorization"),
        ("another cap", lambda b: b.update(cap_usd=1.0), "authorized cap"),
        (
            "an individual budget moved",
            lambda b: b["activities"]["1.4"].update(budget_usd=0.06),
            "differs from the authorized",
        ),
        (
            "an unknown activity",
            lambda b: b["activities"].update({"10.9": {"conservative_charge_usd": 0.0}}),
            "without",
        ),
        (
            "a charge above its budget",
            lambda b: b["activities"]["1.4"].update(conservative_charge_usd=0.06),
            "already exceeds its authorized budget",
        ),
        (
            "a total above the cap",
            lambda b: b["activities"]["10.2"].update(conservative_charge_usd=0.7),
            "exceeds",
        ),
        ("a negative charge", lambda b: b["activities"]["10.1"].update(conservative_charge_usd=-0.01), "negative"),
        ("malformed activities", lambda b: b.update(activities=[1, 2]), "malformed"),
    ],
)
def test_a_carried_ledger_that_does_not_match_the_authorization_is_refused_before_any_provider_call(
    tmp_path, monkeypatch, capsys, label, mutate, needle
):
    body = carried_body()
    mutate(body)
    module, provider, searches, out, argv = real_cli(tmp_path, monkeypatch, body=body)
    assert module.main(argv, env=good_env()) == 2, label
    assert needle in capsys.readouterr().err
    assert (
        provider.created == 0 and provider.clients_built == 0 and searches == [] and not (out / "ledger.jsonl").exists()
    )


@pytest.mark.parametrize("content", [None, "{not json", ""])
def test_a_missing_or_invalid_carried_ledger_file_is_refused_before_any_provider_call(
    tmp_path, monkeypatch, capsys, content
):
    target = tmp_path / "absent.json"
    if content is not None:
        target.write_text(content, encoding="utf-8")
    module, provider, searches, _, argv = real_cli(tmp_path, monkeypatch, carry=target)
    assert module.main(argv, env=good_env()) == 2
    assert "missing or malformed" in capsys.readouterr().err
    assert provider.created == 0 and provider.clients_built == 0 and searches == []


def test_an_exhausted_budget_stops_the_resumed_run_at_the_economic_preflight_with_no_provider_call(
    tmp_path, monkeypatch
):
    module, provider, searches, out, argv = real_cli(tmp_path, monkeypatch, body=carried_body(**{"1.4": 0.05}))
    with pytest.raises(BudgetExceeded):
        module.main(argv, env=good_env())
    assert provider.created == 0 and provider.clients_built == 0 and len(searches) == 1
    assert not (out / "ledger.jsonl").exists() or (out / "ledger.jsonl").read_text(encoding="utf-8") == ""


def test_a_call_whose_worst_case_exceeds_the_remaining_balance_is_refused_even_if_it_would_fit_a_fresh_budget(
    tmp_path, monkeypatch
):
    # 1e-7 USD left of the 0.05 of 1.4; the first query alone has a guaranteed upper bound above that
    module, provider, searches, _, argv = real_cli(tmp_path, monkeypatch, body=carried_body(**{"1.4": 0.0499999}))
    with pytest.raises(BudgetExceeded, match="worst case"):
        module.main(argv, env=good_env())
    assert provider.created == 0 and len(searches) == 1


def test_the_cumulative_cap_also_stops_a_run_whose_own_activity_still_has_balance(tmp_path, monkeypatch):
    # 10.1 and 10.2 at their limits leave 0.65 - 0.10 - 0.50 = 0.05 for 1.4; with 1.4 at 0.0499999 only 1e-7 is left
    body = carried_body(**{"10.1": 0.10, "10.2": 0.5, "1.4": 0.0499999})
    module, provider, _, _, argv = real_cli(tmp_path, monkeypatch, body=body)
    with pytest.raises(BudgetExceeded):
        module.main(argv, env=good_env())
    assert provider.created == 0


def test_the_harness_steps_that_resume_always_pass_the_carried_ledger():
    root = Path(__file__).resolve().parents[2]
    harness = root / "verification" / "verify-ragas-s11.sh"
    if not harness.exists():
        pytest.skip("the verification harness is not mounted in this container")
    text = harness.read_text(encoding="utf-8")
    hybrid = text[text.index("  s12-retrieval-hybrid)") : text.index("  s12-agent-debug)")]
    agent = text[text.index("  s12-agent-debug)") : text.index("  s12-router)")]
    assert "--carry-ledger" in hybrid and "--carry-ledger" in agent
    assert "stage-10A-ledger.updated.json" in agent  # the cumulative file that includes the hybrid repetition


# --- phase 10A readiness: reconciliation with the ORIGINAL ledgers and the mandatory preflight of 10.2 -------------------------


def write_original(root, name, activity, charges, *, unknown=0):
    folder = root / name
    folder.mkdir(parents=True, exist_ok=True)
    lines = []
    for index, charge in enumerate(charges, start=1):
        lines.append(
            json.dumps(
                {
                    "activity": activity,
                    "attempt": index,
                    "charged_usd": charge,
                    "cost_usd": None if index <= unknown else charge,
                    "operation": "responses",
                    "input_tokens": 1,
                }
            )
        )
    (folder / "ledger.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")


def reconciled(root, **overrides):
    from app.foundation.llm.campaign import reconcile_ledgers

    rec = reconcile_ledgers(root)
    body = {
        "stage": "10A",
        "reference": REFERENCE,
        "cap_usd": 0.65,
        "activities": {
            a: {"budget_usd": AUTHORIZED[a], "conservative_charge_usd": rec["charges"].get(a, 0.0)} for a in AUTHORIZED
        },
        "sources": rec["sources"],
        "reserves": rec["reserves"],
    }
    body.update(overrides)
    return body


def evidence_with_originals(tmp_path):
    root = tmp_path / "evidence"
    write_original(root, "orig-10.1", "10.1", [0.00014325, 0.0012235, 0.0003], unknown=1)  # one unknown-cost worst case
    write_original(root, "orig-1.4", "1.4", [1.4e-7] * 12)
    write_original(root, "orig-1.4-hybrid", "1.4", [1.4e-7] * 12)
    (root / "ingestion-budget-1.4.json").write_text(
        json.dumps({"activity": "1.4", "charged_to_the_activity_usd": 0.0003877}), encoding="utf-8"
    )
    return root


def test_the_reconciliation_adds_every_original_ledger_and_the_ingestion_reserve_exactly_once(tmp_path):
    from app.foundation.llm.campaign import reconcile_ledgers

    root = evidence_with_originals(tmp_path)
    rec = reconcile_ledgers(root)
    assert rec["charges"]["10.1"] == pytest.approx(
        0.00014325 + 0.0012235 + 0.0003, abs=1e-12
    )  # unknown cost at worst case
    assert rec["charges"]["1.4"] == pytest.approx(24 * 1.4e-7 + 0.0003877, abs=1e-12)  # two runs + ONE reserve
    assert set(rec["sources"]) == {"orig-10.1/ledger.jsonl", "orig-1.4/ledger.jsonl", "orig-1.4-hybrid/ledger.jsonl"}
    assert rec["reserves"]["ingestion-budget-1.4.json"]["charged_usd"] == 0.0003877
    assert reconcile_ledgers(root) == rec  # reproducible
    assert reconcile_ledgers(root, exclude=root / "orig-1.4-hybrid")["charges"]["1.4"] == pytest.approx(
        12 * 1.4e-7 + 0.0003877, abs=1e-12
    )


def test_a_reconciled_ledger_is_accepted_and_the_resumed_run_starts_from_its_exact_figures(tmp_path, monkeypatch):
    root = evidence_with_originals(tmp_path)
    module, provider, searches, out, argv = real_cli(tmp_path, monkeypatch, body=reconciled(root))
    assert module.main(argv, env=good_env()) == 0 and provider.created == 12
    start = json.loads((out / "result-1.4.json").read_text(encoding="utf-8"))["result"]["carried_budget_start_usd"]
    assert start["1.4"] == pytest.approx(24 * 1.4e-7 + 0.0003877, abs=1e-12) and start["10.1"] > 0.0016


@pytest.mark.parametrize(
    ("label", "tamper", "needle"),
    [
        (
            "an original ledger is omitted",
            lambda b, r: b["sources"].pop("orig-1.4-hybrid/ledger.jsonl"),
            "omits an original ledger",
        ),
        (
            "a cited ledger is gone",
            lambda b, r: b["sources"].update({"orig-ghost/ledger.jsonl": {"sha256": "0", "entries": 1}}),
            "not present",
        ),
        (
            "a ledger changed after it was reconciled",
            lambda b, r: (
                (r / "orig-1.4" / "ledger.jsonl")
                .open("a", encoding="utf-8")
                .write(json.dumps({"activity": "1.4", "charged_usd": 0.0}) + "\n")
            ),
            "changed after it was reconciled",
        ),
        ("the reserve is omitted", lambda b, r: b["reserves"].clear(), "omits an original reserve"),
        (
            "a charge was left out (stale file)",
            lambda b, r: b["activities"]["1.4"].update(conservative_charge_usd=0.0001),
            "does not match the original ledgers",
        ),
        ("sources are not declared", lambda b, r: b.update(sources="undeclared"), "does not declare"),
        (
            "a new run was added after the consolidation",
            lambda b, r: write_original(r, "orig-1.4-extra", "1.4", [0.001]),
            "omits an original ledger",
        ),
    ],
)
def test_a_stale_or_incomplete_carried_ledger_is_refused_before_any_provider_call(
    tmp_path, monkeypatch, capsys, label, tamper, needle
):
    root = evidence_with_originals(tmp_path)
    body = reconciled(root)
    tamper(body, root)
    module, provider, searches, out, argv = real_cli(tmp_path, monkeypatch, body=body)
    assert module.main(argv, env=good_env()) == 2, label
    assert needle in capsys.readouterr().err
    assert provider.created == 0 and provider.clients_built == 0 and searches == []


def test_the_reconcile_script_reproduces_the_manual_consolidation_and_never_overwrites(tmp_path, capsys):
    cli = importlib_load("reconcile_ledger_s12")
    root = evidence_with_originals(tmp_path)
    auth = tmp_path / "auth.json"
    auth.write_text(
        json.dumps(
            {
                "authorization_reference": REFERENCE,
                "stage": "10A",
                "total_cap_usd": 0.65,
                "activity_budgets_usd": AUTHORIZED,
            }
        ),
        encoding="utf-8",
    )
    out = tmp_path / "reconciled.json"
    assert cli.main(["--evidence-root", str(root), "--authorization", str(auth), "--out", str(out)]) == 0
    body = json.loads(out.read_text(encoding="utf-8"))
    assert body["reference"] == REFERENCE and body["activities"]["10.2"]["conservative_charge_usd"] == 0
    assert body["total_conservative_charge_usd"] == pytest.approx(
        sum(a["conservative_charge_usd"] for a in body["activities"].values()), abs=1e-12
    )
    assert body["total_remaining_usd"] == pytest.approx(0.65 - body["total_conservative_charge_usd"], abs=1e-9)
    assert (
        cli.main(["--evidence-root", str(root), "--authorization", str(auth), "--out", str(out)]) == 2
    )  # no overwrite
    manual = tmp_path / "manual.json"
    manual.write_text(
        json.dumps({"activities": {"10.1": {"conservative_charge_usd": 0.5}, "1.4": {"conservative_charge_usd": 0}}}),
        encoding="utf-8",
    )
    assert (
        cli.main(
            [
                "--evidence-root",
                str(root),
                "--authorization",
                str(auth),
                "--out",
                str(tmp_path / "x.json"),
                "--expect",
                str(manual),
            ]
        )
        == 3
    )  # a manual consolidation that omits charges is detected


# --- the mandatory preflight of 10.2 and its evidence ---------------------------------------------------------------------------


class FakeSession:
    def __init__(self, corpus=(52, 15, 1536, 1536), foreign=0):
        self.corpus, self.foreign = corpus, foreign

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execute(self, statement):
        text = str(statement)
        corpus, foreign = self.corpus, self.foreign
        return (
            SimpleNamespace(one=lambda: corpus, scalar_one=lambda: foreign)
            if "vector_dims" in text
            else SimpleNamespace(scalar_one=lambda: foreign)
        )


def agent_run_fixture():
    from app.generation.agentic.agent_trace import AgentTrace, TraceAction, TraceStep
    from app.generation.agentic.reference_ledger import ReferenceHit, ReferenceLedger

    refs = ReferenceLedger()
    refs.register(
        "Auth service",
        1,
        [
            ReferenceHit(source_id=1, hours=120.0, budget_id="B1", content="Component: Auth", component_label="Auth"),
            ReferenceHit(
                source_id=2, hours=80.0, budget_id="B2", content="Component: Billing", component_label="Billing"
            ),
        ],
    )
    offered = [
        {
            "source_id": 1,
            "budget_id": "B1",
            "estimated_hours": 120.0,
            "relevance_score": 2.0,
            "excerpt": "Component: Auth",
        },
        {
            "source_id": 2,
            "budget_id": "B2",
            "estimated_hours": 80.0,
            "relevance_score": -3.0,
            "excerpt": "Component: Billing",
        },
    ]
    trace = AgentTrace(
        steps=[
            TraceStep(
                iteration=1,
                response_id="resp_1",
                reasoning_summaries=["I look for authentication references"],
                reasoning_summary_available=True,
                actions=[
                    TraceAction(
                        "search_budgets",
                        "c1",
                        {"query": "authentication service", "component_name": "Auth service"},
                        "ok",
                        observation={"references": offered},
                    )
                ],
            ),
            TraceStep(
                iteration=2,
                response_id="resp_2",
                actions=[
                    TraceAction(
                        "calculate_estimate",
                        "c2",
                        {"components": [{"name": "Auth service", "reference_amounts": [120], "source_ids": [1]}]},
                        "ok",
                    )
                ],
            ),
        ]
    )
    return SimpleNamespace(
        stopped_reason="completed",
        error_kind=None,
        trace=trace,
        ledger=refs,
        calculation={"complete": True, "components": [{"name": "Auth service", "hours": 120.0}]},
        estimate_complete=True,
        unbudgeted_components=(),
        final_text="done",
        iterations=2,
        tool_calls=2,
        cost_usd=0.01,
        duration_ms=5,
        model="gpt-5-mini",
        input_tokens=10,
        output_tokens=5,
    )


def agent_cli(tmp_path, monkeypatch, *, session=None, hybrid=True, env_overrides=None, reranker_fails=False):
    from app.generation.agentic.component_manifest import ComponentManifest, ManifestComponent

    module, provider, searches, out, argv = real_cli(
        tmp_path, monkeypatch, activity="10.2", hybrid=hybrid, body=reconciled(tmp_path / "evidence")
    )
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://estimator:estimator-dev@api-db:5432/estimator_s11eval")
    monkeypatch.setenv("LLM_SEND_TEMPERATURE", "false")
    for key, value in (env_overrides or {}).items():
        monkeypatch.setenv(key, value)
    built = []
    monkeypatch.setattr(
        "app.generation.rag.retrieval.reranker.CrossEncoderReranker",
        lambda *_a, **_k: FakeReranker(fail=reranker_fails),
    )
    monkeypatch.setattr("app.foundation.persistence.database.SessionLocal", lambda: session or FakeSession())
    manifest = ComponentManifest((ManifestComponent("auth", "Auth service", "Login and user accounts"),))

    class Router:
        def __init__(self, *a, **k):
            built.append("router")

        async def classify(self, transcript):
            return SimpleNamespace(manifest=manifest)

    class Agent:
        def __init__(self, *a, **k):
            built.append("agent")

        async def run(self, *a, **k):
            return agent_run_fixture()

    monkeypatch.setattr("app.generation.agentic.complexity_router.ComplexityRouter", Router)
    monkeypatch.setattr("app.generation.agentic.estimation_agent.EstimationAgent", Agent)
    monkeypatch.setattr(module, "metered_generate", lambda *a, **k: built.append("generate"))
    monkeypatch.setattr(module, "MeteredResponsesClient", lambda *a, **k: built.append("responses"))
    return module, provider, built, out, argv


def test_10_2_proves_the_hybrid_configuration_the_environment_and_the_corpus_before_it_builds_anything_billable(
    tmp_path, monkeypatch
):
    evidence_with_originals(tmp_path)
    module, provider, built, out, argv = agent_cli(tmp_path, monkeypatch)
    assert module.main(argv, env=good_env()) == 0
    payload = json.loads((out / "result-10.2.json").read_text(encoding="utf-8"))
    pre = payload["result"]["effective_config_preflight"]
    assert pre["retrieval"]["search_mode"] == "hybrid" and pre["retrieval"]["rerank"] is True
    assert (
        pre["retrieval"]["reranker_model"] == "cross-encoder/mmarco-mMiniLMv2-L12-H384-v1"
        and pre["retrieval"]["reranker_loaded"]
    )
    assert (
        pre["environment"]["database_target"] == "api-db:5432/estimator_s11eval" and pre["environment"]["redis"] is None
    )
    assert pre["corpus"] == {
        "chunks": 52,
        "documents": 15,
        "min_dimension": 1536,
        "max_dimension": 1536,
        "foreign_documents": 0,
    }
    assert provider.clients_built == 0 and built[:4] == ["generate", "router", "responses", "agent"]


@pytest.mark.parametrize(
    ("label", "kwargs", "needle"),
    [
        ("vector retrieval", {"hybrid": False}, "not 'hybrid'"),
        ("a reranker that cannot load", {"reranker_fails": True}, "cannot be loaded"),
        (
            "another reranker model",
            {"env_overrides": {"RERANKER_MODEL": "some/other-model"}},
            "authorized cross-encoder",
        ),
        ("another top_k", {"env_overrides": {"AGENT_SEARCH_TOP_K": "7"}}, "top_k is 7"),
        ("another distance", {"env_overrides": {"AGENT_SEARCH_DISTANCE_THRESHOLD": "0.5"}}, "distance threshold"),
        (
            "a different database",
            {"env_overrides": {"DATABASE_URL": "postgresql+asyncpg://u:p@postgresql:5432/prod"}},
            "isolated",
        ),
        ("temperature enabled", {"env_overrides": {"LLM_SEND_TEMPERATURE": "true"}}, "LLM_SEND_TEMPERATURE"),
        ("another reasoning effort", {"env_overrides": {"AGENT_REASONING_EFFORT": "high"}}, "'medium'"),
        ("a corpus with an extra chunk", {"session": FakeSession(corpus=(53, 15, 1536, 1536))}, "not the original"),
        ("a foreign document", {"session": FakeSession(foreign=1)}, "not the original"),
        ("another embedding dimension", {"session": FakeSession(corpus=(52, 15, 768, 1536))}, "not the original"),
    ],
)
def test_10_2_stops_before_any_billable_call_when_a_precondition_fails(
    tmp_path, monkeypatch, capsys, label, kwargs, needle
):
    evidence_with_originals(tmp_path)
    module, provider, built, out, argv = agent_cli(tmp_path, monkeypatch, **kwargs)
    assert module.main(argv, env=good_env()) == 4, label
    assert "PREFLIGHT FAILED (nothing billable was called)" in capsys.readouterr().err
    assert built == [] and provider.created == 0 and provider.clients_built == 0
    assert not (out / "ledger.jsonl").exists() and not (out / "result-10.2.json").exists()


def test_10_2_refuses_a_base_url_or_a_redis_cache(tmp_path, monkeypatch, capsys):
    evidence_with_originals(tmp_path)
    module, provider, built, out, argv = agent_cli(tmp_path, monkeypatch)
    assert module.main(argv, env=good_env(OPENAI_BASE_URL="http://fake:8080/v1")) == 4
    assert "OPENAI_BASE_URL" in capsys.readouterr().err and built == []


def test_the_agent_evidence_has_the_per_component_matrix_without_attributing_reasons_the_model_did_not_give(
    tmp_path, monkeypatch
):
    evidence_with_originals(tmp_path)
    module, _, _, out, argv = agent_cli(tmp_path, monkeypatch)
    assert module.main(argv, env=good_env()) == 0
    run = json.loads((out / "result-10.2.json").read_text(encoding="utf-8"))["result"]["runs"][0]
    evidence = run["evidence"]
    assert evidence["manifest"] == [{"id": "auth", "name": "Auth service", "description": "Login and user accounts"}]
    row = evidence["component_matrix"][0]
    assert row["component"] == "Auth service" and row["search_queries"] == ["authentication service"]
    assert [r["source_id"] for r in row["retrieved_references"]] == [1, 2]
    assert row["retrieved_references"][0]["canonical_hours_in_reference_ledger"] == 120.0
    assert row["selected_source_ids"] == [1] and row["unselected_source_ids"] == [2]
    assert "does NOT mean" in row["unselected_note"] and row["semantic_assessment"].startswith("pending")
    assert row["calculation"] == {"name": "Auth service", "hours": 120.0}
    api = evidence["api_capabilities_observed"]
    assert api["strict_function_tools_sent"] is True and api["responses_with_a_reasoning_summary"] == 1
    assert api["continued_with_previous_response_id"] == 1 and api["structured_outputs_strict_at_provider"] is False
    assert evidence["trace"]["steps"][0]["reasoning_summaries"] == ["I look for authentication references"]
    assert run["ledger_consumption_by_operation"] == {}


# --- the independent semantic review is reproducible and its verdicts are not the proxy's ---------------------------------------


def _judgments(**by_query):
    ids = [f"{c}-{n}" for c in ("backend", "sap", "mobile", "analytics") for n in (1, 2, 3)]
    return {i: {"relevant": [], "partial": [], "irrelevant": [], **by_query.get(i.replace("-", "_"), {})} for i in ids}


def test_the_semantic_review_counts_only_relevant_references_and_gives_the_owner_vector_pass_and_hybrid_fail(tmp_path):
    review = importlib_load("review_retrieval_s12")
    vector = _result(
        {"backend-2": [1], "backend-3": [3, 11, 9, 12, 22], "analytics-1": [36], "analytics-2": [8, 36, 12]}
    )
    hybrid = _result(
        {
            "backend-1": [1, 16, 3, 25, 24],
            "backend-2": [1, 41, 2, 3, 40],
            "backend-3": [3, 12, 11, 9, 10],
            "analytics-1": [49, 40, 36, 48, 29],
            "analytics-2": [36, 49, 12, 8, 45],
            "analytics-3": [49, 8],
        }
    )
    judgments = _judgments(
        backend_1={"partial": [1, 16, 3], "irrelevant": [25, 24]},
        backend_2={"relevant": [1], "partial": [2], "irrelevant": [41, 3, 40]},
        backend_3={"relevant": [3, 11, 9, 22], "partial": [10], "irrelevant": [12]},
        analytics_1={"relevant": [36, 49], "irrelevant": [40, 48, 29]},
        analytics_2={"relevant": [36, 49], "partial": [12, 8, 45]},
        analytics_3={"relevant": [49], "partial": [8]},
    )
    criteria = review._criteria()
    for run_ in (vector, hybrid):  # the real plan expects SAP and mobile to be uncovered
        run_["result"]["components"]["sap"]["expected"] = run_["result"]["components"]["mobile"]["expected"] = (
            "uncovered"
        )
    v = review.review_run(vector["result"], judgments, criteria)
    h = review.review_run(hybrid["result"], judgments, criteria)
    assert v["verdict"] == "PASS" and h["verdict"] == "FAIL" and h["failing_components"] == ["backend"]
    assert v["components"]["backend"]["mean_precision_at_k"] == pytest.approx(0.6)
    assert v["components"]["analytics"]["mean_precision_at_k"] == pytest.approx(0.444444, abs=1e-6)
    assert h["components"]["backend"]["mean_precision_at_k"] == pytest.approx(0.266667, abs=1e-6)
    assert h["components"]["backend"]["queries_with_a_relevant_hit"] == 2  # partial references are not relevant
    assert h["components"]["analytics"]["meets_criterion"] is True
    assert v["components"]["backend"]["rows"][0]["precision_at_k"] == 0.0  # an empty query scores zero
    # the proxy said "met" everywhere (every fixture row passes it); the review does not copy it
    assert all(c["proxy"]["meets_criterion"] for c in h["components"].values()) and h["verdict"] == "FAIL"


def test_the_semantic_review_refuses_ungraded_references_double_grades_and_overwriting(tmp_path, capsys):
    review = importlib_load("review_retrieval_s12")
    result = _result({"backend-1": [1, 2]})["result"]
    with pytest.raises(ValueError, match="no judgment"):
        review.review_run(result, _judgments(backend_1={"relevant": [1]}), review._criteria())
    with pytest.raises(ValueError, match="two grades"):
        review.review_run(result, _judgments(backend_1={"relevant": [1, 2], "partial": [2]}), review._criteria())
    with pytest.raises(ValueError, match="left no judgments"):
        review.review_run(result, {}, review._criteria())
    base, hyb = tmp_path / "a.json", tmp_path / "b.json"
    for path in (base, hyb):
        path.write_text(json.dumps(_result({"backend-1": [1]})), encoding="utf-8")
    judged = tmp_path / "j.json"
    judged.write_text(json.dumps(_judgments(backend_1={"relevant": [1]})), encoding="utf-8")
    out = tmp_path / "out"
    argv = ["--baseline", str(base), "--hybrid", str(hyb), "--judgments", str(judged), "--out", str(out)]
    assert review.main(argv) == 0
    body = json.loads((out / "independent-review.json").read_text(encoding="utf-8"))
    assert body["evidence"]["owner_judgments"]["sha256"] and body["semantic_quality_approved_by_keyword_proxy"] is False
    assert "does not approve" in (out / "independent-review.md").read_text(encoding="utf-8")
    assert review.main(argv) == 2  # never overwrites the evidence
