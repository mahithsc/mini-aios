from __future__ import annotations

import pytest
from pydantic import ValidationError

from aios_core.deploy.aggregate_contract import (
    AGGREGATE_CONTRACT_VERSION,
    AggregateDeploymentRead,
    AggregateDeploymentStage,
    AggregateDeploymentStatus,
    AggregateErrorCode,
    ComponentStates,
    ComponentStatus,
    DeployAppRequest,
    EffectState,
    GetAppDeploymentRequest,
    LiveEffect,
    RequiredAction,
    RetryAppDeploymentRequest,
    RollbackAppDeploymentRequest,
    aggregate_contract_json_schemas,
    aggregate_mutation_response_adapter,
    adapt_legacy_pipeline,
)


def _read_payload(**overrides):
    payload = {
        "deployment_id": "dep_contract123",
        "app_id": "app_contract123",
        "release_id": "rel_contract123",
        "source_commit": "a" * 40,
        "status": "running",
        "stage": "server_deploy",
        "components": {
            "database": "completed",
            "server": "running",
            "frontend": "pending",
        },
        "canonical_url": "https://example.trywink.io",
        "live": True,
        "effect_state": "partially_effective",
        "live_effects": ["database_schema_expanded"],
        "required_action": None,
        "progress_message": "Updating the server",
        "attempt": 1,
        "next_retry_at": None,
        "recent_events": [],
        "error_code": None,
        "error_message": None,
        "retryable": False,
        "diagnostic_id": None,
        "created_at": "2026-08-21T00:00:00Z",
        "updated_at": "2026-08-21T00:01:00Z",
    }
    payload.update(overrides)
    return payload


def test_contract_exposes_every_documented_state() -> None:
    assert AGGREGATE_CONTRACT_VERSION == 1
    assert {value.value for value in AggregateDeploymentStatus} == {
        "queued",
        "running",
        "action_required",
        "active",
        "failed",
        "superseded",
    }
    assert {value.value for value in AggregateDeploymentStage} == {
        "artifact",
        "preflight",
        "route",
        "database_expand",
        "database_contract",
        "server_build",
        "server_deploy",
        "backfill",
        "frontend",
        "verification",
        "activation",
    }
    assert {value.value for value in ComponentStatus} == {
        "absent",
        "inherited",
        "pending",
        "running",
        "completed",
        "failed",
    }
    assert {value.value for value in EffectState} == {
        "unchanged",
        "partially_effective",
        "requested_release_effective",
    }
    assert {value.value for value in LiveEffect} == {
        "database_schema_expanded",
        "database_contract_applied",
        "backend_rollout_started",
        "backend_updated",
        "backfill_completed",
        "frontend_deployed",
        "public_route_activated",
    }
    assert {value.value for value in AggregateErrorCode} == {
        "validation_failed",
        "source_correction_required",
        "deployment_in_progress",
        "deployment_superseded",
        "invalid_resume_state",
        "invalid_retry_state",
        "rollback_not_supported",
        "retryable_failure",
        "internal_error",
    }


@pytest.mark.parametrize(
    ("status", "overrides"),
    [
        (
            "queued",
            {
                "stage": "artifact",
                "live": False,
                "canonical_url": None,
                "effect_state": "unchanged",
                "live_effects": [],
                "components": {
                    "database": "pending",
                    "server": "pending",
                    "frontend": "pending",
                },
            },
        ),
        ("running", {}),
        (
            "action_required",
            {
                "stage": "preflight",
                "effect_state": "unchanged",
                "live_effects": [],
                "required_action": {
                    "kind": "missing_secret",
                    "missing": [{"label": "API key", "env": "API_KEY"}],
                    "remediation": "Configure the binding and resume.",
                },
            },
        ),
        (
            "active",
            {
                "stage": "activation",
                "effect_state": "requested_release_effective",
                "components": {
                    "database": "completed",
                    "server": "completed",
                    "frontend": "completed",
                },
            },
        ),
        (
            "failed",
            {
                "components": {
                    "database": "completed",
                    "server": "failed",
                    "frontend": "pending",
                },
                "error_code": "retryable_failure",
                "error_message": "Provider timed out",
                "retryable": True,
            },
        ),
        (
            "superseded",
            {
                "stage": "preflight",
                "effect_state": "unchanged",
                "live_effects": [],
            },
        ),
    ],
)
def test_every_aggregate_status_has_a_valid_roundtrip(status, overrides) -> None:
    deployment = AggregateDeploymentRead.model_validate(
        _read_payload(status=status, **overrides)
    )

    restored = AggregateDeploymentRead.model_validate_json(deployment.model_dump_json())
    assert restored == deployment
    assert restored.status.value == status


def test_tool_requests_are_versioned_and_reject_mixed_ids() -> None:
    assert DeployAppRequest(handoff_id="handoff_abc123").contract_version == 1
    assert DeployAppRequest(handoff_id="wh_1234567890abcdef").handoff_id == (
        "wh_1234567890abcdef"
    )
    assert GetAppDeploymentRequest(deployment_id="dep_abc123").contract_version == 1
    assert RetryAppDeploymentRequest(deployment_id="pip_abc123").deployment_id == (
        "pip_abc123"
    )
    assert (
        RollbackAppDeploymentRequest(deployment_id="dep_rollback123").deployment_id
        == "dep_rollback123"
    )

    with pytest.raises(ValidationError):
        DeployAppRequest(contract_version=2, handoff_id="handoff_abc123")
    with pytest.raises(ValidationError):
        DeployAppRequest(handoff_id="dep_abc123")
    with pytest.raises(ValidationError):
        GetAppDeploymentRequest(deployment_id="app_abc123")


def test_mutation_response_is_discriminated_by_ok() -> None:
    accepted = aggregate_mutation_response_adapter.validate_python(
        {
            "ok": True,
            "deployment_id": "dep_abc123",
            "status": "queued",
        }
    )
    rejected = aggregate_mutation_response_adapter.validate_python(
        {
            "ok": False,
            "status": "rejected",
            "error_code": "validation_failed",
            "error_message": "Manifest is invalid",
            "retryable": False,
            "deployment_id": None,
            "failing_stage": "artifact",
            "diagnostic_id": None,
        }
    )

    assert accepted.ok is True
    assert rejected.ok is False
    assert rejected.error_code == AggregateErrorCode.VALIDATION_FAILED
    with pytest.raises(ValidationError):
        aggregate_mutation_response_adapter.validate_python(
            {
                "ok": True,
                "deployment_id": "dep_abc123",
                "status": "queued",
                "error_message": "cannot coexist with success",
            }
        )


def test_required_action_allows_only_missing_secret_metadata() -> None:
    action = RequiredAction.model_validate(
        {
            "kind": "missing_secret",
            "missing": [
                {
                    "label": "OpenAI API key",
                    "component": "server",
                    "env": "OPENAI_API_KEY",
                    "secret_ref": "sec_primary",
                }
            ],
            "remediation": "Configure the binding and resume.",
        }
    )
    assert action.missing[0].secret_ref == "sec_primary"

    with pytest.raises(ValidationError):
        RequiredAction.model_validate(
            {
                "kind": "missing_secret",
                "missing": [
                    {
                        "label": "OpenAI API key",
                        "env": "OPENAI_API_KEY",
                        "secret_ref": "sec_primary",
                        "secret_value": "must-never-appear",
                    }
                ],
                "remediation": "Configure the binding and resume.",
            }
        )
    with pytest.raises(ValidationError):
        RequiredAction.model_validate(
            {
                "kind": "confirmation",
                "missing": [{"label": "Approval"}],
                "remediation": "Approve this migration.",
            }
        )


@pytest.mark.parametrize(
    "overrides",
    [
        {"live": True, "canonical_url": None},
        {"status": "action_required", "required_action": None},
        {
            "status": "running",
            "required_action": {
                "kind": "missing_secret",
                "missing": [{"label": "API key"}],
                "remediation": "Configure it.",
            },
        },
        {"status": "failed", "error_code": None, "error_message": None},
        {
            "status": "running",
            "error_code": "internal_error",
            "error_message": "Unexpected",
        },
        {"effect_state": "unchanged", "live_effects": ["backend_updated"]},
        {
            "status": "active",
            "effect_state": "requested_release_effective",
            "components": {
                "database": "completed",
                "server": "running",
                "frontend": "completed",
            },
        },
    ],
)
def test_deployment_read_rejects_invalid_state_combinations(overrides) -> None:
    with pytest.raises(ValidationError):
        AggregateDeploymentRead.model_validate(_read_payload(**overrides))


def test_active_database_only_read_is_valid_without_public_url() -> None:
    deployment = AggregateDeploymentRead.model_validate(
        _read_payload(
            status="active",
            stage="activation",
            components={
                "database": "completed",
                "server": "absent",
                "frontend": "absent",
            },
            canonical_url=None,
            live=False,
            effect_state="requested_release_effective",
            live_effects=["database_contract_applied"],
            progress_message=None,
        )
    )

    assert deployment.status == AggregateDeploymentStatus.ACTIVE
    assert deployment.live_effects == [LiveEffect.DATABASE_CONTRACT_APPLIED]


def test_legacy_pipeline_adapter_preserves_in_flight_state() -> None:
    deployment = adapt_legacy_pipeline(
        {
            "id": "pip_legacy123",
            "app_id": "app_legacy123",
            "artifact_id": "art_legacy123",
            "requested_components": ["database", "server", "frontend"],
            "status": "running",
            "deployments": [
                {"component": "database", "status": "active"},
                {"component": "server", "status": "building"},
                {"component": "frontend", "status": "blocked"},
            ],
            "live": False,
            "live_effects": ["database_schema_expanded"],
            "created_at": 1,
            "updated_at": 2,
        },
        expected_app_id="app_legacy123",
    )

    assert deployment.status == AggregateDeploymentStatus.RUNNING
    assert deployment.stage == AggregateDeploymentStage.SERVER_DEPLOY
    assert deployment.components == ComponentStates(
        database="completed",
        server="running",
        frontend="pending",
    )
    assert deployment.effect_state == EffectState.PARTIALLY_EFFECTIVE
    assert deployment.source_commit == "legacy-unknown"


def test_legacy_action_required_remains_readable_without_approval_receipt() -> None:
    deployment = adapt_legacy_pipeline(
        {
            "id": "pip_legacysecret",
            "app_id": "app_legacysecret",
            "artifact_id": "art_legacysecret",
            "requested_components": ["server"],
            "status": "action_required",
            "deployments": [],
            "created_at": 1,
            "updated_at": 2,
        }
    )

    assert deployment.required_action is not None
    assert deployment.required_action.kind == "missing_secret"
    serialized = deployment.model_dump_json()
    assert "approval" not in serialized
    assert "secret_value" not in serialized


def test_legacy_adapter_rejects_cross_app_and_unknown_states() -> None:
    payload = {
        "id": "pip_legacy123",
        "app_id": "app_legacy123",
        "artifact_id": "art_legacy123",
        "requested_components": ["server"],
        "status": "running",
        "deployments": [],
        "created_at": 1,
        "updated_at": 2,
    }
    with pytest.raises(ValueError, match="different app"):
        adapt_legacy_pipeline(payload, expected_app_id="app_other123")
    with pytest.raises(ValueError, match="Unknown legacy deployment status"):
        adapt_legacy_pipeline({**payload, "status": "mystery"})


def test_legacy_adapter_maps_unknown_failure_code_without_losing_readability() -> None:
    deployment = adapt_legacy_pipeline(
        {
            "id": "pip_legacyfailure",
            "app_id": "app_legacyfailure",
            "artifact_id": "art_legacyfailure",
            "requested_components": ["server"],
            "status": "failed",
            "deployments": [{"component": "server", "status": "failed"}],
            "error_code": "old_provider_specific_code",
            "error": "The legacy provider operation failed",
            "created_at": 1,
            "updated_at": 2,
        }
    )

    assert deployment.error_code == AggregateErrorCode.INTERNAL_ERROR
    assert deployment.error_message == "The legacy provider operation failed"


def test_contract_json_schemas_are_generated_from_canonical_models() -> None:
    schemas = aggregate_contract_json_schemas()

    assert set(schemas) == {
        "deploy_app_request",
        "get_app_deployment_request",
        "resume_app_deployment_request",
        "retry_app_deployment_request",
        "rollback_app_deployment_request",
        "mutation_response",
        "deployment_read",
    }
    assert schemas["deployment_read"]["title"] == "AggregateDeploymentRead"
    assert schemas["deploy_app_request"]["properties"]["contract_version"]["const"] == 1
