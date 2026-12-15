"""15.3/15.5: lossless JSON report payload, no physical write or acceptance."""
from dataclasses import dataclass
from fractions import Fraction
from hashlib import sha256
import json

from .document_analysis import TableReport
from .file_changes import ChangeKind, ChangeObservation, prepare_create


@dataclass(frozen=True, slots=True)
class ReportPayload:
    data: bytes
    digest: str


def _source(selection):
    return {"path": str(selection.path), "device": selection.device,
            "inode": selection.inode, "bytes": selection.size,
            "modified_ns": selection.modified_ns, "changed_ns": selection.changed_ns}


def encode_report(report):
    """Keep exact totals and source coordinates; never hide partial results."""
    if not isinstance(report, TableReport):
        raise ValueError("table_report_required")
    value = {
        "schema": 1,
        "complete": report.complete,
        "groups": [
            {"group": group.group, "count": group.count,
             "total": {"numerator": str(group.total.numerator),
                       "denominator": str(group.total.denominator)},
             "evidence": [{"source": _source(cited.source), "digest": cited.digest,
                           "location": cited.value.location, "text": cited.value.text}
                          for cited in group.evidence]}
            for group in report.groups],
        "duplicates": [[_source(source) for source in sources]
                       for sources in report.duplicates],
        "problems": [{"source": _source(problem.source), "record": problem.record,
                      "reason": problem.reason} for problem in report.problems]}
    data = (json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True,
                       indent=2) + "\n").encode("utf-8")
    return ReportPayload(data, sha256(data).hexdigest())


def prepare_report_output(report, folder, name, *, byte_budget):
    """A new JSON file only, never an overwrite or automatic external transfer."""
    if not isinstance(name, str) or not name.casefold().endswith(".json"):
        raise ValueError("json_output_required")
    payload = encode_report(report)
    return prepare_create(folder, name, payload.data, byte_budget=byte_budget), payload


def report_output_matches(observation, payload):
    """Domain check only; Core still needs the attempt receipt and ownership."""
    return (isinstance(observation, ChangeObservation)
            and isinstance(payload, ReportPayload)
            and observation.change.kind is ChangeKind.CREATE
            and observation.output.digest == payload.digest == sha256(payload.data).hexdigest()
            and observation.output.selection.size == len(payload.data)
            and observation.output.selection.path == observation.change.output_path
            and observation.change.digest == payload.digest
            and observation.change.size == len(payload.data))
