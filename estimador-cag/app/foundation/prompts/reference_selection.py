"""Versioned instructions of the reference selector (Session 13): `reference_selection/<vN>/system.md`."""

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

SELECTION_PROMPTS_DIR = Path(__file__).parent / "reference_selection"
DEFAULT_SELECTION_PROMPT_VERSION = "v1"
_VERSION = re.compile(r"^v\d+$")


class UnknownSelectionPromptError(ValueError):
    """The requested version does not exist (or is not a valid name)."""


@dataclass(frozen=True)
class SelectionInstructions:
    version: str
    text: str
    sha256: str


def load_selection_instructions(version: str = DEFAULT_SELECTION_PROMPT_VERSION) -> SelectionInstructions:
    if not _VERSION.match(version):
        raise UnknownSelectionPromptError("invalid selection prompt version")
    path = SELECTION_PROMPTS_DIR / version / "system.md"
    if not path.is_file():
        raise UnknownSelectionPromptError("unknown selection prompt version")
    text = path.read_text(encoding="utf-8").strip()
    return SelectionInstructions(version=version, text=text, sha256=hashlib.sha256(text.encode("utf-8")).hexdigest())
