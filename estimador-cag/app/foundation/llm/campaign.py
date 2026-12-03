"""Controls for the REAL evaluation campaign of Session 12 (group 10). Nothing here calls a provider.

The real mode is OFF by default and is opened only by a conjunction of explicit, server-side facts: an environment
switch,
an owner's authorization file (never committed), a matching server authorization reference, an academic or
synthetic data
context, per-activity and cumulative budgets within the approved plan, models that are exactly the approved ones
and a real
credential. Anything missing refuses the run (`CampaignRefused`) before a client is built: there is no fallback to the
simulated mode and no substitution of models.

`CampaignLedger` is the reproducible record of every billable operation (chat, responses, embeddings, moderation,
judge):
who (activity), what (model and version), how much and on what basis. It never mixes three different things:

* `measured`: tokens the provider reported (`usage`);
* `estimated`: a local approximation (tokenizer count, heuristic);
* `upper_bound`: a figure that cannot be exceeded by construction (or by the technical cap of the call).

An unknown cost is charged at its upper bound, never as zero. The ledger refuses a call whose worst case does not
fit the
remaining activity or cumulative budget. Credentials are redacted from everything that is written or printed.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Literal

from app.config import ModelPrice, Settings
from app.foundation.llm.pricing import resolve_price, token_cost_usd
from app.foundation.llm.responses import ResponsesClient, ResponsesResult
from app.foundation.llm.wrapper import Completion

REAL_SWITCH_ENV = "S12_REAL_EVALUATION"
REAL_SWITCH_VALUE = "I_ACKNOWLEDGE_BILLABLE_CALLS"

# Stage plan: proposals for the owner, NOT authorizations. USD caps per activity (the sum is the stage cap).
STAGE_PLAN: dict[str, dict[str, float]] = {
    "10A": {"10.1": 0.10, "1.4": 0.05, "10.2": 0.50},
    "10B": {"10.7": 1.50},
    # 10.6 (scenario B) and 10.3 (academic acceptance) are the SAME executions: three runs of the complex
    # transcript over the
    # expanded corpus satisfy both, so their budget is requested once. Judges are charged to the activity that uses
    # them.
    "10C": {"10.5": 2.00, "10.6+10.3": 3.00},
    # The first turn of 10.4 is also the first turn that continuity needs: continuity only adds its second-turn calls.
    "10D": {"continuity": 0.30, "10.4": 3.00, "s11": 1.50},
    # Final academic acceptance (owner decision of 2026-12-03): ONE agent run over the complex transcript. It replaces
    # the extensive 10C/10D campaigns, which are out of the academic scope.
    "ACADEMIC": {"10.3": 0.50},
}
STAGE_CAPS = {
    stage: round(sum(plan.values()), 2) for stage, plan in STAGE_PLAN.items()
}  # 0.65 / 1.50 / 5.00 / 4.80 / 0.50

# The only models a campaign may use. A configured model outside this set is refused, never replaced.
APPROVED_MODELS = ("gpt-5", "gpt-5-mini", "text-embedding-3-small")
DATA_CONTEXTS = ("academic", "synthetic")

# Reference price of the embedding model (USD per million tokens). It is a constant of the repository and has NOT been
# re-verified against the provider's page for this campaign: the owner must confirm it when authorizing.
EMBEDDING_PRICES_USD_PER_MILLION = {"text-embedding-3-small": 0.02}

_KEY = re.compile(r"sk-[A-Za-z0-9_\-]{6,}")
_DUMMY_KEY = re.compile(r"(test|dummy|fake|example|placeholder|changeme|xxxx)", re.IGNORECASE)

Basis = Literal["measured", "estimated", "upper_bound"]


class CampaignRefused(Exception):
    """The real mode is not authorized. `reasons` explain every unmet condition and never contain a credential."""

    def __init__(self, reasons: list[str]) -> None:
        self.reasons = [redact(r) for r in reasons]
        super().__init__("; ".join(self.reasons))


class BudgetExceeded(Exception):
    """A call (or the sum of the calls) would exceed an approved budget: it is not made."""


def redact(text: str) -> str:
    """Remove anything that looks like an API key from text that is going to be written or printed."""
    return _KEY.sub("sk-***", text)


# --- tokens: three different things
# --------------------------------------------------------------------------------------


def embedding_token_upper_bound(text: str) -> int:
    """Guaranteed upper bound of the tokens of one embedding input: a byte-level BPE token covers at least one
    UTF-8 byte,
    and the API rejects inputs above 8 192 tokens."""
    return min(len(text.encode("utf-8")), 8192)


def embedding_cost_usd(model: str, tokens: int) -> float | None:
    price = EMBEDDING_PRICES_USD_PER_MILLION.get(model)
    return None if price is None else round(tokens / 1_000_000 * price, 9)


# --- authorization --------------------------------------------------------------------------------


@dataclass(frozen=True)
class CampaignAuthorization:
    """What the owner approved. It is loaded from a file kept OUTSIDE the repository; it never contains a credential."""

    reference: str
    data_context: str
    stage: str
    activity_budgets_usd: dict[str, float]
    total_cap_usd: float
    approved_models: tuple[str, ...]
    issued_on: str

    @classmethod
    def load(cls, path: Path) -> CampaignAuthorization:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise CampaignRefused(["the authorization file is missing or is not valid JSON"]) from None
        if not isinstance(raw, dict):
            raise CampaignRefused(["the authorization file must be a JSON object"])
        reasons: list[str] = []
        required = {"authorization_reference", "data_context", "stage", "activity_budgets_usd", "total_cap_usd"}
        reasons += [f"authorization field '{name}' is missing" for name in sorted(required - set(raw))]
        reasons += (
            ["the owner must state acknowledges_billing=true"] if raw.get("acknowledges_billing") is not True else []
        )
        if reasons:
            raise CampaignRefused(reasons)
        reference = raw["authorization_reference"]
        if not isinstance(reference, str) or not reference.strip() or len(reference) > 200:
            reasons.append("authorization_reference must be a non-blank text of at most 200 characters")
        if raw["data_context"] not in DATA_CONTEXTS:
            reasons.append("data_context must be 'academic' or 'synthetic'")
        stage = raw["stage"]
        plan = STAGE_PLAN.get(stage)
        if plan is None:
            reasons.append(f"stage must be one of {sorted(STAGE_PLAN)}")
        budgets = raw["activity_budgets_usd"]
        if not isinstance(budgets, dict) or not budgets:
            reasons.append("activity_budgets_usd must be a non-empty object")
        elif plan is not None:
            for activity, usd in budgets.items():
                if activity not in plan:
                    reasons.append(f"activity '{activity}' does not belong to stage {stage}")
                elif not isinstance(usd, (int, float)) or isinstance(usd, bool) or not 0 < usd <= plan[activity]:
                    reasons.append(f"budget of '{activity}' must be in (0, {plan[activity]}] USD (the proposed cap)")
        total = raw["total_cap_usd"]
        if not isinstance(total, (int, float)) or isinstance(total, bool) or total <= 0:
            reasons.append("total_cap_usd must be a positive number")
        elif plan is not None and total > STAGE_CAPS[stage]:
            reasons.append(f"total_cap_usd exceeds the proposed cap of stage {stage} ({STAGE_CAPS[stage]} USD)")
        elif isinstance(budgets, dict) and all(isinstance(v, (int, float)) for v in budgets.values()):
            if sum(budgets.values()) > total + 1e-9:
                reasons.append("the activity budgets add up to more than total_cap_usd")
        models = raw.get("approved_models", list(APPROVED_MODELS))
        if not isinstance(models, list) or not models or not set(models) <= set(APPROVED_MODELS):
            reasons.append(f"approved_models must be a subset of {list(APPROVED_MODELS)}")
        issued = str(raw.get("issued_on", ""))
        try:
            date.fromisoformat(issued)
        except ValueError:
            reasons.append("issued_on must be an ISO date")
        if reasons:
            raise CampaignRefused(reasons)
        return cls(
            reference=reference.strip(),
            data_context=raw["data_context"],
            stage=stage,
            activity_budgets_usd={k: float(v) for k, v in budgets.items()},
            total_cap_usd=float(total),
            approved_models=tuple(models),
            issued_on=issued,
        )


@dataclass(frozen=True)
class ApprovedRun:
    """The outcome of the guard: what may run. It holds NO credential (the client reads it from the environment)."""

    authorization: CampaignAuthorization
    activity: str
    models: dict[str, str]  # role -> model, exactly as configured
    evidence_dir: Path


def authorize_real_run(
    env: Mapping[str, str],
    authorization_path: Path | None,
    *,
    stage: str,
    activity: str,
    configured_models: Mapping[str, str | None],
    priced_models: set[str],
    evidence_dir: Path,
) -> ApprovedRun:
    """Every condition of the real mode, closed by default. It raises `CampaignRefused` listing ALL unmet conditions and
    builds no client: the caller may create real clients only with the returned `ApprovedRun`."""
    reasons: list[str] = []
    if env.get(REAL_SWITCH_ENV) != REAL_SWITCH_VALUE:
        reasons.append(f"the real mode is disabled: set {REAL_SWITCH_ENV} explicitly (it is never on by default)")
    if env.get("REDIS_URL"):
        reasons.append(
            "REDIS_URL must be unset: the completions cache would make repetitions identical and hide billing"
        )
    authorization: CampaignAuthorization | None = None
    if authorization_path is None:
        reasons.append("no owner authorization file was given (--authorization)")
    else:
        try:
            authorization = CampaignAuthorization.load(authorization_path)
        except CampaignRefused as exc:
            reasons.extend(exc.reasons)
    key = env.get("OPENAI_API_KEY", "")
    if not key or not key.startswith("sk-") or len(key) < 20 or _DUMMY_KEY.search(key):
        reasons.append("OPENAI_API_KEY is missing or is a dummy/test key (the real mode needs the real credential)")
    if authorization is not None:
        if authorization.stage != stage:
            reasons.append(f"the authorization is for stage {authorization.stage}, not {stage}")
        if activity not in authorization.activity_budgets_usd:
            reasons.append(f"activity '{activity}' has no approved budget in the authorization")
        if env.get("ADAPTIVE_STATEFUL_DATA_CONTEXT") != authorization.data_context:
            reasons.append("ADAPTIVE_STATEFUL_DATA_CONTEXT does not match the authorization's data context")
        if env.get("ADAPTIVE_STATEFUL_AUTHORIZATION_REFERENCE") != authorization.reference:
            reasons.append("ADAPTIVE_STATEFUL_AUTHORIZATION_REFERENCE does not match the authorization reference")
        for role, model in configured_models.items():
            if not model:
                reasons.append(f"the model of '{role}' is not configured (no model is chosen implicitly)")
            elif model not in authorization.approved_models:
                reasons.append(f"the model of '{role}' is not an approved one (no silent substitution)")
            elif model not in priced_models and model not in EMBEDDING_PRICES_USD_PER_MILLION:
                reasons.append(f"the model of '{role}' has no configured price (cost would be unknown)")
    if evidence_dir.exists() and any(evidence_dir.iterdir()):
        reasons.append("the evidence directory is not empty (evidence is never overwritten)")
    if reasons:
        raise CampaignRefused(reasons)
    assert authorization is not None
    return ApprovedRun(authorization, activity, {k: str(v) for k, v in configured_models.items()}, evidence_dir)


# --- ledger ---------------------------------------------------------------------------------------


@dataclass
class LedgerEntry:
    activity: str
    operation: str  # chat | responses | embeddings | moderation | judge
    model: str
    model_version: str | None
    attempt: int
    input_tokens: int
    output_tokens: int
    cached_tokens: int
    reasoning_tokens: int
    basis: Basis
    cost_usd: float | None  # None = unknown
    charged_usd: float  # what counts against the budget: the cost, or the upper bound when the cost is unknown
    status: str
    timestamp: float = field(default_factory=time.time)
    note: str = ""


class CampaignLedger:
    """Append-only record plus the budget gate. One ledger serves one campaign run; `path` is a JSONL file."""

    def __init__(
        self,
        path: Path,
        *,
        activity_budgets_usd: Mapping[str, float],
        total_cap_usd: float,
        clock: Callable[[], float] = time.time,
        carried_usd: Mapping[str, float] | None = None,
    ) -> None:
        # `carried_usd`: what earlier runs of the SAME authorization already charged per activity. A resumed run never
        # restarts the budgets: it starts from what was spent (see `load_carried`).
        self.carried = {k: float(v) for k, v in (carried_usd or {}).items()}
        self.path = path
        self.budgets = dict(activity_budgets_usd)
        self.total_cap = float(total_cap_usd)
        self._clock = clock
        self.entries: list[LedgerEntry] = []
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size:
            raise CampaignRefused(["the ledger file already has content (evidence is never overwritten)"])

    def spent(self, activity: str | None = None) -> float:
        own = sum(e.charged_usd for e in self.entries if activity is None or e.activity == activity)
        carried = sum(v for k, v in self.carried.items() if activity is None or k == activity)
        return round(own + carried, 9)

    def remaining(self, activity: str) -> float:
        return round(min(self.budgets.get(activity, 0.0) - self.spent(activity), self.total_cap - self.spent()), 9)

    def preflight(self, activity: str, worst_case_usd: float) -> None:
        """Refuse a call whose WORST case does not fit the activity budget or the cumulative cap."""
        if activity not in self.budgets:
            raise BudgetExceeded(f"activity '{activity}' has no approved budget")
        if worst_case_usd > self.remaining(activity) + 1e-12:
            raise BudgetExceeded(
                f"worst case {worst_case_usd:.6f} USD exceeds the remaining {max(self.remaining(activity), 0):.6f} USD "
                f"of '{activity}' (activity cap {self.budgets[activity]}, cumulative cap {self.total_cap})"
            )

    def record(self, entry: LedgerEntry) -> LedgerEntry:
        self.entries.append(entry)
        line = redact(json.dumps(asdict(entry), ensure_ascii=False, sort_keys=True))
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
        return entry

    def should_stop(self, activity: str, *, progress: bool) -> bool:
        """Stop policy: 80 % of an activity budget (or of the cumulative cap) spent without progress ends the
        activity."""
        used = max(self.spent(activity) / self.budgets[activity], self.spent() / self.total_cap)
        return used >= 0.8 and not progress

    def summary(self) -> dict[str, Any]:
        by_basis: dict[str, int] = {}
        for e in self.entries:
            by_basis[e.basis] = by_basis.get(e.basis, 0) + 1
        return {
            "carried_from_earlier_runs_usd": {k: round(v, 9) for k, v in self.carried.items()},
            "total_charged_usd": self.spent(),
            "total_cap_usd": self.total_cap,
            "by_activity": {a: {"charged_usd": self.spent(a), "budget_usd": b} for a, b in self.budgets.items()},
            "calls": len(self.entries),
            "calls_by_basis": by_basis,
            "unknown_cost_calls": sum(1 for e in self.entries if e.cost_usd is None),
            "operations": sorted({e.operation for e in self.entries}),
            "models": sorted({e.model for e in self.entries}),
        }


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def reconcile_ledgers(evidence_root: Path, *, exclude: Path | None = None) -> dict[str, Any]:
    """Rebuilds the cumulative charges from the ORIGINAL per-run ledgers (`<root>/*/ledger.jsonl`) and the ingestion
    reserve files (`<root>/ingestion-budget-*.json`). Every source is identified by its sha256 and counted exactly once:
    a run ledger holds only its own entries (a resumed run never copies the carried balance into it), the reserve is
    not metered by any ledger. Charges include the worst case of unknown-cost calls (`charged_usd`)."""
    charges: dict[str, float] = {}
    sources: dict[str, dict[str, Any]] = {}
    for ledger_file in sorted(evidence_root.glob("*/ledger.jsonl")):
        if exclude is not None and ledger_file.parent.resolve() == exclude.resolve():
            continue
        entries = [json.loads(x) for x in ledger_file.read_text(encoding="utf-8").splitlines() if x.strip()]
        for entry in entries:
            charges[entry["activity"]] = charges.get(entry["activity"], 0.0) + float(entry["charged_usd"])
        sources[str(ledger_file.relative_to(evidence_root))] = {"sha256": _sha256(ledger_file), "entries": len(entries)}
    reserves: dict[str, dict[str, Any]] = {}
    for reserve_file in sorted(evidence_root.glob("ingestion-budget-*.json")):
        raw = json.loads(reserve_file.read_text(encoding="utf-8"))
        amount = float(raw["charged_to_the_activity_usd"])
        charges[raw["activity"]] = charges.get(raw["activity"], 0.0) + amount
        reserves[reserve_file.name] = {
            "activity": raw["activity"],
            "sha256": _sha256(reserve_file),
            "charged_usd": amount,
        }
    return {"charges": {a: round(v, 9) for a, v in charges.items()}, "sources": sources, "reserves": reserves}


def load_carried(
    path: Path,
    *,
    reference: str,
    cap_usd: float,
    budgets_usd: Mapping[str, float] | None = None,
    evidence_root: Path | None = None,
    exclude: Path | None = None,
) -> dict[str, float]:
    """Per-activity charges of the consolidated ledger of an earlier run of the same authorization
    (`stage-10A-ledger.json`).

    Refuses a file of another authorization, one that already exceeds the cap, and (when `budgets_usd` is given) one
    whose activities or individual budgets differ from the authorized ones: a resumed run is never a fresh campaign
    and never a redistribution of the budget."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        carried = {a: float(v["conservative_charge_usd"]) for a, v in raw["activities"].items()}
        declared = {a: v.get("budget_usd") for a, v in raw["activities"].items()}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise CampaignRefused(["the carried ledger is missing or malformed"]) from None
    if raw.get("reference") != reference:
        raise CampaignRefused(["the carried ledger belongs to another authorization reference"])
    if raw.get("cap_usd") != cap_usd or sum(carried.values()) > cap_usd:
        raise CampaignRefused(["the carried ledger does not match the authorized cap or already exceeds it"])
    if any(v < 0 for v in carried.values()):
        raise CampaignRefused(["the carried ledger has a negative charge"])
    if budgets_usd is not None:
        for activity, charge in carried.items():
            if activity not in budgets_usd:
                raise CampaignRefused([f"the carried ledger has an activity without an approved budget: {activity}"])
            if declared[activity] is not None and declared[activity] != budgets_usd[activity]:
                raise CampaignRefused([f"the carried budget of {activity} differs from the authorized one"])
            if charge > budgets_usd[activity]:
                raise CampaignRefused([f"the carried charge of {activity} already exceeds its authorized budget"])
    if evidence_root is not None:
        _verify_against_originals(raw, carried, evidence_root, exclude)
    return carried


def _verify_against_originals(raw: dict, carried: dict[str, float], evidence_root: Path, exclude: Path | None) -> None:
    """A carried ledger is never accepted on trust: it must account for EVERY original ledger and reserve file present
    (same sha256) and its charges must be the ones those files add up to. A stale file that omits a charge, or one
    that does not declare its sources, is refused."""
    try:
        actual = reconcile_ledgers(evidence_root, exclude=exclude)
    except (OSError, ValueError, KeyError, TypeError):
        raise CampaignRefused(["the original ledgers cannot be read to reconcile the carried ledger"]) from None
    declared_sources, declared_reserves = raw.get("sources"), raw.get("reserves")
    if not isinstance(declared_sources, dict) or not isinstance(declared_reserves, dict):
        raise CampaignRefused(["the carried ledger does not declare the original ledgers it accounts for (stale?)"])
    for label, declared, found in (
        ("ledger", declared_sources, actual["sources"]),
        ("reserve", declared_reserves, actual["reserves"]),
    ):
        missing = sorted(set(found) - set(declared))
        if missing:
            raise CampaignRefused([f"the carried ledger omits an original {label}: {', '.join(missing)}"])
        gone = sorted(set(declared) - set(found))
        if gone:
            raise CampaignRefused(
                [f"the carried ledger cites an original {label} that is not present: {', '.join(gone)}"]
            )
        changed = sorted(k for k in found if declared[k].get("sha256") != found[k]["sha256"])
        if changed:
            raise CampaignRefused([f"an original {label} changed after it was reconciled: {', '.join(changed)}"])
    expected = dict(actual["charges"])
    for activity, reduction in _approved_reductions(raw.get("approved_reconciliation"), evidence_root, actual).items():
        expected[activity] = round(expected.get(activity, 0.0) - reduction, 9)
    for activity in set(carried) | set(expected):
        if abs(carried.get(activity, 0.0) - expected.get(activity, 0.0)) > 1e-9:
            raise CampaignRefused([f"the carried charge of {activity} does not match the original ledgers"])


def _approved_reductions(block: Any, evidence_root: Path, actual: dict[str, Any]) -> dict[str, float]:
    """Per-activity reduction of an OWNER-APPROVED repricing of earlier worst-case charges.

    The original ledgers are never edited: the derived consolidated file declares which entries it reprices and this
    check recomputes every one of them from the measured usage in the original ledger (matched by activity, operation
    and attempt, bound to the ledger's sha256) with the configured tariffs. It only accepts entries whose cost was
    unknown (charged at the worst case), never raises a charge and never repeats an entry, so nothing else can be
    omitted through it. Without the block there is no reduction."""
    if block is None:
        return {}
    refused = "the approved reconciliation of the carried ledger is invalid"
    if not isinstance(block, dict) or not isinstance(block.get("adjustments"), list) or not block["adjustments"]:
        raise CampaignRefused([f"{refused}: no adjustments"])
    for key in ("owner_approval", "proposal_sha256"):
        if not isinstance(block.get(key), str) or not block[key].strip():
            raise CampaignRefused([f"{refused}: '{key}' is missing"])
    prices = Settings(_env_file=None).model_prices
    seen: set[tuple[str, str, int]] = set()
    reductions: dict[str, float] = {}
    for adj in block["adjustments"]:
        try:
            source, activity, operation, attempt = adj["source"], adj["activity"], adj["operation"], int(adj["attempt"])
            original, reconciled = float(adj["original_charged_usd"]), float(adj["reconciled_usd"])
        except (KeyError, TypeError, ValueError):
            raise CampaignRefused([f"{refused}: malformed adjustment"]) from None
        key = (source, operation, attempt)
        if key in seen:
            raise CampaignRefused([f"{refused}: the entry {operation}#{attempt} of {source} is repeated"])
        seen.add(key)
        declared = actual["sources"].get(source)
        if declared is None or declared["sha256"] != adj.get("source_sha256"):
            raise CampaignRefused([f"{refused}: {source} is not an original ledger with that sha256"])
        rows = [json.loads(x) for x in (evidence_root / source).read_text(encoding="utf-8").splitlines() if x.strip()]
        found = [r for r in rows if (r["activity"], r["operation"], r["attempt"]) == (activity, operation, attempt)]
        if len(found) != 1:
            raise CampaignRefused([f"{refused}: {operation}#{attempt} of {activity} is not a single original entry"])
        row = found[0]
        if row["cost_usd"] is not None or row["status"] != "ok" or abs(row["charged_usd"] - original) > 1e-12:
            raise CampaignRefused([f"{refused}: {operation}#{attempt} is not an unknown-cost worst-case charge"])
        price = resolve_price_from(prices, row["model"])
        recomputed = token_cost_usd(price, row["input_tokens"], row["output_tokens"], 0)
        if recomputed is None or abs(recomputed - reconciled) > 1e-9 or reconciled > original:
            raise CampaignRefused([f"{refused}: {operation}#{attempt} does not match its measured usage and tariff"])
        reductions[activity] = reductions.get(activity, 0.0) + (original - reconciled)
    return {a: round(v, 9) for a, v in reductions.items()}


def resolve_price_from(prices: Mapping[str, ModelPrice], model: str) -> ModelPrice | None:
    """`resolve_price` over an explicit price table (exact entry, then an authorized snapshot)."""
    from app.foundation.llm.pricing import AUTHORIZED_SNAPSHOTS

    return prices.get(model) or prices.get(AUTHORIZED_SNAPSHOTS.get(model, ""))


# --- meters: they wrap the existing clients, never replace them
# ----------------------------------------------------------


def response_worst_case_usd(
    price_in: float, price_out: float, *, input_tokens_bound: int, max_output_tokens: int
) -> float:
    """Worst case of one Responses call: all the input at the input price (no cache discount) and every allowed output
    token (reasoning included) at the output price. Prices are USD per million tokens."""
    return (input_tokens_bound * price_in + max_output_tokens * price_out) / 1_000_000


class EmbeddingMeter:
    """Receives `usage.prompt_tokens` from the embedder hook (a MEASUREMENT) and charges it to the ledger."""

    def __init__(self, ledger: CampaignLedger, activity: str, model: str, *, version: str | None = None) -> None:
        self._ledger, self._activity, self._model, self._version = ledger, activity, model, version
        self.calls = 0

    def preflight(self, texts: list[str]) -> None:
        """Before embedding: the guaranteed upper bound of these inputs must fit the budget."""
        bound = sum(embedding_token_upper_bound(t) for t in texts)
        cost = embedding_cost_usd(self._model, bound)
        if cost is None:
            raise BudgetExceeded(f"no price for embedding model {self._model}: the cost would be unknown")
        self._ledger.preflight(self._activity, cost)

    def __call__(self, tokens: int) -> None:
        self.calls += 1
        cost = embedding_cost_usd(self._model, tokens)
        self._ledger.record(
            LedgerEntry(
                self._activity,
                "embeddings",
                self._model,
                self._version,
                self.calls,
                tokens,
                0,
                0,
                0,
                "measured",
                cost,
                cost or 0.0,
                "ok",
            )
        )


def _bytes(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, default=str).encode("utf-8"))


def _price(settings: Settings, model: str) -> ModelPrice:
    price = resolve_price(settings, model)
    if price is None:
        raise BudgetExceeded(f"model {model} has no configured price: the cost would be unknown")
    return price


class MeteredResponsesClient(ResponsesClient):
    """`ResponsesClient` that charges every call to the campaign ledger.

    Before the call it refuses anything whose worst case does not fit the budget (a call without
    `max_output_tokens` cannot
    be bounded and is refused). The input bound is the request's UTF-8 size (a token covers at least one byte)
    plus, for a
    chained call, the context the provider reported for the previous response: that second term is an OBSERVATION,
    so the
    bound of a chained call is not mathematically guaranteed. After the call the provider-reported usage is recorded as
    `measured`; an unknown cost is charged at the worst case, and a failed call is charged at the worst case too."""

    def __init__(self, settings: Settings, ledger: CampaignLedger, activity: str, **kwargs: Any) -> None:
        super().__init__(settings, **kwargs)
        self._ledger, self._activity = ledger, activity
        self._context: dict[str, int] = {}
        self._attempt = 0

    async def create(self, *, timeout_seconds: float | None = None, **request: Any) -> ResponsesResult:
        model = request["model"]
        price = _price(self._settings, model)
        max_output = request.get("max_output_tokens")
        if not isinstance(max_output, int) or max_output < 1:
            raise BudgetExceeded("a call without max_output_tokens cannot be bounded and is not made")
        previous = request.get("previous_response_id")
        input_bound = _bytes(request.get("input")) + _bytes(request.get("instructions")) + _bytes(request.get("tools"))
        input_bound += _bytes(request.get("text"))  # a strict JSON Schema is part of the prompt
        input_bound += self._context.get(previous, 0) if previous else 0
        worst = response_worst_case_usd(
            price.input, price.output, input_tokens_bound=input_bound, max_output_tokens=max_output
        )
        self._ledger.preflight(self._activity, worst)
        self._attempt += 1
        try:
            result = await super().create(timeout_seconds=timeout_seconds, **request)
        except BaseException as exc:
            self._ledger.record(
                LedgerEntry(
                    self._activity,
                    "responses",
                    model,
                    None,
                    self._attempt,
                    0,
                    0,
                    0,
                    0,
                    "upper_bound",
                    None,
                    worst,
                    f"error:{type(exc).__name__}",
                    note="failed call charged at its worst case",
                )
            )
            raise
        self._context[result.response_id] = result.usage.input_tokens + result.usage.output_tokens
        usage = result.usage
        self._ledger.record(
            LedgerEntry(
                self._activity,
                "responses",
                result.model,
                None,
                self._attempt,
                usage.input_tokens,
                usage.output_tokens,
                usage.cached_tokens,
                usage.reasoning_tokens,
                "measured" if usage.available else "upper_bound",
                result.cost_usd,
                result.cost_usd if result.cost_usd is not None else worst,
                result.status,
            )
        )
        return result


def metered_generate(
    generate: Callable[..., Any], ledger: CampaignLedger, activity: str, settings: Settings, *, operation: str = "chat"
) -> Callable[..., Any]:
    """Wraps a Chat-Completions generator (`generate_from_messages` shape) with the same budget gate and record.

    A call without `max_tokens` is refused; the worst case uses that cap for the output and the messages' UTF-8
    size for the
    input. Cache hits of the completions cache cost nothing and are recorded as such (basis `measured`, cost 0)."""
    attempts = {"n": 0}

    async def wrapper(messages: list[dict], *args: Any, **options: Any) -> Completion:
        model = options.get("model") or settings.effective_model()
        price = _price(settings, model)
        max_tokens = options.get("max_tokens")
        if not isinstance(max_tokens, int) or max_tokens < 1:
            raise BudgetExceeded("a call without max_tokens cannot be bounded and is not made")
        worst = response_worst_case_usd(
            price.input, price.output, input_tokens_bound=_bytes(messages), max_output_tokens=max_tokens
        )
        ledger.preflight(activity, worst)
        attempts["n"] += 1
        try:
            completion = await generate(messages, *args, **options)
        except BaseException as exc:
            ledger.record(
                LedgerEntry(
                    activity,
                    operation,
                    model,
                    None,
                    attempts["n"],
                    0,
                    0,
                    0,
                    0,
                    "upper_bound",
                    None,
                    worst,
                    f"error:{type(exc).__name__}",
                    note="failed call charged at its worst case",
                )
            )
            raise
        known = completion.usage_available and completion.request_cost_usd is not None
        ledger.record(
            LedgerEntry(
                activity,
                operation,
                completion.model or model,
                None,
                attempts["n"],
                completion.input_tokens,
                completion.output_tokens,
                0,
                0,
                "measured" if completion.usage_available else "upper_bound",
                completion.request_cost_usd if known else None,
                0.0 if completion.cache_hit else (completion.request_cost_usd if known else worst),
                "cache_hit" if completion.cache_hit else "ok",
            )
        )
        return completion

    return wrapper


__all__ = [
    "APPROVED_MODELS",
    "REAL_SWITCH_ENV",
    "REAL_SWITCH_VALUE",
    "STAGE_CAPS",
    "STAGE_PLAN",
    "ApprovedRun",
    "BudgetExceeded",
    "CampaignAuthorization",
    "CampaignLedger",
    "CampaignRefused",
    "EmbeddingMeter",
    "LedgerEntry",
    "MeteredResponsesClient",
    "authorize_real_run",
    "load_carried",
    "reconcile_ledgers",
    "embedding_cost_usd",
    "embedding_token_upper_bound",
    "metered_generate",
    "redact",
    "response_worst_case_usd",
]
