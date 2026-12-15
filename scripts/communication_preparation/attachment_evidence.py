"""Shared offline mail attachment evidence, not a permission or path."""
from dataclasses import dataclass, field


@dataclass(frozen=True)
class AttachmentObservation:
    provider: str
    mailbox: str = field(repr=False)
    message_id: str = field(repr=False)
    part_id: str | None = field(repr=False)
    attachment_id: str | None = field(repr=False)
    filename: str = field(repr=False)
    mime_type: str = field(repr=False)
    size: int
    digest: str
    content: bytes = field(repr=False)
