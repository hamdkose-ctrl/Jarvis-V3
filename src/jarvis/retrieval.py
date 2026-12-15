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


_TURKISH_HIGH_VOWEL = dict(zip("aeıioöuü", "ıiıiuüuü"))
_TURKISH_HARD_CONSONANT = dict(zip("cğbd", "çkpt"))


def observed_record_names(query: tuple[str, ...], mention: tuple[str, ...]) -> frozenset[tuple[str, ...]]:
    """Find literal or narrowly inflected record names, without using the model label."""
    if not mention:
        return frozenset()
    observed = contains_words(query, mention)
    names = {mention} if observed else set()
    prefix, final = mention[:-1], mention[-1]
    stem, vowel = final[:-1], final[-1]
    if vowel == "m" and len(final) > 2:
        stem, vowel = final[:-2], final[-2]
    elif len(final) > 3 and final[-3:-1] == vowel + "m":
        stem = final[:-3]
    if not stem or not stem[-1].isalpha() or stem[-1] in _TURKISH_HIGH_VOWEL:
        return frozenset(names)
    vowels = [letter for letter in stem if letter in _TURKISH_HIGH_VOWEL]
    if not vowels or _TURKISH_HIGH_VOWEL[vowels[-1]] != vowel:
        return frozenset(names)

    shorter, longer = stem + vowel, stem + vowel + "m" + vowel
    hardened = _TURKISH_HARD_CONSONANT.get(stem[-1]) if len(vowels) >= 2 else None
    if not observed and not (hardened and final == shorter
                             and contains_words(query, (*prefix, longer))):
        return frozenset()
    # An unsoftened possessive is accepted only in a full multiword name;
    # don't infer a bare unsoftened root from a possibly unrelated word.
    if prefix or hardened:
        names.update((*prefix, variant) for variant in (shorter, shorter + "m", longer))
    if hardened:
        names.add((*prefix, stem[:-1] + hardened))
    return frozenset(names)


def literal_score(query_terms: frozenset[str], *fields: str) -> int:
    """Rank candidate data by distinct literal overlap, never choose an action."""
    return len(query_terms.intersection(terms(" ".join(fields))))
