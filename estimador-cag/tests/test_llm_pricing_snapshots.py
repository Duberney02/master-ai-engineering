"""One price resolver for Chat and Responses (Session 12 stabilization). Offline: no provider is called."""

import pytest

from app.config import Settings
from app.foundation.llm.campaign import (
    BudgetExceeded,
    CampaignLedger,
    LedgerEntry,
    MeteredResponsesClient,
    metered_generate,
)
from app.foundation.llm.pricing import AUTHORIZED_SNAPSHOTS, resolve_price, token_cost_usd
from app.foundation.llm.responses import ResponsesUsage, response_cost_usd
from app.foundation.llm.wrapper import Completion, estimate_cost
from tests._agent_fakes import FakeResponsesClient, make_response, message_item

PRICES = {
    "gpt-5": {"input": 1.25, "cached_input": 0.125, "output": 10.0},
    "gpt-5-mini": {"input": 0.25, "cached_input": 0.025, "output": 2.0},
}
SNAPSHOT = "gpt-5-mini-2025-08-07"


def settings(prices=PRICES) -> Settings:
    return Settings(llm_provider="openai", openai_api_key="sk-test", _env_file=None, model_prices=prices)


def test_the_authorized_snapshots_are_exactly_the_two_verified_ones():
    assert AUTHORIZED_SNAPSHOTS == {"gpt-5-mini-2025-08-07": "gpt-5-mini", "gpt-5-2025-08-07": "gpt-5"}


def test_alias_and_authorized_snapshot_resolve_to_the_same_price():
    s = settings()
    assert resolve_price(s, "gpt-5-mini") is s.model_prices["gpt-5-mini"]
    assert resolve_price(s, SNAPSHOT) is s.model_prices["gpt-5-mini"]
    assert resolve_price(s, "gpt-5-2025-08-07") is s.model_prices["gpt-5"]


@pytest.mark.parametrize(
    "unknown",
    [
        "gpt-5-mini-2099-01-01",
        "gpt-5-mini-2025-08-08",
        "gpt-5-mini-",
        "gpt-5-nano",
        "gpt-5-mini-2025-08-07-x",
        "",
        None,
    ],
)
def test_an_unlisted_snapshot_or_model_has_no_price_and_is_not_guessed(unknown):
    assert resolve_price(settings(), unknown) is None


def test_no_generic_suffix_stripping_even_if_the_alias_is_configured():
    s = settings({"gpt-5-mini": PRICES["gpt-5-mini"]})
    assert resolve_price(s, "gpt-5-mini-2025-06-01") is None


def test_an_authorized_snapshot_without_a_configured_alias_has_no_price():
    assert resolve_price(settings({}), SNAPSHOT) is None
    assert resolve_price(settings({"gpt-5": PRICES["gpt-5"]}), SNAPSHOT) is None


def test_an_explicit_entry_wins_over_the_alias():
    prices = {**PRICES, SNAPSHOT: {"input": 9.0, "output": 9.0}}
    assert resolve_price(settings(prices), SNAPSHOT).input == 9.0


def test_chat_resolves_the_snapshot_that_failed_in_run_10_2():
    c = Completion(model=SNAPSHOT, input_tokens=1000, output_tokens=500)
    assert estimate_cost(settings(), c) == round((1000 * 0.25 + 500 * 2.0) / 1e6, 9) == 0.00125
    assert estimate_cost(settings(), Completion(model="gpt-5-mini-2099-01-01", input_tokens=1, output_tokens=1)) is None


def test_chat_usage_absent_is_unknown_not_zero():
    assert estimate_cost(settings(), Completion(model=SNAPSHOT, usage_available=False)) is None


def test_chat_and_responses_agree_on_the_same_usage_without_cache():
    s = settings()
    chat = estimate_cost(s, Completion(model=SNAPSHOT, input_tokens=4000, output_tokens=900))
    usage = ResponsesUsage(input_tokens=4000, output_tokens=900, available=True)
    assert chat == response_cost_usd(resolve_price(s, SNAPSHOT), usage)


def test_cached_tokens_are_a_discounted_subset_of_the_input_and_reasoning_is_not_added():
    price = resolve_price(settings(), "gpt-5-mini")
    # 1000 input of which 400 cached, 300 output of which 200 are reasoning (already inside the 300)
    assert token_cost_usd(price, 1000, 300, 400) == round((600 * 0.25 + 400 * 0.025 + 300 * 2.0) / 1e6, 9)
    assert token_cost_usd(price, 1000, 300, 5000) == token_cost_usd(price, 1000, 300, 1000)  # clamped, never negative
    assert token_cost_usd(price, 1000, 300, -5) == token_cost_usd(price, 1000, 300, 0)
    assert token_cost_usd(None, 1, 1) is None


def test_chat_never_applies_a_cache_discount_it_cannot_see():
    # `Completion` carries no cached-token count: the input is billed in full (conservative, no double counting).
    c = Completion(model="gpt-5-mini", input_tokens=1000, output_tokens=0)
    assert estimate_cost(settings(), c) == round(1000 * 0.25 / 1e6, 9)


def test_responses_prices_the_snapshot_the_provider_reports_and_does_not_borrow_from_the_request():
    from app.foundation.llm.responses import _price_for

    s = settings()
    assert _price_for(s, SNAPSHOT, "gpt-5") is s.model_prices["gpt-5-mini"]  # the REPORTED model decides
    assert _price_for(s, "gpt-5-mini-2099-01-01", "gpt-5-mini") is None  # unlisted snapshot: unknown, not the alias
    assert _price_for(s, "", "gpt-5-mini") is s.model_prices["gpt-5-mini"]  # nothing reported: the requested one


# --- ledger: precision, conservative policy and resumption ------------------------------------------------------


def ledger(tmp_path, activity="10.2", budget=0.50):
    return CampaignLedger(tmp_path / "l.jsonl", activity_budgets_usd={activity: budget}, total_cap_usd=budget)


async def test_metered_chat_records_the_measured_cost_of_an_authorized_snapshot(tmp_path):
    led = ledger(tmp_path)
    s = settings()

    async def generate(messages, **options):
        return Completion(
            model=SNAPSHOT,
            input_tokens=1000,
            output_tokens=500,
            request_cost_usd=estimate_cost(s, Completion(model=SNAPSHOT, input_tokens=1000, output_tokens=500)),
        )

    wrapped = metered_generate(generate, led, "10.2", s, operation="classifier")
    await wrapped([{"role": "user", "content": "x"}], model="gpt-5-mini", max_tokens=1000)
    (e,) = led.entries
    assert e.basis == "measured" and e.cost_usd == 0.00125 and e.charged_usd == 0.00125


async def test_an_unlisted_snapshot_is_charged_at_the_worst_case(tmp_path):
    led = ledger(tmp_path)
    s = settings()

    async def generate(messages, **options):
        return Completion(model="gpt-5-mini-2099-01-01", input_tokens=1000, output_tokens=500, request_cost_usd=None)

    wrapped = metered_generate(generate, led, "10.2", s)
    await wrapped([{"role": "user", "content": "x"}], model="gpt-5-mini", max_tokens=1000)
    (e,) = led.entries
    assert e.cost_usd is None and e.charged_usd > 0.00125  # worst case: conservative policy kept


async def test_an_unauthorized_model_is_refused_before_any_call(tmp_path):
    led = ledger(tmp_path)
    called = []

    async def generate(messages, **options):
        called.append(1)

    wrapped = metered_generate(generate, led, "10.2", settings())
    with pytest.raises(BudgetExceeded, match="no configured price"):
        await wrapped([{"role": "user", "content": "x"}], model="gpt-5-mini-2099-01-01", max_tokens=100)
    assert called == [] and led.entries == []


async def test_the_responses_client_records_the_snapshot_cost_with_nine_decimals(tmp_path):
    led = ledger(tmp_path)
    fake = FakeResponsesClient(
        [make_response([message_item("ok")], input_tokens=1234, output_tokens=567, model=SNAPSHOT)]
    )
    client = MeteredResponsesClient(settings(), led, "10.2", client=fake)
    await client.create(model="gpt-5-mini", input="hi", max_output_tokens=2000, store=False)
    (e,) = led.entries
    assert e.cost_usd == round((1234 * 0.25 + 567 * 2.0) / 1e6, 9) and e.basis == "measured"


def test_a_resumed_ledger_keeps_the_carried_charges_and_adds_the_new_ones_exactly(tmp_path):
    led = CampaignLedger(
        tmp_path / "l.jsonl",
        activity_budgets_usd={"10.2": 0.50},
        total_cap_usd=0.65,
        carried_usd={"10.1": 0.00958, "1.4": 0.00039042, "10.2": 0.08712451},
    )
    before = led.spent()
    led.record(
        LedgerEntry("10.2", "classifier", SNAPSHOT, None, 1, 10, 10, 0, 0, "measured", 0.0000225, 0.0000225, "ok")
    )
    assert before == pytest.approx(0.09709493, abs=1e-12)
    assert led.spent() == pytest.approx(0.09709493 + 0.0000225, abs=1e-12)
    assert led.spent("10.2") == pytest.approx(0.08712451 + 0.0000225, abs=1e-12)
