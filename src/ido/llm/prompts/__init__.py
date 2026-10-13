"""Versioned prompt loading.

Prompts live as markdown files in this package with a `PROMPT_VERSION:` line.
Every review row records which version produced it (reviews.models) — no
prompt change ever ships unattributed.
"""

from __future__ import annotations

from functools import lru_cache

from ido.core.errors import ConfigurationError

VERSION_LINE = "PROMPT_VERSION:"


@lru_cache(maxsize=16)
def load_prompt(name: str) -> tuple[str, str]:
    """Return (prompt_text, prompt_version) for e.g. name='reviewer'.

    The version line is stripped from the text sent to the model.
    """
    from importlib import resources

    path = resources.files("ido.llm.prompts") / f"{name}.md"
    if not path.is_file():
        raise ConfigurationError(f"prompt not found: {name}")
    raw = path.read_text(encoding="utf-8")
    version = ""
    lines: list[str] = []
    for line in raw.splitlines():
        if line.startswith(VERSION_LINE):
            version = line[len(VERSION_LINE) :].strip()
        else:
            lines.append(line)
    if not version:
        raise ConfigurationError(f"prompt {name}.md missing PROMPT_VERSION line")
    return "\n".join(lines).strip(), version
