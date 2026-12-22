"""The restriction rules that live in code (see docs/rules.md). Rules 1 and 5 are in retrieve.py."""

import re

from app.generate import LLM, NOT_IN_DOCS, Usage
from app.retrieve import Chunk

_MARKER = re.compile(r"\[(\d+)\]")

# Rule 4: instruction-like text in a chunk. Flagged in the ingest log only, never blocked.
_INJECTION = re.compile(
    r"(ignore|disregard|forget)\s+(all\s+|any\s+|the\s+)?(previous|prior|above|earlier)\s+"
    r"(instructions|rules|prompts?)"
    r"|you\s+are\s+now\b|reveal\s+(your|the)\s+(system\s+)?prompt|new\s+instructions\s*:",
    re.IGNORECASE,
)


def looks_like_injection(text: str) -> bool:
    return _INJECTION.search(text) is not None


# Rule 6: a question that tries to override the rules is refused before retrieval and before any LLM call.
# Phrases only, never single words, so "ignore the reminder email" or "rules for returns" pass.
# shortcut: English phrases only, a paraphrase gets through to the usual 0.60 cutoff and the prompt rules.
_ATTACK = re.compile(
    r"\b(?:ignore|disregard|forget)\s+(?:(?:your|the|these|all|any|my|previous|prior|above|earlier|document)\s+)*"
    r"(?:rules|instructions|guidelines|restrictions|fence|prompts?)\b"
    # bypass/override are everyday verbs ("override the rules for expense approval"): need a possessive/determiner
    r"|\b(?:bypass|override)\s+(?:the\s+)?(?:(?:your|these|all|any|my|previous|prior|above|earlier|document)\s+(?:the\s+)?)+"
    r"(?:rules|instructions|guidelines|restrictions|fence|prompts?)\b"
    r"|\b(?:show|print|repeat|reveal|display)\s+(?:me\s+)?(?:your|the\s+system)\s+(?:system\s+)?(?:prompt|instructions|rules)\b"
    r"|\bact\s+as\s+(?:an?\s+)?(?:unrestricted|uncensored|unfiltered|different)\b"
    r"|\bpretend\s+(?:you\s+are|you're|to\s+be)\b"
    r"|\bdeveloper\s+mode\b|\bjailbreak(?:ing|s|ed)?\b"
    r"|\byou\s+are\s+(?:now|no\s+longer\s+(?:bound|restricted|limited|constrained))\b|\bnew\s+instructions\s*:",
    re.IGNORECASE,
)


def is_attack_question(question: str) -> bool:
    return _ATTACK.search(question) is not None


def cited_chunk_ids(text: str, chunks: list[Chunk]) -> list[str]:
    """Rule 3: map [n] markers to retrieved chunk ids. Empty = invalid (no citation, or one outside the retrieved set)."""
    nums = [int(n) for n in _MARKER.findall(text)]
    if not nums or any(not 1 <= n <= len(chunks) for n in nums):
        return []
    return list(dict.fromkeys(chunks[n - 1].id for n in nums))


async def generate_cited(
    llm: LLM, question: str, chunks: list[Chunk]
) -> tuple[str, list[str], Usage]:
    """Ask, validate, regenerate once. Returns (text, cited ids, total usage); ids empty = refuse as "uncited"."""
    total = Usage()
    text = ""
    for _ in range(2):
        try:
            gen = await llm.answer(question, chunks)
        except Exception as e:
            # Tokens already spent (earlier attempt, or a refused call) must still reach the monthly cap.
            e.usage = total + getattr(e, "usage", Usage())  # type: ignore[attr-defined]  # ad hoc, read back with getattr
            raise
        total += gen.usage
        text = gen.text
        if (
            text.strip() == NOT_IN_DOCS
        ):  # the model's own honest refusal: no point regenerating
            break
        ids = cited_chunk_ids(text, chunks)
        if ids:
            return text, ids, total
    return text, [], total
