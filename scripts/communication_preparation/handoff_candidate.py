"""16.5 offline handoff experiment, not runtime authorization or a file writer.

Use the file owner's selected version and read_document callback. Equal bytes
alone cannot establish ownership, selection, or a Core-accepted effect.
"""
from hashlib import sha256

from scripts.communication_preparation.attachment_evidence import AttachmentObservation


def read_attachment_document(expected, current, selection, *, read_document, byte_budget,
                             structured_limits=None):
    """Compare refetched mail evidence and the exact selected document result.

    expected/current are trusted 16.2 observations, selection is a trusted 15
    SelectedFile. This probe does not obtain them, persist bytes, choose a
    path, authorize egress or send a draft. The runtime must bind profile,
    request, attempt and current selection at its existing Core boundary.
    """
    if type(byte_budget) is not int or byte_budget < 0:
        raise ValueError("invalid_budget")
    if not all(isinstance(item, AttachmentObservation) for item in (expected, current)):
        raise ValueError("invalid_attachment_evidence")
    fields = ("provider", "mailbox", "message_id", "part_id", "attachment_id", "filename",
              "mime_type", "size", "digest")
    if any(getattr(expected, key) != getattr(current, key) for key in fields):
        raise ValueError("attachment_version_changed")
    for observation in (expected, current):
        if (type(observation.content) is not bytes or type(observation.size) is not int
                or observation.size != len(observation.content)
                or observation.digest != sha256(observation.content).hexdigest()):
            raise ValueError("invalid_attachment_evidence")
    if expected.size > byte_budget or selection.size != expected.size:
        raise ValueError("attachment_size_or_budget_mismatch")
    result = read_document(selection, byte_budget=byte_budget, structured_limits=structured_limits)
    if result.source != selection or result.digest != expected.digest:
        raise ValueError("document_source_or_digest_mismatch")
    return result
