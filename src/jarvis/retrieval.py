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


def contains_words(haystack: tuple[str, ...], needle: tuple[str, ...]) -> bool:
    """Match a complete token sequence on word boundaries."""
    return bool(needle) and any(haystack[i:i + len(needle)] == needle
                                for i in range(len(haystack) - len(needle) + 1))


def matches_record_inflection(key: tuple[str, ...], label: tuple[str, ...],
                              mention: tuple[str, ...], query: tuple[str, ...], *,
                              quoted: bool) -> bool:
    """Recognize a softened final Turkish noun with -I or -(I)mI, locally."""
    if not (key and label and mention) or mention[:-1] != key[:-1]:
        return False
    # A bare noun label is sufficient only with a fully observed name.
    if label[:-1] != key[:-1] and not (len(label) == 1 and quoted):
        return False
    noun = key[-1]
    softened = {"ç": "c", "k": "ğ", "p": "b", "t": "d"}.get(noun[-1])
    vowels = [letter for letter in noun if letter in "aeıioöuü"]
    if softened is None or len(vowels) < 2:
        return False
    ending = dict(zip("aeıioöuü", "ıiıiuüuü"))[vowels[-1]]
    stem = noun[:-1] + softened
    shorter, longer = stem + ending, stem + ending + "m" + ending
    if label[-1] not in (noun, shorter, longer) or mention[-1] not in (shorter, longer):
        return False
    # A partially quoted final noun may omit only the known possessive/case
    # tail, and the complete label must still be observed in the request.
    return quoted or (
        mention[-1] == shorter and contains_words(query, (*key[:-1], longer)))


def literal_score(query_terms: frozenset[str], *fields: str) -> int:
    """Rank candidate data by distinct literal overlap, never choose an action."""
    return len(query_terms.intersection(terms(" ".join(fields))))
