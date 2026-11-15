"""The built-in concept glossary for teaching mode.

The concepts are data (`concepts.json` next to this file), not code, so a
course team can edit or extend them without touching the reviewer. Each
concept is a short, original explanation with a tiny example, the CWE ids and
keywords used to recognise it in a finding, and one guiding question.

`classify()` maps a finding to one concept without calling a model: a CWE
named by the finding (or its static-analysis provenance) wins, then keyword
matches in the title (counted double) and the description, then a default
per finding category. It only labels findings; it never decides whether a
finding is posted.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from importlib import resources
from typing import Any

ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,47}$")
_CWE_RE = re.compile(r"\bCWE[-_ ]?(\d{1,5})\b", re.IGNORECASE)


@dataclass(frozen=True)
class Example:
    language: str
    risky: str
    safer: str


@dataclass(frozen=True)
class Concept:
    id: str
    title: str
    category: str
    summary: str
    explanation: str
    question: str
    cwe: tuple[str, ...]
    keywords: tuple[str, ...]
    example: Example

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "category": self.category,
            "summary": self.summary,
            "explanation": self.explanation,
            "question": self.question,
            "cwe": list(self.cwe),
            "example": {
                "language": self.example.language,
                "risky": self.example.risky,
                "safer": self.example.safer,
            },
        }


@dataclass(frozen=True)
class Glossary:
    concepts: tuple[Concept, ...]
    category_fallback: dict[str, str]

    def get(self, concept_id: str | None) -> Concept | None:
        if not concept_id:
            return None
        return next((c for c in self.concepts if c.id == concept_id), None)

    def ids(self) -> list[str]:
        return [c.id for c in self.concepts]


def parse_glossary(data: dict[str, Any]) -> Glossary:
    """Validate the glossary data strictly: a broken file must fail tests and
    start-up loudly, not mislabel findings quietly."""
    raw = data.get("concepts")
    if not isinstance(raw, list) or not raw:
        raise ValueError("glossary: 'concepts' must be a non-empty list")
    concepts: list[Concept] = []
    seen: set[str] = set()
    for item in raw:
        cid = str(item.get("id", ""))
        if not ID_RE.match(cid) or cid in seen:
            raise ValueError(f"glossary: bad or duplicate id {cid!r}")
        seen.add(cid)
        for key in ("title", "category", "summary", "explanation", "question"):
            if not isinstance(item.get(key), str) or not item[key].strip():
                raise ValueError(f"glossary: {cid} needs a non-empty {key}")
        ex = item.get("example") or {}
        if not all(isinstance(ex.get(k), str) and ex[k] for k in ("language", "risky", "safer")):
            raise ValueError(f"glossary: {cid} needs an example with language, risky, safer")
        if len(ex["risky"].splitlines()) > 3 or len(ex["safer"].splitlines()) > 3:
            raise ValueError(f"glossary: {cid} example must stay tiny (3 lines at most)")
        cwe = tuple(str(c).upper() for c in item.get("cwe") or [])
        if any(not re.fullmatch(r"CWE-\d{1,5}", c) for c in cwe):
            raise ValueError(f"glossary: {cid} has a malformed CWE id")
        concepts.append(
            Concept(
                id=cid,
                title=item["title"].strip(),
                category=item["category"].strip(),
                summary=item["summary"].strip(),
                explanation=item["explanation"].strip(),
                question=item["question"].strip(),
                cwe=cwe,
                keywords=tuple(str(k).lower() for k in item.get("keywords") or []),
                example=Example(ex["language"], ex["risky"], ex["safer"]),
            )
        )
    fallback = {str(k): str(v) for k, v in (data.get("category_fallback") or {}).items()}
    unknown = [v for v in fallback.values() if v not in seen]
    if unknown:
        raise ValueError(f"glossary: category_fallback names unknown concepts {unknown}")
    return Glossary(concepts=tuple(concepts), category_fallback=fallback)


@lru_cache(maxsize=1)
def glossary() -> Glossary:
    text = (resources.files("ido.teaching") / "concepts.json").read_text(encoding="utf-8")
    return parse_glossary(json.loads(text))


def _cwes_in(*texts: str) -> set[str]:
    out: set[str] = set()
    for t in texts:
        for m in _CWE_RE.finditer(t or ""):
            out.add(f"CWE-{int(m.group(1))}")
    return out


def classify(
    *,
    category: str,
    title: str,
    description: str = "",
    cwe: str | list[str] | None = None,
    g: Glossary | None = None,
) -> str:
    """The concept id for one finding. Always returns an id from the glossary."""
    g = g or glossary()
    cwes = _cwes_in(title, description, *([cwe] if isinstance(cwe, str) else (cwe or [])))
    if cwes:
        for c in g.concepts:
            if cwes & set(c.cwe):
                return c.id
    title_l, desc_l = (title or "").lower(), (description or "").lower()
    best, best_score = "", 0.0
    for c in g.concepts:
        score = 0.0
        for kw in c.keywords:
            if kw in title_l:
                score += 2
            if kw in desc_l:
                score += 1
        # a concept of the finding's own category wins a tie
        if score and c.category == category:
            score += 0.5
        if score > best_score:
            best, best_score = c.id, score
    if best:
        return best
    return g.category_fallback.get(category) or g.concepts[0].id
