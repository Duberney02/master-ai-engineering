"""Versioned instructions of the complexity classifier (Session 12).

One directory per version (`complexity_router/<vN>/system.md`), returned verbatim with its SHA-256 so every
classification can say exactly which instructions it used.
"""

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

ROUTER_PROMPTS_DIR = Path(__file__).parent / "complexity_router"
DEFAULT_ROUTER_PROMPT_VERSION = "v1"
_VERSION = re.compile(r"^v\d+$")


class UnknownRouterPromptError(ValueError):
    """The requested version does not exist (or is not a valid name)."""


@dataclass(frozen=True)
class RouterInstructions:
    version: str
    text: str
    sha256: str


def load_router_instructions(version: str = DEFAULT_ROUTER_PROMPT_VERSION) -> RouterInstructions:
    if not _VERSION.match(version):
        raise UnknownRouterPromptError("invalid router prompt version")
    path = ROUTER_PROMPTS_DIR / version / "system.md"
    if not path.is_file():
        raise UnknownRouterPromptError("unknown router prompt version")
    text = path.read_text(encoding="utf-8").strip()
    return RouterInstructions(version=version, text=text, sha256=hashlib.sha256(text.encode("utf-8")).hexdigest())
