"""Literal candidate lookup, not interpretation, intent, or authority.

Unicode words are data tokens, not a predefined keyword pool. This baseline
does not claim semantic recall (paraphrases need a measured retrieval adapter).
"""

import unicodedata

from .request import require_text


def normalized(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold().replace("\u0307", "")


def literal_contains(query: str, *fields: str) -> bool:
    require_text(query, "lookup query")
    needle = normalized(query.strip())
    return any(needle in normalized(field) for field in fields)


def words(text: str) -> tuple[str, ...]:
    value = normalized(text)
    return tuple("".join(c if c.isalnum() else " " for c in value).split())


def terms(text: str, *, minimum_length: int = 2) -> frozenset[str]:
    return frozenset(word for word in words(text) if len(word) >= minimum_length)


def has_label(text: str, label: str) -> bool:
    """Match the complete stored label on word boundaries; not intent recognition."""
    needle = words(label)
    if not needle:
        return False
    haystack = words(text)
    return any(haystack[i:i + len(needle)] == needle for i in range(len(haystack) - len(needle) + 1))


def literal_score(query_terms: frozenset[str], *fields: str) -> int:
    """Rank candidate data by distinct literal overlap, never choose an action."""
    return len(query_terms.intersection(terms(" ".join(fields))))
