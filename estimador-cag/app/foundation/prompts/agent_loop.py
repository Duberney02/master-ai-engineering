"""Versioned instructions of the estimation agent (Session 12).

One directory per version (`agent_loop/<vN>/system.md`). The text is returned verbatim with its SHA-256, so a trace can
say exactly which instructions a run used. The prompt is plain text on purpose: it has no template variables.
"""

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

AGENT_PROMPTS_DIR = Path(__file__).parent / "agent_loop"
DEFAULT_AGENT_PROMPT_VERSION = "v1"
# Used when the run is given a component manifest (the scope is fixed before the agent starts).
MANIFEST_AGENT_PROMPT_VERSION = "v2"
_VERSION = re.compile(r"^v\d+$")


class UnknownAgentPromptError(ValueError):
    """The requested version does not exist (or is not a valid name)."""


@dataclass(frozen=True)
class AgentInstructions:
    version: str
    text: str
    sha256: str


def load_agent_instructions(version: str = DEFAULT_AGENT_PROMPT_VERSION) -> AgentInstructions:
    if not _VERSION.match(version):
        raise UnknownAgentPromptError("invalid agent prompt version")
    path = AGENT_PROMPTS_DIR / version / "system.md"
    if not path.is_file():
        raise UnknownAgentPromptError("unknown agent prompt version")
    text = path.read_text(encoding="utf-8").strip()
    return AgentInstructions(version=version, text=text, sha256=hashlib.sha256(text.encode("utf-8")).hexdigest())
