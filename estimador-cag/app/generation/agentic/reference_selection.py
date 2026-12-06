"""Verifiable selection of references (Session 13).

One structured call that returns, per planned component, the ids of the references the model considers pertinent. The
answer is EVIDENCE, never figures: the schema has no numeric field other than ids, and ids are verified afterwards
against the run's `ReferenceLedger` (nothing here decides a figure; the pure calculator does). The model sees only the
candidate references of each component (bounded fragments), never the whole corpus.
"""

from __future__ import annotations

import json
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
    selection: dict[str, tuple[int, ...]]  # manifest component name -> proposed ids (NOT yet verified)
    summary: str
    unknown_components: tuple[str, ...]
    completions: tuple[Completion, ...]


class ReferenceSelector:
    """Asks the model for ids. It does not verify them: `verify_request` and the assembler do."""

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
        self, manifest: ComponentManifest, candidates: Mapping[str, Sequence[LedgerEntry]]
    ) -> SelectionResult:
        options: dict = {"max_tokens": SELECTION_MAX_TOKENS}
        if self._model:
            options["model"] = self._model
        parsed, completions = await generate_structured(
            self._generate,
            self.messages(manifest, candidates),
            ReferenceSelection,
            attempts=SELECTION_ATTEMPTS,
            **options,
        )
        selection: dict[str, tuple[int, ...]] = {}
        unknown: list[str] = []
        for item in parsed.components:
            planned = manifest.resolve(item.name)
            if planned is None:
                unknown.append(item.name)
                continue
            selection[planned.name] = tuple(item.source_ids)
        return SelectionResult(selection, parsed.summary[:MAX_SUMMARY_CHARS], tuple(unknown), tuple(completions))
