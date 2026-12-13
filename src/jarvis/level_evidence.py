"""Parse a literal absolute percentage; never interpret intent or choose a device."""

import re
from unicodedata import normalize


# This is a quantity grammar, not an action or language-intent vocabulary.
_UNITS = (
    ("sıfır", "sıfıra"), ("bir", "bire"), ("iki", "ikiye"), ("üç", "üçe"),
    ("dört", "dörde"), ("beş", "beşe"), ("altı", "altıya"), ("yedi", "yediye"),
    ("sekiz", "sekize"), ("dokuz", "dokuza"),
)
_TENS = (
    ("on", "ona"), ("yirmi", "yirmiye"), ("otuz", "otuza"), ("kırk", "kırka"),
    ("elli", "elliye"), ("altmış", "altmışa"), ("yetmiş", "yetmişe"),
    ("seksen", "seksene"), ("doksan", "doksana"),
)
_UNIT_VALUE = {word: value for value, forms in enumerate(_UNITS) for word in forms}
_TEN_VALUE = {forms[0]: 10 * value for value, forms in enumerate(_TENS, 1)}
_WORD_VALUE = _UNIT_VALUE | {word: 10 * value for value, forms in enumerate(_TENS, 1)
                            for word in forms} | {"yüz": 100, "yüze": 100}
_MORE_NUMBER_WORDS = _WORD_VALUE.keys() | {"bin", "bine", "milyon", "milyona", "milyar", "milyara"}

# A Turkish proper-name or inflection apostrophe inside a token is not a quote.
_QUOTE = re.compile(r"""["“”«»‹›‘„‟\x60「」『』]|(?<!\w)['’]|['’](?![^\W\d_])""")
# Keep a number after a sign visible; a range or expression is not one value.
_DIGIT = re.compile(r"(?<![\w.,])(?:[+\-−–—]\s*%?\s*)?\d+(?:[.,]\d+)?(?!\w|[.,]\d)")
_PERCENT_WORD = re.compile(r"\byüzde\s+")
_WORD = re.compile(r"([^\W\d_]+)")
_NEXT_WORD = re.compile(r"\s+([^\W\d_]+)")


def _spelled_percent(text, start):
    first = _WORD.match(text, start)
    if first is None or first[1] not in _WORD_VALUE:
        return None
    result = _WORD_VALUE[first[1]]
    end = first.end()
    next_word = _NEXT_WORD.match(text, end)
    if (first[1] in _TEN_VALUE and next_word is not None
            and _UNIT_VALUE.get(next_word[1], 0) > 0):
        result += _UNIT_VALUE[next_word[1]]
        end = next_word.end()
        next_word = _NEXT_WORD.match(text, end)
    if next_word is not None and next_word[1] in _MORE_NUMBER_WORDS:
        return None
    return result, end


def _normalized(text: str) -> str:
    return normalize("NFC", text).replace("İ", "i").replace("I", "ı").casefold()


def _literal_percent(text: str) -> tuple[int, int] | None:
    """One value plus its position in normalized text. No relative amounts."""
    if _QUOTE.search(text):
        return None
    value = None
    value_start = -1
    word_start = word_end = 0
    for numeric in _DIGIT.finditer(text):
        raw = numeric[0]
        prefix = text[:numeric.start()].rstrip()
        if (value is not None or len(raw) > 3 or not raw.isdecimal()
                or prefix.endswith(("+", "-", "−", "–", "—"))):
            return None
        value, value_start = int(raw), numeric.start()
    for marker in _PERCENT_WORD.finditer(text):
        if _DIGIT.match(text, marker.end()):
            value_start = marker.start()
            continue
        spelled = _spelled_percent(text, marker.end())
        if value is not None or spelled is None:
            return None
        word_start = marker.end()
        value, word_end = spelled
        value_start = marker.start()
    # A written number outside the supported data grammar cannot be silently
    # discarded just because there was also an otherwise valid digit value.
    if any(word[1] in _MORE_NUMBER_WORDS and not word_start <= word.start() < word_end
           for word in _WORD.finditer(text)):
        return None
    return (value, value_start) if value is not None and 0 <= value <= 100 else None


def requested_percent(text: str) -> int | None:
    """Return one unambiguous unquoted whole level in 0–100, or no proof."""
    found = _literal_percent(_normalized(text))
    return None if found is None else found[0]


def binds_level_target(text, proposal_id, capabilities) -> bool:
    """Check catalog device labels as data. This never detects speech act or chooses a tool."""
    normalized = _normalized(text)
    literal = _literal_percent(normalized)
    if literal is None:
        return False
    _, value_start = literal
    labels = {label: cap.capability_id for cap in capabilities for label in cap.local_level_labels}
    mentions = [(labels[word[1]], word.end()) for word in _WORD.finditer(normalized) if word[1] in labels]
    subjects = {key for key, _ in mentions}
    if len(subjects) <= 1:
        return subjects == {proposal_id}
    # More than one device: require a directly adjacent literal device label for this value.
    adjacent = {key for key, end in mentions
                if end <= value_start and normalized[end:value_start].strip(" 	%") == ""}
    return adjacent == {proposal_id}
