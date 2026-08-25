from __future__ import annotations

from typing import Any

from aios_core.agent import MAIN_TOOLS
from aios_core.deploy import agent_tools
from aios_core.deploy.cloud_client import CloudDeployError


_AGGREGATE_TOOLS = {
    "deploy_app",
    "get_app_deployment",
    "resume_app_deployment",
    "retry_app_deployment",
    "rollback_app_deployment",
}
_LEGACY_MUTATION_TOOLS = {
    "create_app_artifact",
    "prepare_app_route",
    "deploy_app_artifact",
    "activate_app_route",
    "rollback_app_artifact",
}


def _read_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "contract_version": 1,
        "ok": True,
        "deployment_id": "dep_aggregate123",
        "app_id": "app_cloud123",
        "release_id": "art_release123",
        "source_commit": "a" * 40,
        "status": "running",
        "stage": "server_deploy",
        "components": {
            "database": "completed",
            "server": "running",
            "frontend": "pending",
        },
        "canonical_url": None,
        "live": False,
        "effect_state": "partially_effective",
        "live_effects": ["database_schema_expanded"],
        "required_action": None,
        "progress_message": "Deploying server",
        "attempt": 1,
        "next_retry_at": None,
        "recent_events": [],
        "error_code": None,
        "error_message": None,
        "retryable": False,
        "diagnostic_id": "diag-safe",
        "created_at": "2026-08-22T00:00:00Z",
        "updated_at": "2026-08-22T00:01:00Z",
    }
    payload.update(overrides)
    return payload


def _keys(value: Any) -> set[str]:
    if isinstance(value, dict):
        return set(value) | {key for child in value.values() for key in _keys(child)}
    if isinstance(value, list):
        return {key for child in value for key in _keys(child)}
    return set()


def test_main_agent_exposes_only_aggregate_deployment_mutations() -> None:
    names = {tool.__name__ for tool in MAIN_TOOLS}

    assert _AGGREGATE_TOOLS <= names
    assert names.isdisjoint(_LEGACY_MUTATION_TOOLS)


def test_aggregate_read_is_canonical_and_hides_internal_identifiers(monkeypatch) -> None:
    class Cloud:
        def get_aggregate_deployment(self, deployment_id: str) -> dict[str, Any]:
            assert deployment_id == "dep_aggregate123"
            return _read_payload()

    monkeypatch.setattr(agent_tools, "_cloud", Cloud)
    response = agent_tools.get_app_deployment("dep_aggregate123")

    assert response["status"] == "running"
    assert _keys(response).isdisjoint(
        {
            "component_deployment_id",
            "component_deployment_ids",
            "route_id",
            "provider_resource_id",
            "provider_operation_id",
            "provider_credentials",
            "secret_value",
        }
    )


def test_legacy_pipeline_is_readable_through_the_canonical_tool(monkeypatch) -> None:
    class Cloud:
        def get_deployment_pipeline(self, pipeline_id: str) -> dict[str, Any]:
            assert pipeline_id == "pip_legacy123"
            return {
                "id": pipeline_id,
                "app_id": "app_cloud123",
                "artifact_id": "art_release123",
                "source_commit": "legacy-unknown",
                "status": "running",
                "requested_components": ["database", "server"],
                "deployments": [
                    {"component": "database", "status": "active"},
                    {"component": "server", "status": "building"},
                ],
                "created_at": "2026-08-22T00:00:00Z",
                "updated_at": "2026-08-22T00:01:00Z",
            }

    monkeypatch.setattr(agent_tools, "_cloud", Cloud)
    response = agent_tools.get_app_deployment("pip_legacy123")

    assert response["deployment_id"] == "pip_legacy123"
    assert response["components"] == {
        "database": "completed",
        "server": "running",
        "frontend": "absent",
    }
    assert response["status"] == "running"


def test_aggregate_mutations_forward_only_the_aggregate_id(monkeypatch) -> None:
    calls: list[tuple[str, str]] = []

    class Cloud:
        def _accepted(self, operation: str, deployment_id: str) -> dict[str, Any]:
            calls.append((operation, deployment_id))
            return {
                "contract_version": 1,
                "ok": True,
                "deployment_id": "dep_next123",
                "status": "queued",
            }

        def resume_aggregate_deployment(self, deployment_id: str) -> dict[str, Any]:
            return self._accepted("resume", deployment_id)

        def retry_aggregate_deployment(self, deployment_id: str) -> dict[str, Any]:
            return self._accepted("retry", deployment_id)

        def rollback_aggregate_deployment(self, deployment_id: str) -> dict[str, Any]:
            return self._accepted("rollback", deployment_id)

    monkeypatch.setattr(agent_tools, "_cloud", Cloud)

    assert agent_tools.resume_app_deployment("dep_aggregate123")["ok"] is True
    assert agent_tools.retry_app_deployment("dep_aggregate123")["ok"] is True
    assert agent_tools.rollback_app_deployment("dep_aggregate123")["ok"] is True
    assert calls == [
        ("resume", "dep_aggregate123"),
        ("retry", "dep_aggregate123"),
        ("rollback", "dep_aggregate123"),
    ]


def test_invalid_or_cloud_rejected_aggregate_ids_return_safe_errors(monkeypatch) -> None:
    invalid = agent_tools.get_app_deployment("route_internal")
    assert invalid["status"] == "rejected"
    assert invalid["error_code"] == "validation_failed"
    assert invalid["deployment_id"] is None

    class Cloud:
        def retry_aggregate_deployment(self, deployment_id: str) -> dict[str, Any]:
            raise CloudDeployError(
                "The deployment is not retryable",
                error_code="invalid_retry_state",
                retryable=False,
                deployment_id=deployment_id,
                status="rejected",
                failing_stage="server_deploy",
                diagnostic_id="diag-safe",
            )

    monkeypatch.setattr(agent_tools, "_cloud", Cloud)
    rejected = agent_tools.retry_app_deployment("dep_aggregate123")
    assert rejected == {
        "contract_version": 1,
        "ok": False,
        "status": "rejected",
        "error_code": "invalid_retry_state",
        "error_message": "The deployment is not retryable",
        "retryable": False,
        "deployment_id": "dep_aggregate123",
        "failing_stage": "server_deploy",
        "diagnostic_id": "diag-safe",
    }
