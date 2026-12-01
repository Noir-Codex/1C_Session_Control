from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal, Union

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    conint,
    constr,
    field_validator,
    model_validator,
)

from shared import PROTOCOL_VERSION


@dataclass(frozen=True)
class AgentCapabilities:
    session_monitoring: bool = True
    session_termination: bool = True
    filebase_detection: bool = True
    tray: bool = False
    auto_update: bool = False


@dataclass(frozen=True)
class AgentIdentity:
    agent_id: str
    name: str
    hostname: str
    ip_address: str
    os_type: str
    os_version: str
    architecture: str
    agent_version: str
    capabilities: AgentCapabilities = field(default_factory=AgentCapabilities)

    def as_payload(self) -> dict[str, Any]:
        return {"protocol_version": PROTOCOL_VERSION, **asdict(self)}


COMMAND_TYPES = frozenset({
    "refresh_state",
    "restart_monitoring",
    "terminate_session",
    "apply_settings",
    "enable_control",
    "disable_control",
})

SERVER_NODE_COMMAND_TYPES = COMMAND_TYPES | {"create_company", "update_company"}


class ComponentState(str, Enum):
    """Machine-readable availability state for a registered component."""

    ONLINE = "ONLINE"
    OFFLINE = "OFFLINE"
    DEGRADED = "DEGRADED"
    ERROR = "ERROR"
    CONNECTING = "CONNECTING"
    DISABLED = "DISABLED"
    DETACHED = "DETACHED"


class InfobaseType(str, Enum):
    SERVER = "server"
    FILE = "file"


class CommandType(str, Enum):
    REFRESH_STATE = "refresh_state"
    RESTART_MONITORING = "restart_monitoring"
    TERMINATE_SESSION = "terminate_session"
    APPLY_SETTINGS = "apply_settings"
    ENABLE_CONTROL = "enable_control"
    DISABLE_CONTROL = "disable_control"
    CREATE_COMPANY = "create_company"
    UPDATE_COMPANY = "update_company"


class _UpdateCompanyPayload(BaseModel):
    """Common identity for a partial edit of one Server Node-local company."""

    company_id: conint(strict=True, gt=0, le=9_223_372_036_854_775_807)
    section: str

    model_config = ConfigDict(extra="forbid")


class CompanyUpdateBase(BaseModel):
    """One stable local Server Node infobase assignment."""

    endpoint: constr(strict=True, strip_whitespace=True, min_length=1, max_length=255)
    cluster_id: constr(strict=True, strip_whitespace=True, min_length=1, max_length=255)
    infobase_id: constr(strict=True, strip_whitespace=True, min_length=1, max_length=255)
    infobase_name: constr(strict=True, strip_whitespace=True, min_length=1, max_length=255)

    model_config = ConfigDict(extra="forbid")


class CompanyDetailsUpdatePayload(_UpdateCompanyPayload):
    section: Literal["details"]
    name: constr(strict=True, strip_whitespace=True, min_length=1, max_length=120)
    description: constr(strict=True, max_length=1000)


class CompanyControlUpdatePayload(_UpdateCompanyPayload):
    section: Literal["control"]
    session_limit: conint(strict=True, ge=0, le=1_000_000)
    mode: Literal["monitor", "warn", "enforce"]
    offline_policy: Literal["last_policy", "reserve", "deny_new", "monitor"]
    reservation_seconds: conint(strict=True, ge=0, le=31_536_000)
    excluded_users: list[constr(strict=True, strip_whitespace=True, min_length=1, max_length=255)] = Field(..., max_length=200)


class CompanyBasesUpdatePayload(_UpdateCompanyPayload):
    section: Literal["bases"]
    bases: list[CompanyUpdateBase] = Field(..., max_length=500)

    @field_validator("bases")
    @classmethod
    def reject_duplicate_bases(cls, value: list[CompanyUpdateBase]) -> list[CompanyUpdateBase]:
        if not value:
            raise ValueError("a local company must retain at least one base")
        identities = [
            (base.endpoint, base.cluster_id, base.infobase_id)
            for base in value
        ]
        if len(identities) != len(set(identities)):
            raise ValueError("bases must not contain duplicate assignments")
        return value


CompanyUpdatePayload = Union[
    CompanyDetailsUpdatePayload,
    CompanyControlUpdatePayload,
    CompanyBasesUpdatePayload,
]


def parse_update_company_payload(payload: dict[str, Any]) -> CompanyUpdatePayload:
    """Validate a section-specific update payload for a Server Node command."""

    if not isinstance(payload, dict):
        raise ValueError("update_company payload must be an object")
    payload_types = {
        "details": CompanyDetailsUpdatePayload,
        "control": CompanyControlUpdatePayload,
        "bases": CompanyBasesUpdatePayload,
    }
    model_type = payload_types.get(payload.get("section"))
    if model_type is None:
        raise ValueError("update_company section must be details, control, or bases")
    return model_type.model_validate(payload)


class CommandStatus(str, Enum):
    PENDING = "pending"
    DELIVERED = "delivered"
    COMPLETED = "completed"
    FAILED = "failed"


class ComponentEventType(str, Enum):
    """Event categories that a component may report with a heartbeat."""

    REGISTRATION = "registration"
    HEARTBEAT = "heartbeat"
    SESSION_STARTED = "session_started"
    SESSION_ENDED = "session_ended"
    LIMIT_REACHED = "limit_reached"
    REFUSAL = "refusal"
    COMMAND = "command"
    ERROR = "error"
    OFFLINE = "offline"
    RECONNECT = "reconnect"
    SETTINGS_CHANGED = "settings_changed"


class EventLevel(str, Enum):
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"
    CRITICAL = "CRITICAL"


class _ContractModel(BaseModel):
    """Shared compatibility settings for additive protocol models."""

    model_config = ConfigDict(extra="allow")


class ComponentEvent(BaseModel):
    """One idempotently reportable event from an authenticated component.

    ``event_id`` is generated by the sender and must remain unchanged when an
    unsent event is retried. Source identity comes from the authenticated
    heartbeat endpoint, not this event body. Heartbeats may add an optional
    top-level ``events`` array containing these models without changing the
    protocol version.
    """

    event_id: constr(strict=True, strip_whitespace=True, min_length=1, max_length=128)
    event_type: ComponentEventType
    occurred_at: datetime
    level: EventLevel = EventLevel.INFO
    company_id: constr(strict=True, max_length=128) | None = None
    company_name: constr(strict=True, max_length=255) | None = None
    user_name: constr(strict=True, max_length=255) | None = None
    object_type: constr(strict=True, max_length=80) | None = None
    object_id: constr(strict=True, max_length=255) | None = None
    result: constr(strict=True, max_length=255) | None = None
    description: constr(strict=True, max_length=2000) | None = None

    model_config = ConfigDict(extra="forbid")

    @field_validator("occurred_at")
    @classmethod
    def require_utc_timestamp(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("occurred_at must include a UTC offset")
        return value.astimezone(timezone.utc)


class ProtocolEnvelope(_ContractModel):
    """Root-level protocol version shared by future request/response envelopes."""

    protocol_version: StrictInt = PROTOCOL_VERSION

    @field_validator("protocol_version")
    @classmethod
    def validate_protocol_version(cls, value: int) -> int:
        if value != PROTOCOL_VERSION:
            raise ValueError(f"Unsupported protocol version: {value}")
        return value


class ServerNodeHeartbeatResponse(ProtocolEnvelope):
    """Authenticated Control Center response to a Server Node heartbeat.

    ``node_enabled`` is the administrator-controlled registration state, not
    network availability. It defaults to ``True`` so responses from older
    Control Centers retain their existing meaning. A disabled node remains
    authenticated and should keep heartbeating so it can observe re-enablement;
    its existing ``policy`` payload should contain no companies or commands.
    """

    node_enabled: StrictBool = True
    policy: dict[str, Any]


class HeartbeatEventExtension(ProtocolEnvelope):
    """Optional additive heartbeat field; older requests omit ``events``.

    The contract allows other existing heartbeat keys so both component
    heartbeat payloads can use it without dropping their established fields.
    """

    events: list[ComponentEvent] = Field(default_factory=list)

    @field_validator("events")
    @classmethod
    def bound_event_batch(cls, value: list[ComponentEvent]) -> list[ComponentEvent]:
        if len(value) > 100:
            raise ValueError("A heartbeat may report at most 100 events")
        return value


class _StableSnapshot(_ContractModel):
    """Normalized records use component-scoped IDs, not display labels."""

    source_id: str
    base_id: str

    @field_validator("source_id", "base_id")
    @classmethod
    def validate_stable_id(cls, value: str) -> str:
        if not value or not value.strip():
            raise ValueError("Stable IDs must not be empty")
        return value


class SessionSnapshot(_StableSnapshot):
    """Session record normalized from either a Server Node or Client Agent.

    The stable identity is the tuple (source_id, base_id, session_id). Server
    session IDs are scoped to their source/base; Client Agent IDs may represent
    a local process. Existing endpoint payloads remain unchanged and can be
    adapted to this model by supplying the registered component ID as source_id.
    """

    session_id: str
    user_name: str = ""
    host: str = ""
    ip_address: str = ""
    app_id: str = ""
    application: str = ""
    started_at: str = ""

    @field_validator("session_id")
    @classmethod
    def validate_session_id(cls, value: str) -> str:
        if not value or not value.strip():
            raise ValueError("session_id must not be empty")
        return value

    @property
    def stable_identity(self) -> tuple[str, str, str]:
        return self.source_id, self.base_id, self.session_id


class InfobaseSnapshot(_StableSnapshot):
    """Infobase record normalized from a Server Node or Client Agent."""

    name: str
    kind: InfobaseType
    status: ComponentState = ComponentState.ONLINE
    cluster_id: str | None = None
    endpoint: str | None = None
    path: str | None = None
    available: bool | None = None

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        if not value or not value.strip():
            raise ValueError("name must not be empty")
        return value

    @property
    def stable_identity(self) -> tuple[str, str]:
        return self.source_id, self.base_id


CommandId = Union[StrictInt, StrictStr]


def _validate_command_id(value: CommandId) -> CommandId:
    if isinstance(value, bool) or (isinstance(value, int) and value <= 0):
        raise ValueError("command_id must be a positive integer or non-empty string")
    if isinstance(value, str) and not value.strip():
        raise ValueError("command_id must be a positive integer or non-empty string")
    return value


class CommandRequest(ProtocolEnvelope):
    """Target-scoped command without changing the existing heartbeat format."""

    command_id: CommandId
    target_id: str
    command_type: CommandType
    created_at: datetime
    status: CommandStatus = CommandStatus.PENDING
    payload: dict[str, Any] = Field(default_factory=dict)
    reason: str | None = None

    @field_validator("command_id")
    @classmethod
    def validate_command_id(cls, value: CommandId) -> CommandId:
        return _validate_command_id(value)

    @field_validator("target_id")
    @classmethod
    def validate_target_id(cls, value: str) -> str:
        if not value or not value.strip():
            raise ValueError("target_id must not be empty")
        return value

    @field_validator("command_type")
    @classmethod
    def validate_command_type(cls, value: CommandType) -> CommandType:
        if value.value not in SERVER_NODE_COMMAND_TYPES:
            raise ValueError(f"Unsupported command type: {value.value}")
        return value

    @field_validator("reason")
    @classmethod
    def validate_reason(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("reason must not be blank when supplied")
        return value

    @model_validator(mode="after")
    def termination_reason_is_scoped(self) -> "CommandRequest":
        if self.reason is not None and self.command_type != CommandType.TERMINATE_SESSION:
            raise ValueError("reason is only valid for terminate_session commands")
        if self.command_type == CommandType.UPDATE_COMPANY:
            try:
                self.payload = parse_update_company_payload(self.payload).model_dump()
            except (TypeError, ValueError) as exc:
                raise ValueError(f"Invalid update_company payload: {exc}") from exc
        return self


class CommandResult(ProtocolEnvelope):
    """Terminal result correlated to the original command and its target."""

    command_id: CommandId
    target_id: str
    command_type: CommandType
    created_at: datetime
    status: CommandStatus
    result: str | dict[str, Any] | None = None
    error: str | None = None
    completed_at: datetime | None = None

    @field_validator("command_id")
    @classmethod
    def validate_command_id(cls, value: CommandId) -> CommandId:
        return _validate_command_id(value)

    @field_validator("target_id")
    @classmethod
    def validate_target_id(cls, value: str) -> str:
        if not value or not value.strip():
            raise ValueError("target_id must not be empty")
        return value

    @field_validator("status")
    @classmethod
    def validate_terminal_status(cls, value: CommandStatus) -> CommandStatus:
        if value not in {CommandStatus.COMPLETED, CommandStatus.FAILED}:
            raise ValueError("CommandResult status must be completed or failed")
        return value

    def correlates_to(self, request: CommandRequest) -> bool:
        """Return whether this result belongs to the same command and target."""
        return (
            self.command_id == request.command_id
            and self.target_id == request.target_id
            and self.command_type == request.command_type
            and self.created_at == request.created_at
        )

