"""Verifiable selection of references (Session 13).

One structured call that returns, per planned component, the ids of the references the model considers pertinent. The
answer is EVIDENCE, never figures: the schema has no numeric field other than ids, and ids are verified afterwards
against the run's `ReferenceLedger` (nothing here decides a figure; the pure calculator does). The model sees only the
candidate references of each component (bounded fragments), never the whole corpus.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import structlog
from pydantic import BaseModel, ConfigDict, StrictInt, StrictStr

from app.foundation.llm.structured import Generator, generate_structured
from app.foundation.llm.wrapper import Completion
from app.foundation.prompts.reference_selection import load_selection_instructions
from app.generation.agentic.component_manifest import ComponentManifest
from app.generation.agentic.reference_ledger import LedgerEntry

logger = structlog.get_logger(__name__)

MAX_FRAGMENT_CHARS = 400
MAX_SUMMARY_CHARS = 500
SELECTION_MAX_TOKENS = 4000
SELECTION_ATTEMPTS = 2  # structured attempts (an invalid answer is retried once)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class SelectedComponent(_Strict):
    name: StrictStr
    source_ids: list[StrictInt]


class ReferenceSelection(_Strict):
    components: list[SelectedComponent]
    summary: StrictStr


@dataclass(frozen=True)
class SelectionResult:
    selection: dict[str, tuple[int, ...]]
    summary: str
    unknown_components: tuple[str, ...]
    duplicate_components: tuple[str, ...]
    discarded_references: int
    reference_issues: dict[str, int]
    completions: tuple[Completion, ...]


class ReferenceSelector:
    """Filtra la salida cruda contra los candidatos. El ensamblado verifica la selección con el ledger."""

    def __init__(self, generate: Generator, model: str | None = None) -> None:
        self._generate = generate
        self._model = model
        self._instructions = load_selection_instructions()

    @property
    def identity(self) -> tuple[str, str, str]:
        return (self._model or "", self._instructions.version, self._instructions.sha256)

    def messages(
        self, manifest: ComponentManifest, candidates: Mapping[str, Sequence[LedgerEntry]]
    ) -> list[dict[str, str]]:
        blocks = []
        for component in manifest.components:
            refs = [
                {"id": e.source_id, "fragment": " ".join(e.content.split())[:MAX_FRAGMENT_CHARS]}
                for e in candidates.get(component.name, ())
            ]
            blocks.append({"name": component.name, "scope": component.description, "candidate_references": refs})
        return [
            {"role": "system", "content": self._instructions.text},
            {"role": "user", "content": "<components>\n" + json.dumps(blocks, ensure_ascii=False) + "\n</components>"},
        ]

    async def select(
        self, manifest: ComponentManifest, candidates: Mapping[str, Sequence[LedgerEntry]], *,
        correction_limit: int | None = None,
    ) -> SelectionResult:
        options: dict = {"max_tokens": SELECTION_MAX_TOKENS}
        if self._model:
            options["model"] = self._model
        parsed, completions = await generate_structured(
            self._generate,
            self.messages(manifest, candidates),
            ReferenceSelection,
            attempts=SELECTION_ATTEMPTS,
            correction_limit=correction_limit,
            **options,
        )
        selection: dict[str, tuple[int, ...]] = {}
        unknown: list[str] = []
        duplicates: list[str] = []
        allowed = {name: {entry.source_id for entry in entries} for name, entries in candidates.items()}
        known = set().union(*allowed.values())
        owners: dict[int, str] = {}
        issues: Counter[str] = Counter()
        discarded = 0
        for item in parsed.components:
            planned = manifest.resolve(item.name)
            name = planned.name if planned else None
            duplicate = name in selection
            if name is None:
                unknown.append(item.name)
            elif duplicate:
                duplicates.append(name)
            associated = allowed.get(name, set()) if name is not None else set()
            seen: set[int] = set()
            keep: list[int] = []
            for source_id in item.source_ids:
                problems = []
                if source_id in seen:
                    problems.append("repeated")
                seen.add(source_id)
                if source_id not in known:
                    problems.append("unknown")
                elif source_id not in associated:
                    problems.append("not_associated")
                if source_id in owners and owners[source_id] != name:
                    problems.append("already_assigned")
                if problems:
                    issues.update(problems)
                    discarded += 1
                elif name is not None and not duplicate:
                    owners[source_id] = name
                    keep.append(source_id)
            if name is not None and not duplicate:
                selection[name] = tuple(keep)
        return SelectionResult(
            selection,
            parsed.summary[:MAX_SUMMARY_CHARS],
            tuple(unknown),
            tuple(duplicates),
            discarded,
            dict(issues),
            tuple(completions),
        )
