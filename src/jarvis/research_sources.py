"""Bounded local evidence comparison, without model output or source authority."""

from datetime import date, datetime
from decimal import Decimal
from itertools import islice
import json
import re
from urllib.parse import urlsplit

from .datapolicy import contains_secret
from .web_evidence import PageObservation, bind_excerpt


_MAX_QUOTE = 320
_STATUSES = frozenset(("observed", "no_match", "unreadable"))
_RELATIONS = frozenset(("reference", "updates", "same_host", "same_text"))
_RFC_TEXT = re.compile(r"https://www\.rfc-editor\.org/rfc/rfc([0-9]+)\.txt")
_ROLES = {"publication": "Yayın", "updated": "Güncelleme", "event": "Olay"}


def collect_sources(urls, topic, read):
    if (type(urls) is not tuple or len(urls) != 2 or len(set(urls)) != 2
            or type(topic) is not str or not 0 < len(topic.strip()) <= 100 or contains_secret(topic)):
        raise ValueError("two explicit sources and a bounded topic required")
    rows, observations, records = [], [], []
    for url in urls:
        try:
            observation = read(url)
            if not isinstance(observation, PageObservation) or observation.url != url:
                raise ValueError("source identity mismatch")
        except (OSError, ValueError):
            rows.append({"url": url, "status": "unreadable"})
            continue
        record = _observed_record(observation, topic)
        excerpt = record if record is not None else _topic_excerpt(observation, topic)
        if excerpt is None:
            rows.append({"url": url, "status": "no_match"})
        else:
            rows.append({"url": url, "status": "observed", "quote": excerpt,
                         "dates": _source_dates(observation)})
            observations.append(observation)
            records.append(record)
    if len(records) == 2 and all(item is not None for item in records) and _different_values(*records):
        rows[0]["comparison"] = "different_values"
    if len(observations) == 2 and (relation := _source_relation(*observations)):
        rows[0]["relation"] = relation
    return rows


_RECORD = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z) \| ([^|\r\n]{1,100}) \| ([^|\r\n]{1,64})")
_NUMBER_UNIT = re.compile(r"([+-]?[0-9]{1,13}(?:\.[0-9]{1,8})?)(?: ([^\W\d_]{1,20}|%))?")


def _typed_record(line):
    match = _RECORD.fullmatch(line)
    if not match:
        return None
    stamp, label, raw = match.groups()
    if label != label.strip():
        return None
    try:
        datetime.fromisoformat(stamp)
    except ValueError:
        return None
    if raw in ("true", "false"):
        return (stamp, label, "boolean", None), raw
    number = _NUMBER_UNIT.fullmatch(raw)
    if number:
        return (stamp, label, "number", number[2]), Decimal(number[1])
    return None


def _observed_record(observation, topic):
    """Only one complete, literal, explicitly timed record for the exact field."""
    found, offset = None, 0
    for original in observation.text.splitlines(keepends=True):
        line = original.rstrip("\r\n")
        match = _RECORD.fullmatch(line)
        if match and match[2] == topic.strip():
            if (found is not None or _typed_record(line) is None or len(line.split()) > 20
                    or contains_secret(line) or not line.isprintable()):
                return None
            found = bind_excerpt(observation, offset, offset + len(line), line).extract(observation)
        offset += len(original)
    return found


def _different_values(first, second):
    left, right = _typed_record(first), _typed_record(second)
    return left is not None and right is not None and left[0] == right[0] and left[1] != right[1]


def _rfc_identity(observation):
    match = _RFC_TEXT.fullmatch(observation.url)
    if match:
        header = "\n".join(observation.text.lstrip("\r\n").splitlines()[:8])
        identity = re.search(r"(?m)^Request for Comments:[ \t]*([0-9]+)\b", header)
        if identity and identity[1] == match[1]:
            return identity[1], header
    return None, ""


def _references(source, target):
    if target.url in source.links:
        return True
    number, _ = _rfc_identity(target)
    return number is not None and f"https://www.iana.org/go/rfc{number}" in source.links


def _rfc_updates(source, target):
    number, header = _rfc_identity(source)
    other, _ = _rfc_identity(target)
    if number is None or other is None or number == other:
        return False
    front = re.split(r"\n[ \t]*\n", header, maxsplit=1)[0]
    left_column = (re.split(r" {4,}", line, maxsplit=1)[0] for line in front.splitlines())
    lines = [match[1] for line in left_column
             if (match := re.fullmatch(r"Updates:[ \t]*([0-9]+(?:,[ \t]*[0-9]+)*)[ \t]*", line))]
    return len(lines) == 1 and other in re.split(r",[ \t]*", lines[0])


def _source_relation(first, second):
    if _rfc_updates(first, second) or _rfc_updates(second, first):
        return "updates"
    if _references(first, second) or _references(second, first):
        return "reference"
    if urlsplit(first.url).hostname == urlsplit(second.url).hostname:
        return "same_host"
    if first.text.split() == second.text.split():
        return "same_text"
    return None


def _topic_excerpt(observation, topic):
    text = observation.text
    pattern = r"(?<!\w)" + r"\s+".join(re.escape(word) for word in topic.split()) + r"(?!\w)"
    definitions = tuple(islice(re.finditer(
        pattern + r"[ \t]*\(([A-Z][A-Z0-9_]{1,9})\)", text, re.IGNORECASE), 33))
    aliases = {match[1] for match in definitions}
    if len(definitions) <= 32 and len(aliases) == 1:
        alias = next(iter(aliases))
        # A symbol explicitly defined by this document is not a general synonym.
        if re.fullmatch(r"[A-Z][A-Z0-9_]{1,9}", alias):
            assignment = re.compile(r"(?<!\w)" + re.escape(alias)
                                    + r"[ \t]*=[ \t]*[+(\u2212-]?[ \t]*[0-9]+(?:[.,][0-9]+)?")
            quote = _excerpt_at(observation, assignment.finditer(text, definitions[0].end()))
            if quote is not None:
                return quote
    return _excerpt_at(observation, re.finditer(pattern, text, re.IGNORECASE))


def _excerpt_at(observation, matches):
    text = observation.text
    for match in islice(matches, 32):
        window_start = max(0, match.start() - _MAX_QUOTE)
        prior = list(re.finditer(r"\S+", text[window_start:match.start()]))
        if prior and window_start and not text[window_start - 1].isspace():
            prior = prior[1:]
        start = (window_start + prior[-min(6, len(prior))].start()) if prior else match.start()
        following = list(islice(re.finditer(r"\S+", text[match.end():match.end() + _MAX_QUOTE]), 10))
        ends = [match.end()]
        ends += [match.end() + word.end() for word in following
                 if match.end() + word.end() == len(text) or text[match.end() + word.end()].isspace()]
        for end in reversed(ends):
            quote = text[start:end]
            if (len(quote) <= _MAX_QUOTE and len(quote.split()) <= 20 and not contains_secret(quote)
                    and all(char.isprintable() or char in "\r\n\t" for char in quote)):
                return bind_excerpt(observation, start, end, quote).extract(observation)
    return None


def _source_dates(observation):
    text = observation.text
    found = []
    labels = (("publication", r"Published|Publication date|Yayın tarihi"),
              ("updated", r"Last revised|Last updated|Güncelleme tarihi"),
              ("event", r"Event date|Olay tarihi"))
    for role, expression in labels:
        for raw in re.findall(r"(?im)^[ \t]*(?:" + expression + r")[ \t]*:?[ \t]*(\d{4}-\d{2}-\d{2})\b", text):
            try:
                date.fromisoformat(raw)
            except ValueError:
                continue
            item = [role, raw]
            if item not in found:
                found.append(item)
            if len(found) >= 6:
                return found
    _, header = _rfc_identity(observation)
    if header:
        month = re.search(r"(?m) {4,}([A-Z][a-z]+ [0-9]{4})[ \t]*$", header)
        if month and _valid_date("publication", month.group(1)):
            stamp = ["publication", month.group(1)]
            if stamp not in found:
                found.append(stamp)
    return found


def _valid_date(role, value):
    if type(role) is not str or role not in _ROLES or type(value) is not str or len(value) > 30:
        return False
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            date.fromisoformat(value)
            return True
        if role == "publication":
            datetime.strptime(value, "%B %Y")
            return True
    except ValueError:
        pass
    return False


def decode_sources(value, expected_urls):
    if type(value) is not str or len(value) > 3500:
        raise ValueError("invalid source summary")
    try:
        rows = json.loads(value)
    except RecursionError as error:
        raise ValueError("source summary too deeply nested") from error
    if type(rows) is not list or len(rows) != 2 or any(type(row) is not dict for row in rows):
        raise ValueError("invalid source summary")
    if tuple(row.get("url") for row in rows) != expected_urls:
        raise ValueError("source receipt does not match requested URLs")
    for index, row in enumerate(rows):
        expected = {"url", "status", "quote", "dates"}
        if "relation" in row:
            relation = row["relation"]
            if (index != 0 or rows[1].get("status") != "observed"
                    or type(relation) is not str or relation not in _RELATIONS):
                raise ValueError("invalid source relation")
            expected.add("relation")
        if "comparison" in row:
            if index != 0 or row["comparison"] != "different_values":
                raise ValueError("invalid source comparison")
            expected.add("comparison")
        status = row.get("status")
        if type(status) is not str or status not in _STATUSES:
            raise ValueError("invalid source status")
        if status != "observed":
            if row.keys() != {"url", "status"}:
                raise ValueError("unavailable source cannot carry evidence")
            continue
        quote, dates = row.get("quote"), row.get("dates")
        if (row.keys() != expected or type(quote) is not str
                or not 0 < len(quote) <= _MAX_QUOTE or not 0 < len(quote.split()) <= 20
                or contains_secret(quote) or not all(c.isprintable() or c in "\r\n\t" for c in quote)
                or type(dates) is not list or len(dates) > 6
                or any(type(item) is not list or len(item) != 2 or not _valid_date(*item) for item in dates)):
            raise ValueError("unverified source evidence")
    if "comparison" in rows[0] and (rows[1]["status"] != "observed"
                                    or not _different_values(rows[0]["quote"], rows[1]["quote"])):
        raise ValueError("unverified source comparison")
    return rows


def render_sources(value, expected_urls):
    rows = decode_sources(value, expected_urls)
    count = sum(row["status"] == "observed" for row in rows)
    lines = [f"Kaynak incelemesi: {count}/2 kaynaktan alıntı."]
    relation = rows[0].get("relation")
    if relation == "reference":
        lines.append("Bir kaynak diğerine atıf yapıyor; bağımsız teyit olarak sayılmadı.")
    elif relation == "updates":
        lines.append("RFC belgelerinden biri diğerini güncelliyor; bağımsız teyit olarak sayılmadı.")
    elif relation == "same_host":
        lines.append("Kaynaklar aynı sitede; bağımsız teyit olarak sayılmadı.")
    elif relation == "same_text":
        lines.append("Gözlenen metin aynı; ikinci bir teyit olarak sayılmadı.")
    else:
        lines.append("Kaynakların bağımsızlığı doğrulanmadı.")
    if rows[0].get("comparison") == "different_values":
        lines.append("Aynı alan ve zaman için kaynaklar farklı değer bildiriyor; hangisinin doğru olduğu doğrulanmadı.")
    else:
        lines.append("İddiaların uyumu veya çelişkisi doğrulanmadı.")
    for row in rows:
        lines.append("Kaynak: " + row["url"])
        if row["status"] == "observed":
            lines.append("Alıntı: " + json.dumps(row["quote"], ensure_ascii=False))
            if not row["dates"]:
                lines.append("Yayın veya olay tarihi doğrulanamadı.")
            for role, value in row["dates"]:
                lines.append(_ROLES[role] + " tarihi (kaynakta): " + value)
        elif row["status"] == "no_match":
            lines.append("Sayfa okundu; konuya birebir alıntı bulunamadı.")
        else:
            lines.append("Kaynak okunamadı.")
    if count < 2:
        lines.append("Karşılaştırma eksik.")
    return "\n".join(lines)
