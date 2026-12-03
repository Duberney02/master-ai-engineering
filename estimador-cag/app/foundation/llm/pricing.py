"""One price resolver for Chat Completions and the Responses API (Session 12).

A provider may report a dated snapshot (`gpt-5-mini-2025-08-07`) when the request named the alias (`gpt-5-mini`). The
price of a model is looked up by its exact name in `Settings.model_prices`; when that fails, ONLY the snapshots listed
in `AUTHORIZED_SNAPSHOTS` resolve to the price of their alias. There is no suffix stripping and no "closest model":
an unlisted snapshot, or a model that is not configured, has NO price and its cost stays unknown (the campaign charges
unknown costs at their worst case).

Official tariff check (developers.openai.com model pages, read 2026-12-02): gpt-5-mini 0.25 / cached 0.025 / output
2.00 and gpt-5 1.25 / cached 0.125 / output 10.00 USD per million tokens; each page lists exactly one snapshot, the
ones below. The values themselves live in the `MODEL_PRICES` configuration, never here.
"""

from __future__ import annotations

from app.config import ModelPrice, Settings

# snapshot reported by the provider -> authorized alias whose configured price applies.
AUTHORIZED_SNAPSHOTS: dict[str, str] = {
    "gpt-5-mini-2025-08-07": "gpt-5-mini",
    "gpt-5-2025-08-07": "gpt-5",
}


def resolve_price(settings: Settings, model: str | None) -> ModelPrice | None:
    """Configured price of `model`: exact entry first, then an authorized snapshot of a configured alias."""
    if not model:
        return None
    exact = settings.model_prices.get(model)
    if exact is not None:
        return exact
    alias = AUTHORIZED_SNAPSHOTS.get(model)
    return settings.model_prices.get(alias) if alias else None


def token_cost_usd(
    price: ModelPrice | None, input_tokens: int, output_tokens: int, cached_tokens: int = 0
) -> float | None:
    """`(input - cached)*p_in + cached*p_cached + output*p_out`, per million tokens.

    Reasoning tokens are already inside `output_tokens` and are never charged again; cached tokens are a subset of
    `input_tokens` (clamped to it). Without a `cached_input` price they are billed at the input price.
    """
    if price is None:
        return None
    cached = max(0, min(cached_tokens, input_tokens))
    cached_price = price.cached_input if price.cached_input is not None else price.input
    cost = (input_tokens - cached) * price.input + cached * cached_price + output_tokens * price.output
    return round(cost / 1e6, 9)
