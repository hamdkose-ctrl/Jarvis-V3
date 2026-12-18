"""One developer-owned capability catalog. Metadata and shape validation only."""

from dataclasses import dataclass
from enum import StrEnum

from .decision import ActionProposal, Argument, ContractValue, require_value
from .request import ContextReference, require_text


class Support(StrEnum):
    SUPPORTED = "supported"
    UNAVAILABLE = "unavailable"


class ValueKind(StrEnum):
    TEXT = "text"
    INTEGER = "integer"
    NUMBER = "number"
    BOOLEAN = "boolean"
    REFERENCE = "reference"
    NULL = "null"

    def accepts(self, value: ContractValue) -> bool:
        try:
            require_value(value)
        except ValueError:
            return False
        match self:
            case ValueKind.TEXT:
                return type(value) is str
            case ValueKind.INTEGER:
                return type(value) is int
            case ValueKind.NUMBER:
                return type(value) in (int, float)
            case ValueKind.BOOLEAN:
                return type(value) is bool
            case ValueKind.REFERENCE:
                return isinstance(value, ContextReference)
            case ValueKind.NULL:
                return value is None
        return False


class EffectKind(StrEnum):
    READ_ONLY = "read_only"
    LOCAL_CHANGE = "local_change"
    EXTERNAL_CHANGE = "external_change"


@dataclass(frozen=True, slots=True)
class ArgumentSpec:
    name: str
    kind: ValueKind
    required: bool = True
    reference_kind: str | None = None
    requires_request_percent: bool = False
    literal_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        require_text(self.name, "argument name")
        if not isinstance(self.kind, ValueKind) or type(self.required) is not bool:
            raise ValueError("invalid argument specification")
        if (type(self.requires_request_percent) is not bool
                or (self.requires_request_percent and self.kind is not ValueKind.INTEGER)):
            raise ValueError("request percentage requires an integer argument")
        if type(self.literal_ids) is not tuple or (self.literal_ids and (
                self.kind is not ValueKind.TEXT or any(
                    type(name) is not str or not name.isascii() or not name.isalnum()
                    or name.casefold() != name for name in self.literal_ids)
                or len(set(self.literal_ids)) != len(self.literal_ids))):
            raise ValueError("literal identifiers must be unique canonical text")
        if self.reference_kind is not None:
            require_text(self.reference_kind, "reference kind")
            if self.kind is not ValueKind.REFERENCE:
                raise ValueError("reference kind requires reference argument")

    def accepts(self, arg: Argument) -> bool:
        if not isinstance(arg, Argument) or arg.name != self.name:
            return False
        value = arg.value
        return self.kind.accepts(value) and (not self.literal_ids or value in self.literal_ids) and (
            self.reference_kind is None or (
                isinstance(value, ContextReference) and value.kind == self.reference_kind
            )
        )


    def literal_identity(self, text: str) -> str | None:
        # Match only data identities from the capability, never action/intent words.
        normalized = text.casefold()
        found = []
        def word(char):
            return char.isalnum() or char == "_"
        for identifier in self.literal_ids:
            cursor = 0
            while (at := normalized.find(identifier, cursor)) != -1:
                end = at + len(identifier)
                if (at == 0 or not word(normalized[at - 1])) and (
                        end == len(normalized) or not word(normalized[end])):
                    found.append(identifier)
                    break
                cursor = end
        return found[0] if len(found) == 1 else None


@dataclass(frozen=True, slots=True)
class Capability:
    capability_id: str
    domain_id: str
    expert_id: str
    summary: str
    support: Support
    arguments: tuple[ArgumentSpec, ...]
    result_kind: ValueKind
    effect_kind: EffectKind
    allow_direct_local_text: bool = False
    local_level_labels: tuple[str, ...] = ()
    local_level_subject: str | None = None

    def __post_init__(self) -> None:
        for name, value in (("capability id", self.capability_id),
                            ("domain id", self.domain_id),
                            ("expert id", self.expert_id),
                            ("summary", self.summary)):
            require_text(value, name)
        if (not isinstance(self.support, Support)
                or not isinstance(self.result_kind, ValueKind)
                or not isinstance(self.effect_kind, EffectKind)):
            raise ValueError("invalid capability metadata")
        if type(self.allow_direct_local_text) is not bool or (
                self.allow_direct_local_text and (
                    self.effect_kind is not EffectKind.LOCAL_CHANGE or self.support is not Support.SUPPORTED
                    or len(self.arguments) != 1 or not (
                        self.arguments[0].requires_request_percent or self.arguments[0].literal_ids))):
            raise ValueError("direct local text requires explicit supported argument data")
        direct_level = self.allow_direct_local_text and self.arguments[0].requires_request_percent
        if (type(self.local_level_labels) is not tuple or bool(self.local_level_labels) != direct_level
                or any(type(name) is not str or not name.isalpha() for name in self.local_level_labels)):
            raise ValueError("direct level requires catalog device labels")
        if (direct_level and self.local_level_subject not in ("screen", "audio")
                or not direct_level and self.local_level_subject is not None):
            raise ValueError("direct level requires a catalog subject")
        if type(self.arguments) is not tuple or not all(
                isinstance(item, ArgumentSpec) for item in self.arguments):
            raise ValueError("invalid argument schema")
        if len({item.name for item in self.arguments}) != len(self.arguments):
            raise ValueError("duplicate argument specification")


class ArgumentSchemaError(ValueError):
    # Only the trusted, registered capability is carried to the repair prompt.
    def __init__(self, reason: str, capability: Capability):
        super().__init__(reason)
        self.capability = capability


@dataclass(frozen=True, slots=True)
class CapabilityCard:
    """Short Brain view derived from the same catalog record."""

    capability_id: str
    domain_id: str
    expert_id: str
    summary: str
    support: Support


@dataclass(frozen=True, slots=True)
class CapabilityHub:
    """Static declarations, not runtime health, routing, or permission.

    The initial catalog is empty: no execution capability exists yet.
    Only developer-controlled registrations populate the eventual shared hub.
    """

    capabilities: tuple[Capability, ...] = ()

    def __post_init__(self) -> None:
        if type(self.capabilities) is not tuple or not all(
                isinstance(item, Capability) for item in self.capabilities):
            raise ValueError("invalid capability catalog")
        if len({item.capability_id for item in self.capabilities}) != len(self.capabilities):
            raise ValueError("duplicate capability id")

    def cards(self) -> tuple[CapabilityCard, ...]:
        return tuple(CapabilityCard(item.capability_id, item.domain_id,
                                    item.expert_id, item.summary, item.support)
                     for item in self.capabilities)

    def get(self, capability_id: str) -> Capability:
        require_text(capability_id, "capability id")
        for item in self.capabilities:
            if item.capability_id == capability_id:
                return item
        raise ValueError("unknown capability")

    def validate(self, proposal: ActionProposal) -> Capability:
        """Shared structural check; Core still owns actual authorization."""
        if not isinstance(proposal, ActionProposal):
            raise ValueError("invalid action proposal")
        item = self.get(proposal.capability_id)
        if item.support is not Support.SUPPORTED:
            raise ValueError("unsupported capability")
        schema = {spec.name: spec for spec in item.arguments}
        provided = {arg.name: arg for arg in proposal.arguments}
        if provided.keys() - schema.keys():
            raise ArgumentSchemaError("unknown argument", item)
        if any(spec.required and name not in provided for name, spec in schema.items()):
            raise ArgumentSchemaError("missing required argument", item)
        if any(not schema[name].accepts(arg) for name, arg in provided.items()):
            raise ArgumentSchemaError("argument type mismatch", item)
        return item
