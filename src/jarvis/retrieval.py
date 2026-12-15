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
_TURKISH_SOFT_CONSONANT = {hard: soft for soft, hard in _TURKISH_HARD_CONSONANT.items()}


def _consonant_pair(stem: str, *, softened: bool) -> str | None:
    """Narrow reversible pairs; -nk/-ng also occurs in a one-vowel stem."""
    special = "ng" if softened else "nk"
    if stem.endswith(special):
        return stem[:-1] + ("k" if softened else "g")
    if sum(ch in _TURKISH_HIGH_VOWEL for ch in stem) < 2:
        return None
    pair = (_TURKISH_HARD_CONSONANT if softened else _TURKISH_SOFT_CONSONANT).get(stem[-1])
    return stem[:-1] + pair if pair else None


def _vowel_possessives(word: str) -> set[str]:
    """The same vowel-final noun in first/third-person possessive forms."""
    stem = word
    if len(word) > 2 and word[-2] in "ms" and word[-3] in _TURKISH_HIGH_VOWEL:
        if word[-1] == _TURKISH_HIGH_VOWEL[word[-3]]:
            stem = word[:-2]
    elif len(word) > 1 and word.endswith("m") and word[-2] in _TURKISH_HIGH_VOWEL:
        stem = word[:-1]
    vowel = _TURKISH_HIGH_VOWEL.get(stem[-1])
    if stem == word or len(stem) < 3 or vowel is None:
        return set()
    return {stem + "s" + vowel, stem + "m", stem + "m" + vowel}



def _possessive_forms(query: tuple[str, ...], mention: tuple[str, ...], *,
                      observed: bool) -> set[tuple[str, ...]]:
    """Recover the last two words of a fully observed Turkish compound name."""
    if len(mention) < 2:
        return set()
    owner, field = mention[-2:]
    # perdesi → perdesinin / kilidi → kilidimin. Do not stem arbitrary words.
    base = owner[:-3]
    if (not base or base[-1] not in "ıiuü"
            or owner[-3:] not in ("n" + _TURKISH_HIGH_VOWEL[base[-1]] + "n",
                                  "m" + _TURKISH_HIGH_VOWEL[base[-1]] + "n")):
        return set()
    if not observed:
        # A model may quote the bare possessive, but the entire inflected name
        # must be present. Never fill in a missing object or qualifier.
        if field[-1] not in "ıiuü":
            return set()
        full = field + "n" + _TURKISH_HIGH_VOWEL[field[-1]]
        if not contains_words(query, (*mention[:-1], full)):
            return set()
    fields = {field}
    # rengi → rengini; the buffer and high vowel must agree with the base.
    if (len(field) > 2 and field[-3] in "ıiuü"
            and field[-2:] == "n" + _TURKISH_HIGH_VOWEL[field[-3]]):
        fields.add(field[:-2])
    return {(*mention[:-2], owner_form, field_form)
            for owner_form in (owner, base) for field_form in fields}


def observed_record_names(query: tuple[str, ...], mention: tuple[str, ...]) -> frozenset[tuple[str, ...]]:
    """Find literal or narrowly inflected record names, without using the model label."""
    if not mention:
        return frozenset()
    observed = contains_words(query, mention)
    names = {mention} if observed else set()
    names.update(_possessive_forms(query, mention, observed=observed))
    prefix, final = mention[:-1], mention[-1]
    if observed and prefix:
        # Reverse the same narrow inflections for a plain lookup so two
        # stored spellings remain ambiguous, even when one is an exact hit.
        names.update((*prefix, form) for form in _vowel_possessives(final))
        counterpart = _consonant_pair(final, softened=False)
        last_vowel = next((ch for ch in reversed(final) if ch in _TURKISH_HIGH_VOWEL), None)
        if counterpart and last_vowel:
            vowel = _TURKISH_HIGH_VOWEL[last_vowel]
            possessed = counterpart + vowel
            names.update((*prefix, form) for form in (possessed, possessed + "m", possessed + "m" + vowel))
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
    hardened = _consonant_pair(stem, softened=True)
    if not observed and not (hardened and final == shorter
                             and contains_words(query, (*prefix, longer))):
        return frozenset(names)
    # An unsoftened possessive is accepted only in a full multiword name;
    # don't infer a bare unsoftened root from a possibly unrelated word.
    if prefix or hardened:
        names.update((*prefix, variant) for variant in (shorter, shorter + "m", longer))
    if hardened:
        names.add((*prefix, hardened))
    return frozenset(names)


def literal_score(query_terms: frozenset[str], *fields: str) -> int:
    """Rank candidate data by distinct literal overlap, never choose an action."""
    return len(query_terms.intersection(terms(" ".join(fields))))
