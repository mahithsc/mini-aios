"""Versioned public contract for aggregate app deployments.

Phase 1 defines data shapes and compatibility reads only.  It intentionally does
not submit, coordinate, or mutate a deployment.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    field_validator,
    model_validator,
)

AGGREGATE_CONTRACT_VERSION = 1

_APP_ID = r"^app_[A-Za-z0-9][A-Za-z0-9_-]*$"
_DEPLOYMENT_ID = r"^(?:dep|pip)_[A-Za-z0-9][A-Za-z0-9_-]*$"
_HANDOFF_ID = r"^(?:handoff|wh)_[A-Za-z0-9][A-Za-z0-9_-]*$"
_RELEASE_ID = r"^(?:rel|art)_[A-Za-z0-9][A-Za-z0-9_-]*$"
_SECRET_REF = r"^sec_[A-Za-z0-9][A-Za-z0-9_-]*$"
_ENV_NAME = r"^[A-Za-z_][A-Za-z0-9_]*$"


class _ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AggregateDeploymentStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    ACTION_REQUIRED = "action_required"
    ACTIVE = "active"
    FAILED = "failed"
    SUPERSEDED = "superseded"


class AggregateDeploymentStage(StrEnum):
    ARTIFACT = "artifact"
    PREFLIGHT = "preflight"
    ROUTE = "route"
    DATABASE_EXPAND = "database_expand"
    DATABASE_CONTRACT = "database_contract"
    SERVER_BUILD = "server_build"
    SERVER_DEPLOY = "server_deploy"
    BACKFILL = "backfill"
    FRONTEND = "frontend"
    VERIFICATION = "verification"
    ACTIVATION = "activation"


class ComponentStatus(StrEnum):
    ABSENT = "absent"
    INHERITED = "inherited"
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class EffectState(StrEnum):
    UNCHANGED = "unchanged"
    PARTIALLY_EFFECTIVE = "partially_effective"
    REQUESTED_RELEASE_EFFECTIVE = "requested_release_effective"


class LiveEffect(StrEnum):
    DATABASE_SCHEMA_EXPANDED = "database_schema_expanded"
    DATABASE_CONTRACT_APPLIED = "database_contract_applied"
    BACKEND_ROLLOUT_STARTED = "backend_rollout_started"
    BACKEND_UPDATED = "backend_updated"
    BACKFILL_COMPLETED = "backfill_completed"
    FRONTEND_DEPLOYED = "frontend_deployed"
    PUBLIC_ROUTE_ACTIVATED = "public_route_activated"


class RequiredActionKind(StrEnum):
    MISSING_SECRET = "missing_secret"


class AggregateErrorCode(StrEnum):
    VALIDATION_FAILED = "validation_failed"
    SOURCE_CORRECTION_REQUIRED = "source_correction_required"
    DEPLOYMENT_IN_PROGRESS = "deployment_in_progress"
    DEPLOYMENT_SUPERSEDED = "deployment_superseded"
    INVALID_RESUME_STATE = "invalid_resume_state"
    INVALID_RETRY_STATE = "invalid_retry_state"
    ROLLBACK_NOT_SUPPORTED = "rollback_not_supported"
    RETRYABLE_FAILURE = "retryable_failure"
    INTERNAL_ERROR = "internal_error"


class ErrorResponseStatus(StrEnum):
    REJECTED = "rejected"
    ERROR = "error"


class DeployAppRequest(_ContractModel):
    contract_version: Literal[AGGREGATE_CONTRACT_VERSION] = AGGREGATE_CONTRACT_VERSION
    handoff_id: str = Field(pattern=_HANDOFF_ID)


class GetAppDeploymentRequest(_ContractModel):
    contract_version: Literal[AGGREGATE_CONTRACT_VERSION] = AGGREGATE_CONTRACT_VERSION
    deployment_id: str = Field(pattern=_DEPLOYMENT_ID)


class ResumeAppDeploymentRequest(GetAppDeploymentRequest):
    pass


class RetryAppDeploymentRequest(GetAppDeploymentRequest):
    pass


class RollbackAppDeploymentRequest(GetAppDeploymentRequest):
    pass


class MissingSecretBinding(_ContractModel):
    """Safe metadata identifying a missing secret without carrying its value."""

    label: str = Field(min_length=1, max_length=200)
    component: Literal["server", "frontend"] | None = None
    env: str | None = Field(default=None, pattern=_ENV_NAME)
    secret_ref: str | None = Field(default=None, pattern=_SECRET_REF)


class RequiredAction(_ContractModel):
    kind: Literal[RequiredActionKind.MISSING_SECRET] = RequiredActionKind.MISSING_SECRET
    missing: list[MissingSecretBinding] = Field(min_length=1)
    remediation: str = Field(min_length=1, max_length=2_000)


class ComponentStates(_ContractModel):
    database: ComponentStatus = ComponentStatus.ABSENT
    server: ComponentStatus = ComponentStatus.ABSENT
    frontend: ComponentStatus = ComponentStatus.ABSENT


class AggregateDeploymentEvent(_ContractModel):
    sequence: int = Field(ge=0)
    event_type: str = Field(min_length=1, max_length=100)
    stage: AggregateDeploymentStage | None = None
    message: str | None = Field(default=None, max_length=2_000)
    created_at: str | None = None


class DeploymentAcceptedResponse(_ContractModel):
    contract_version: Literal[AGGREGATE_CONTRACT_VERSION] = AGGREGATE_CONTRACT_VERSION
    ok: Literal[True] = True
    deployment_id: str = Field(pattern=_DEPLOYMENT_ID)
    status: AggregateDeploymentStatus


class AggregateErrorResponse(_ContractModel):
    contract_version: Literal[AGGREGATE_CONTRACT_VERSION] = AGGREGATE_CONTRACT_VERSION
    ok: Literal[False] = False
    status: ErrorResponseStatus
    error_code: AggregateErrorCode
    error_message: str = Field(min_length=1, max_length=4_000)
    retryable: bool
    deployment_id: str | None = Field(default=None, pattern=_DEPLOYMENT_ID)
    failing_stage: AggregateDeploymentStage | None = None
    diagnostic_id: str | None = Field(default=None, max_length=200)


AggregateMutationResponse = Annotated[
    DeploymentAcceptedResponse | AggregateErrorResponse,
    Field(discriminator="ok"),
]
aggregate_mutation_response_adapter = TypeAdapter(AggregateMutationResponse)


class AggregateDeploymentRead(_ContractModel):
    contract_version: Literal[AGGREGATE_CONTRACT_VERSION] = AGGREGATE_CONTRACT_VERSION
    ok: Literal[True] = True
    deployment_id: str = Field(pattern=_DEPLOYMENT_ID)
    app_id: str = Field(pattern=_APP_ID)
    release_id: str = Field(pattern=_RELEASE_ID)
    source_commit: str = Field(min_length=1, max_length=200)
    status: AggregateDeploymentStatus
    stage: AggregateDeploymentStage
    components: ComponentStates
    canonical_url: str | None = None
    live: bool = False
    effect_state: EffectState = EffectState.UNCHANGED
    live_effects: list[LiveEffect] = Field(default_factory=list)
    required_action: RequiredAction | None = None
    progress_message: str | None = Field(default=None, max_length=2_000)
    attempt: int = Field(default=1, ge=1)
    next_retry_at: str | None = None
    recent_events: list[AggregateDeploymentEvent] = Field(default_factory=list)
    error_code: AggregateErrorCode | None = None
    error_message: str | None = Field(default=None, max_length=4_000)
    retryable: bool = False
    diagnostic_id: str | None = Field(default=None, max_length=200)
    created_at: str
    updated_at: str

    @field_validator("canonical_url")
    @classmethod
    def validate_canonical_url(cls, value: str | None) -> str | None:
        if value is not None and not value.startswith(("https://", "http://")):
            raise ValueError("canonical_url must be an absolute HTTP(S) URL")
        return value

    @model_validator(mode="after")
    def validate_state_combination(self) -> AggregateDeploymentRead:
        if self.live and self.canonical_url is None:
            raise ValueError("live deployments require canonical_url")
        if self.status == AggregateDeploymentStatus.ACTION_REQUIRED:
            if self.required_action is None:
                raise ValueError("action_required status requires required_action")
        elif self.required_action is not None:
            raise ValueError("required_action is valid only for action_required")
        if self.status == AggregateDeploymentStatus.FAILED:
            if self.error_code is None or not self.error_message:
                raise ValueError("failed status requires error_code and error_message")
        elif self.error_code is not None or self.error_message is not None:
            raise ValueError("deployment errors are valid only for failed status")
        if self.effect_state == EffectState.UNCHANGED and self.live_effects:
            raise ValueError("unchanged effect_state cannot contain live_effects")
        if self.status == AggregateDeploymentStatus.ACTIVE:
            unfinished = {
                ComponentStatus.PENDING,
                ComponentStatus.RUNNING,
                ComponentStatus.FAILED,
            }
            if any(
                component in unfinished
                for component in (
                    self.components.database,
                    self.components.server,
                    self.components.frontend,
                )
            ):
                raise ValueError("active deployment cannot have unfinished components")
            if self.effect_state != EffectState.REQUESTED_RELEASE_EFFECTIVE:
                raise ValueError(
                    "active deployment requires requested_release_effective"
                )
        return self


_LEGACY_AGGREGATE_STATUS = {
    "queued": AggregateDeploymentStatus.QUEUED,
    "pending": AggregateDeploymentStatus.QUEUED,
    "building": AggregateDeploymentStatus.RUNNING,
    "deploying": AggregateDeploymentStatus.RUNNING,
    "in_process": AggregateDeploymentStatus.RUNNING,
    "running": AggregateDeploymentStatus.RUNNING,
    "action_required": AggregateDeploymentStatus.ACTION_REQUIRED,
    "active": AggregateDeploymentStatus.ACTIVE,
    "completed": AggregateDeploymentStatus.ACTIVE,
    "failed": AggregateDeploymentStatus.FAILED,
    "error": AggregateDeploymentStatus.FAILED,
    "cancelled": AggregateDeploymentStatus.FAILED,
    "superseded": AggregateDeploymentStatus.SUPERSEDED,
}

_LEGACY_COMPONENT_STATUS = {
    "queued": ComponentStatus.PENDING,
    "pending": ComponentStatus.PENDING,
    "blocked": ComponentStatus.PENDING,
    "action_required": ComponentStatus.PENDING,
    "building": ComponentStatus.RUNNING,
    "deploying": ComponentStatus.RUNNING,
    "in_process": ComponentStatus.RUNNING,
    "running": ComponentStatus.RUNNING,
    "active": ComponentStatus.COMPLETED,
    "completed": ComponentStatus.COMPLETED,
    "failed": ComponentStatus.FAILED,
    "error": ComponentStatus.FAILED,
    "cancelled": ComponentStatus.FAILED,
}

_COMPONENT_STAGE = {
    "database": AggregateDeploymentStage.DATABASE_EXPAND,
    "server": AggregateDeploymentStage.SERVER_DEPLOY,
    "frontend": AggregateDeploymentStage.FRONTEND,
}


def adapt_legacy_pipeline(
    payload: Mapping[str, Any],
    *,
    expected_app_id: str | None = None,
) -> AggregateDeploymentRead:
    """Translate a current component pipeline snapshot into contract version 1.

    The adapter is deliberately read-only.  It permits rollout of the aggregate
    API without rewriting existing in-flight component records.
    """

    app_id = _required_string(payload, "app_id")
    if expected_app_id is not None and app_id != expected_app_id:
        raise ValueError("Legacy deployment belongs to a different app")
    deployment_id = _required_string(payload, "id")
    raw_status = str(payload.get("status", "")).lower()
    try:
        status = _LEGACY_AGGREGATE_STATUS[raw_status]
    except KeyError as exc:
        raise ValueError(f"Unknown legacy deployment status: {raw_status!r}") from exc

    requested = payload.get("requested_components", [])
    if not isinstance(requested, list) or any(
        component not in {"database", "server", "frontend"} for component in requested
    ):
        raise ValueError("Legacy requested_components are invalid")
    requested_components = list(dict.fromkeys(requested))
    component_values: dict[str, ComponentStatus] = {
        component: (
            ComponentStatus.PENDING
            if component in requested_components
            else ComponentStatus.ABSENT
        )
        for component in ("database", "server", "frontend")
    }

    deployments = payload.get("deployments", [])
    if not isinstance(deployments, list):
        raise ValueError("Legacy deployments must be a list")
    for item in deployments:
        if not isinstance(item, Mapping):
            raise ValueError("Legacy component deployment must be an object")
        component = item.get("component")
        if component not in component_values or component not in requested_components:
            raise ValueError("Legacy component deployment is not part of the pipeline")
        item_status = str(item.get("status", "")).lower()
        try:
            component_status = _LEGACY_COMPONENT_STATUS[item_status]
        except KeyError as exc:
            raise ValueError(
                f"Unknown legacy component status: {item_status!r}"
            ) from exc
        component_values[component] = component_status

    active_component = _active_legacy_component(requested_components, component_values)
    stage = _legacy_stage(status, active_component, requested_components)
    live_effects = _legacy_live_effects(payload.get("live_effects", []))
    effect_state = _legacy_effect_state(payload, status, live_effects)
    required_action = _legacy_required_action(payload, status)
    error_code, error_message = _legacy_error(payload, status)
    canonical_url = payload.get("canonical_url") or payload.get("url")
    if canonical_url is not None and not isinstance(canonical_url, str):
        raise ValueError("Legacy canonical URL must be a string")

    release_id = payload.get("release_id") or payload.get("artifact_id")
    if not isinstance(release_id, str):
        raise ValueError("Legacy deployment has no release or artifact identity")
    source_commit = payload.get("source_commit") or "legacy-unknown"
    if not isinstance(source_commit, str):
        raise ValueError("Legacy source_commit must be a string")

    return AggregateDeploymentRead(
        deployment_id=deployment_id,
        app_id=app_id,
        release_id=release_id,
        source_commit=source_commit,
        status=status,
        stage=stage,
        components=ComponentStates(**component_values),
        canonical_url=canonical_url,
        live=bool(payload.get("live", False)),
        effect_state=effect_state,
        live_effects=live_effects,
        required_action=required_action,
        progress_message=_optional_string(payload, "progress_message"),
        attempt=int(payload.get("attempt", 1)),
        next_retry_at=_optional_string(payload, "next_retry_at"),
        recent_events=_legacy_events(payload.get("recent_events", [])),
        error_code=error_code,
        error_message=error_message,
        retryable=bool(payload.get("retryable", False)),
        diagnostic_id=_optional_string(payload, "diagnostic_id"),
        created_at=str(payload.get("created_at", "legacy-unknown")),
        updated_at=str(payload.get("updated_at", "legacy-unknown")),
    )


def _required_string(payload: Mapping[str, Any], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(f"Legacy deployment has no valid {key}")
    return value


def _optional_string(payload: Mapping[str, Any], key: str) -> str | None:
    value = payload.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"Legacy {key} must be a string")
    return value


def _legacy_stage(
    status: AggregateDeploymentStatus,
    active_component: str | None,
    requested_components: list[str],
) -> AggregateDeploymentStage:
    if status == AggregateDeploymentStatus.QUEUED:
        return AggregateDeploymentStage.ARTIFACT
    if status == AggregateDeploymentStatus.ACTION_REQUIRED:
        return AggregateDeploymentStage.PREFLIGHT
    if status == AggregateDeploymentStatus.ACTIVE:
        return AggregateDeploymentStage.ACTIVATION
    if active_component is not None:
        return _COMPONENT_STAGE[active_component]
    if requested_components:
        return _COMPONENT_STAGE[requested_components[0]]
    return AggregateDeploymentStage.PREFLIGHT


def _active_legacy_component(
    requested_components: list[str],
    component_values: Mapping[str, ComponentStatus],
) -> str | None:
    for desired in (
        ComponentStatus.FAILED,
        ComponentStatus.RUNNING,
        ComponentStatus.PENDING,
    ):
        for component in requested_components:
            if component_values[component] == desired:
                return component
    return None


def _legacy_live_effects(value: Any) -> list[LiveEffect]:
    if not isinstance(value, list):
        raise ValueError("Legacy live_effects must be a list")
    try:
        return [LiveEffect(item) for item in value]
    except (TypeError, ValueError) as exc:
        raise ValueError("Legacy deployment contains an unknown live effect") from exc


def _legacy_effect_state(
    payload: Mapping[str, Any],
    status: AggregateDeploymentStatus,
    live_effects: list[LiveEffect],
) -> EffectState:
    raw = payload.get("effect_state")
    if raw is not None:
        return EffectState(str(raw))
    if status == AggregateDeploymentStatus.ACTIVE:
        return EffectState.REQUESTED_RELEASE_EFFECTIVE
    if live_effects:
        return EffectState.PARTIALLY_EFFECTIVE
    return EffectState.UNCHANGED


def _legacy_required_action(
    payload: Mapping[str, Any],
    status: AggregateDeploymentStatus,
) -> RequiredAction | None:
    if status != AggregateDeploymentStatus.ACTION_REQUIRED:
        return None
    raw = payload.get("required_action")
    if isinstance(raw, Mapping):
        return RequiredAction.model_validate(raw)
    return RequiredAction(
        missing=[
            MissingSecretBinding(
                label="Legacy deployment requires secret configuration"
            )
        ],
        remediation="Configure the missing secret binding, then resume.",
    )


def _legacy_error(
    payload: Mapping[str, Any],
    status: AggregateDeploymentStatus,
) -> tuple[AggregateErrorCode | None, str | None]:
    if status != AggregateDeploymentStatus.FAILED:
        return None, None
    raw_code = payload.get("error_code")
    try:
        code = (
            AggregateErrorCode(str(raw_code))
            if raw_code is not None
            else AggregateErrorCode.INTERNAL_ERROR
        )
    except ValueError:
        code = AggregateErrorCode.INTERNAL_ERROR
    message = payload.get("error_message") or payload.get("error")
    if not isinstance(message, str) or not message:
        message = "Legacy deployment failed"
    return code, message


def _legacy_events(value: Any) -> list[AggregateDeploymentEvent]:
    if not isinstance(value, list):
        raise ValueError("Legacy recent_events must be a list")
    events: list[AggregateDeploymentEvent] = []
    for index, raw in enumerate(value):
        if not isinstance(raw, Mapping):
            raise ValueError("Legacy deployment event must be an object")
        event_type = raw.get("event_type") or raw.get("type") or "legacy_event"
        stage = raw.get("stage")
        events.append(
            AggregateDeploymentEvent(
                sequence=int(raw.get("sequence", index)),
                event_type=str(event_type),
                stage=(AggregateDeploymentStage(str(stage)) if stage else None),
                message=(str(raw["message"]) if raw.get("message") else None),
                created_at=(str(raw["created_at"]) if raw.get("created_at") else None),
            )
        )
    return events


def aggregate_contract_json_schemas() -> dict[str, dict[str, Any]]:
    """Return JSON schemas from the canonical models for documentation checks."""

    return {
        "deploy_app_request": DeployAppRequest.model_json_schema(),
        "get_app_deployment_request": GetAppDeploymentRequest.model_json_schema(),
        "resume_app_deployment_request": ResumeAppDeploymentRequest.model_json_schema(),
        "retry_app_deployment_request": RetryAppDeploymentRequest.model_json_schema(),
        "rollback_app_deployment_request": RollbackAppDeploymentRequest.model_json_schema(),
        "mutation_response": aggregate_mutation_response_adapter.json_schema(),
        "deployment_read": AggregateDeploymentRead.model_json_schema(),
    }
