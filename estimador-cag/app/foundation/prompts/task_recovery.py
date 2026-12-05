"""Versioned instructions of the Selective Agent Task Recovery agent (Session 12 refined).

Same contract as `agent_loop.py`: one directory per version (`task_recovery/<vN>/system.md`), returned verbatim with
its SHA-256 so a trace says exactly which instructions a run used. Plain text, no template variables.
"""

import hashlib
import re
from pathlib import Path

from app.foundation.prompts.agent_loop import AgentInstructions, UnknownAgentPromptError

TASK_RECOVERY_PROMPTS_DIR = Path(__file__).parent / "task_recovery"
DEFAULT_TASK_RECOVERY_PROMPT_VERSION = "v1"
_VERSION = re.compile(r"^v\d+$")


def load_task_recovery_instructions(version: str = DEFAULT_TASK_RECOVERY_PROMPT_VERSION) -> AgentInstructions:
    if not _VERSION.match(version):
        raise UnknownAgentPromptError("invalid task recovery prompt version")
    path = TASK_RECOVERY_PROMPTS_DIR / version / "system.md"
    if not path.is_file():
        raise UnknownAgentPromptError("unknown task recovery prompt version")
    text = path.read_text(encoding="utf-8").strip()
    return AgentInstructions(version=version, text=text, sha256=hashlib.sha256(text.encode("utf-8")).hexdigest())
