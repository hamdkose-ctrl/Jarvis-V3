"""Small developer-owned catalog: short summaries now, literal lookup only by data."""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .capability import Capability, CapabilityCard, CapabilityHub
from .candidates import Candidate, CandidateKind
from .request import require_text
from .paths import ProfilePaths
from .provider import ModelHealth, ProviderHub

if TYPE_CHECKING:
    from .core import Instruction
    from .decision import ActionProposal
    from .request import Request


@dataclass(frozen=True, slots=True)
class CatalogEntry:
    """One short description of an area or expert plus the capabilities it owns."""

    entry_id: str
    title: str
    summary: str = field(repr=False)

    def __post_init__(self) -> None:
        require_text(self.entry_id, "catalog entry id")
        require_text(self.title, "catalog title")
        require_text(self.summary, "catalog summary")


@dataclass(frozen=True, slots=True)
class CapabilityHealthView:
    """Declared tool support and observed model health; no authorization."""

    tools: tuple[CapabilityCard, ...]
    models: tuple[ModelHealth, ...]


@dataclass(frozen=True, slots=True)
class Catalog:
    """Descriptions of the same CapabilityHub records. Never authority or routing."""

    hub: CapabilityHub
    entries: tuple[CatalogEntry, ...] = ()
    # Optional developer-owned domain input binding; it cannot authorize a proposal.
    bind_input: "Callable[[Request, ActionProposal | None], Instruction | None] | None" = field(
        default=None, repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.hub, CapabilityHub) or type(self.entries) is not tuple or not all(
                isinstance(item, CatalogEntry) for item in self.entries):
            raise ValueError("invalid catalog")
        if self.bind_input is not None and not callable(self.bind_input):
            raise ValueError("invalid domain input binding")
        ids = [item.entry_id for item in self.entries]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate catalog entry")
        capability_ids = {item.capability_id for item in self.hub.capabilities}
        if not capability_ids <= set(ids):
            raise ValueError("catalog must describe every capability")

    def cards(self) -> tuple[CatalogEntry, ...]:
        """Short Brain view: id, title and one-line summary for every area."""
        return self.entries

    def health(self, providers: ProviderHub, profile: ProfilePaths) -> CapabilityHealthView:
        """Compose the existing owners' views without probing or caching again."""
        if not isinstance(providers, ProviderHub):
            raise ValueError("trusted provider hub required")
        return CapabilityHealthView(self.hub.cards(), providers.health(profile))

    def capability(self, capability_id: str) -> Capability:
        return self.hub.get(capability_id)

    def search(self, text: str) -> tuple[CatalogEntry, ...]:
        """Literal data lookup over ids and titles; it does not interpret intent."""
        require_text(text, "catalog query")
        needle = text.strip().casefold()
        return tuple(item for item in self.entries
                     if needle in item.entry_id.casefold() or needle in item.title.casefold())

    def candidate(self, entry_id: str, *, provenance: str = "catalog", version: int = 1) -> Candidate:
        entry = next((item for item in self.entries if item.entry_id == entry_id), None)
        if entry is None:
            raise ValueError("unknown catalog entry")
        return Candidate(CandidateKind.CAPABILITY, entry.entry_id, entry.title, provenance, version)

