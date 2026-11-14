"""Per-language review policies (checklists) appended to a reviewer prompt.

Only the languages present in the diff are appended, so a Go PR does not pay
tokens for the JavaScript list. Files: `ido/llm/prompts/policies/<lang>.md`.
TypeScript also gets the JavaScript list (same runtime).
"""

from __future__ import annotations

from functools import lru_cache
from importlib import resources

EXTENSIONS: dict[str, str] = {
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".jsx": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".py": "python",
    ".go": "go",
    ".java": "java",
    ".kt": "java",
    ".php": "php",
    ".rb": "ruby",
}
ORDER = ["javascript", "typescript", "python", "go", "java", "php", "ruby"]
IMPLIES = {"typescript": ["javascript"]}


def language_of(path: str) -> str | None:
    name = path.rsplit("/", 1)[-1].lower()
    dot = name.rfind(".")
    return EXTENSIONS.get(name[dot:]) if dot >= 0 else None


def languages_in(paths: list[str]) -> list[str]:
    found: set[str] = set()
    for p in paths:
        lang = language_of(p)
        if lang:
            found.add(lang)
            found.update(IMPLIES.get(lang, []))
    return [lang for lang in ORDER if lang in found]


@lru_cache(maxsize=16)
def load_policy(lang: str) -> str:
    path = resources.files("ido.llm.prompts") / "policies" / f"{lang}.md"
    return path.read_text(encoding="utf-8").strip() if path.is_file() else ""


def policy_block(paths: list[str]) -> str:
    """The '## Language checklists' section for these files ('' when none apply)."""
    parts = [text for lang in languages_in(paths) if (text := load_policy(lang))]
    if not parts:
        return ""
    return (
        "## Language checklists (for the languages in this diff)\n\n"
        "Known defect patterns; check the diff against them, report only what the "
        "diff actually shows.\n\n" + "\n\n".join(parts)
    )
