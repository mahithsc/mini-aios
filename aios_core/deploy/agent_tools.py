"""Main-agent tools for app identity, aggregate deploys, and local lifecycle.

Deployed services outlive the Codex session that built them, so the main agent
needs to list / inspect / debug / restart / stop them. Thin wrappers over the
durable ProjectStore + Supervisor. ``_store``/``_sup`` are the injection seams
for tests.

Codex prepares an immutable registered handoff. The aggregate facade validates,
uploads, and submits it without accepting model-supplied source paths,
revisions, component lists, route IDs, or provider targets.
"""

from __future__ import annotations

import hashlib

from ..app_workspaces import (
    AppWorkspaceError,
    create_app_workspace,
    list_app_workspaces,
    resolve_app_workspace,
)
from ..runtime_context import get_current_chat_id
from .aggregate_contract import (
    AggregateDeploymentRead,
    AggregateErrorCode,
    AggregateErrorResponse,
    AggregateDeploymentStage,
    ErrorResponseStatus,
    GetAppDeploymentRequest,
    adapt_legacy_pipeline,
    aggregate_mutation_response_adapter,
)
from .cloud_client import CloudDeployClient, CloudDeployError
from .local_facade import deploy_app_from_handoff
from .store import ProjectStore
from .supervisor import Supervisor
from .worktree_handoff import (
    WorktreeHandoffError,
    WorktreeRegistry,
)


def _store() -> ProjectStore:
    return ProjectStore()


def _sup() -> Supervisor:
    return Supervisor()


def _cloud() -> CloudDeployClient:
    return CloudDeployClient()


def _worktrees() -> WorktreeRegistry:
    return WorktreeRegistry()


def app_create(name: str) -> dict:
    """Reserve a cloud app identity and create its canonical local workspace."""

    normalized_name = name.strip() if isinstance(name, str) else ""
    if not normalized_name:
        return {"status": "error", "error": "name must not be empty"}

    try:
        creation_material = (
            f"{get_current_chat_id()}\0{normalized_name.casefold()}".encode("utf-8")
        )
        idempotency_key = "main-agent-app:" + hashlib.sha256(
            creation_material
        ).hexdigest()
        cloud_app = _cloud().create_app(
            normalized_name,
            idempotency_key=idempotency_key,
        )
        app_id = cloud_app.get("id")
        if not isinstance(app_id, str) or not app_id.startswith("app_"):
            raise CloudDeployError("Cloud returned an invalid app identity")
        workspace = create_app_workspace(
            app_id,
            normalized_name,
            origin_chat_id=get_current_chat_id(),
        )
    except CloudDeployError as exc:
        return {"status": "error", "error": str(exc), "retryable": True}
    except (AppWorkspaceError, OSError) as exc:
        cleanup_error: str | None = None
        try:
            _cloud().delete_app(app_id)
        except CloudDeployError as cleanup_exc:
            cleanup_error = str(cleanup_exc)
        return {
            "status": "error",
            "id": app_id,
            "app_id": app_id,
            "name": normalized_name,
            "workspace_error": str(exc),
            "cloud_cleanup_error": cleanup_error,
            "retryable": cleanup_error is None,
        }
    return {
        "status": "ready",
        "id": app_id,
        "app_id": app_id,
        "cloud_app": cloud_app,
        **workspace,
    }


def app_workspace(app_id: str) -> dict:
    """Resolve or adopt an app's durable local source workspace."""
    try:
        return resolve_app_workspace(
            app_id,
            origin_chat_id=get_current_chat_id(),
        )
    except (AppWorkspaceError, OSError) as exc:
        return {"app_id": app_id, "found": False, "error": str(exc)}


def app_info(app_id: str) -> dict:
    """Get sanitized app metadata without internal deployment/provider IDs."""
    try:
        payload = _cloud().get_app_info(app_id)
    except CloudDeployError as exc:
        return {"error": str(exc)}
    app = payload.get("app") if isinstance(payload.get("app"), dict) else {}
    components = (
        payload.get("components")
        if isinstance(payload.get("components"), dict)
        else {}
    )
    return {
        "app": {
            key: app[key]
            for key in ("id", "name", "status", "created_at", "deleted_at")
            if key in app
        },
        "components": {
            component: {
                key: state[key]
                for key in ("latest_status", "latest_error_code", "updated_at")
                if key in state
            }
            for component in ("database", "server", "frontend")
            if isinstance((state := components.get(component)), dict)
        },
    }


def secrets_list() -> dict:
    """List user secret references and configured metadata, never values."""
    try:
        return _cloud().list_secret_metadata()
    except CloudDeployError as exc:
        return {"error": str(exc)}


def apps_list() -> dict:
    """List every durable local app workspace, including unfinished apps."""
    try:
        return list_app_workspaces()
    except (AppWorkspaceError, OSError) as exc:
        return {"error": str(exc)}


def deploy_app(handoff_id: str) -> dict:
    """Crash-safely turn one exact Codex handoff into one cloud submission."""

    try:
        registry = _worktrees()
        cloud = _cloud()
    except CloudDeployError as exc:
        return {
            "contract_version": 1,
            "ok": False,
            "status": "error",
            "error_code": "retryable_failure",
            "error_message": str(exc),
            "retryable": True,
            "deployment_id": None,
            "failing_stage": "artifact",
            "diagnostic_id": None,
        }
    except (OSError, WorktreeHandoffError) as exc:
        return {
            "contract_version": 1,
            "ok": False,
            "status": "error",
            "error_code": "internal_error",
            "error_message": str(exc),
            "retryable": True,
            "deployment_id": None,
            "failing_stage": "artifact",
            "diagnostic_id": None,
        }
    result = deploy_app_from_handoff(
        handoff_id,
        registry=registry,
        cloud=cloud,
    )
    return result.model_dump(mode="json")


def _aggregate_error(error: Exception, *, deployment_id: str | None = None) -> dict:
    error_code = AggregateErrorCode.INTERNAL_ERROR
    response_status = ErrorResponseStatus.ERROR
    retryable = False
    response_deployment_id = deployment_id
    failing_stage = AggregateDeploymentStage.PREFLIGHT
    diagnostic_id = None
    if isinstance(error, CloudDeployError):
        try:
            error_code = AggregateErrorCode(error.error_code)
        except (TypeError, ValueError):
            error_code = AggregateErrorCode.RETRYABLE_FAILURE
        retryable = error.retryable if error.retryable is not None else True
        response_deployment_id = error.deployment_id or deployment_id
        try:
            response_status = ErrorResponseStatus(error.status)
        except (TypeError, ValueError):
            pass
        try:
            failing_stage = AggregateDeploymentStage(error.failing_stage)
        except (TypeError, ValueError):
            pass
        diagnostic_id = error.diagnostic_id
    return AggregateErrorResponse(
        status=response_status,
        error_code=error_code,
        error_message=str(error),
        retryable=retryable,
        deployment_id=response_deployment_id,
        failing_stage=failing_stage,
        diagnostic_id=diagnostic_id,
    ).model_dump(mode="json")


def _validated_deployment_id(deployment_id: str) -> str | dict:
    try:
        return GetAppDeploymentRequest(deployment_id=deployment_id).deployment_id
    except ValueError as exc:
        return AggregateErrorResponse(
            status=ErrorResponseStatus.REJECTED,
            error_code=AggregateErrorCode.VALIDATION_FAILED,
            error_message=str(exc),
            retryable=False,
            failing_stage=AggregateDeploymentStage.PREFLIGHT,
        ).model_dump(mode="json")


def _aggregate_mutation(operation, *, deployment_id: str) -> dict:
    validated = _validated_deployment_id(deployment_id)
    if isinstance(validated, dict):
        return validated
    try:
        payload = operation(_cloud(), validated)
        parsed = aggregate_mutation_response_adapter.validate_python(payload)
        return parsed.model_dump(mode="json")
    except (CloudDeployError, ValueError) as exc:
        return _aggregate_error(exc, deployment_id=deployment_id)


def get_app_deployment(deployment_id: str) -> dict:
    """Read one aggregate deployment through the canonical model-facing contract."""

    validated = _validated_deployment_id(deployment_id)
    if isinstance(validated, dict):
        return validated
    try:
        cloud = _cloud()
        payload = (
            cloud.get_deployment_pipeline(validated)
            if validated.startswith("pip_")
            else cloud.get_aggregate_deployment(validated)
        )
        if validated.startswith("pip_"):
            return adapt_legacy_pipeline(payload).model_dump(mode="json")
        return AggregateDeploymentRead.model_validate(payload).model_dump(mode="json")
    except (CloudDeployError, ValueError) as exc:
        return _aggregate_error(exc, deployment_id=deployment_id)


def resume_app_deployment(deployment_id: str) -> dict:
    """Resume only a pre-mutation deployment waiting for secret bindings."""

    return _aggregate_mutation(
        lambda cloud, current: cloud.resume_aggregate_deployment(current),
        deployment_id=deployment_id,
    )


def retry_app_deployment(deployment_id: str) -> dict:
    """Retry a failed aggregate deployment after provider reconciliation."""

    return _aggregate_mutation(
        lambda cloud, current: cloud.retry_aggregate_deployment(current),
        deployment_id=deployment_id,
    )


def rollback_app_deployment(deployment_id: str) -> dict:
    """Queue a compatible aggregate rollback to its captured base snapshot."""

    return _aggregate_mutation(
        lambda cloud, current: cloud.rollback_aggregate_deployment(current),
        deployment_id=deployment_id,
    )


def app_deployment_status(app_id: str) -> dict:
    """Return the durable cloud deployment snapshot for an app."""

    try:
        return _cloud().check_app_status(app_id)
    except CloudDeployError as exc:
        return {"status": "error", "app_id": app_id, "error": str(exc)}


def deployment_pipeline_status(pipeline_id: str) -> dict:
    """Return the durable cloud deployment-pipeline snapshot."""

    try:
        return _cloud().get_deployment_pipeline(pipeline_id)
    except CloudDeployError as exc:
        return {"status": "error", "pipeline_id": pipeline_id, "error": str(exc)}


def deployment_status(deployment_id: str) -> dict:
    """Return a durable cloud component-deployment snapshot."""

    try:
        return _cloud().get_deployment(deployment_id)
    except CloudDeployError as exc:
        return {
            "status": "error",
            "deployment_id": deployment_id,
            "error": str(exc),
        }


def deployment_events(deployment_id: str, after: int = -1) -> dict:
    """Return durable cloud deployment events after a cursor."""

    try:
        return _cloud().get_deployment_events(deployment_id, after=int(after))
    except (CloudDeployError, TypeError, ValueError) as exc:
        return {
            "status": "error",
            "deployment_id": deployment_id,
            "after": after,
            "error": str(exc),
        }


def app_route_status(app_id: str, route_id: str) -> dict:
    """Return owner-scoped durable route state from the cloud control plane."""

    try:
        result = _cloud().get_app_route(app_id=app_id, route_id=route_id)
    except CloudDeployError as exc:
        return {
            "status": "error",
            "app_id": app_id,
            "route_id": route_id,
            "error": str(exc),
        }
    return {
        **result,
        "route_id": result.get("id", route_id),
        "status": result.get("state"),
        "stubbed": False,
    }


def app_status(slug: str) -> dict:
    """Get one deployed app's status (stored status, whether it's running, port)."""
    project = _store().get(slug)
    if project is None:
        return {"error": f"unknown app: {slug}"}
    return {
        "slug": slug,
        "status": project.status,
        "running": _sup().is_running(project),
        "port": project.spec.port,
    }


def app_logs(slug: str, tail: int = 100) -> dict:
    """Fetch recent container logs for a deployed app (to debug it)."""
    project = _store().get(slug)
    if project is None:
        return {"error": f"unknown app: {slug}"}
    return {"slug": slug, "logs": _sup().logs(project, tail=int(tail))}


def app_restart(slug: str) -> dict:
    """Restart a deployed app's container."""
    store = _store()
    project = store.get(slug)
    if project is None:
        return {"error": f"unknown app: {slug}"}
    sup = _sup()
    try:
        handle = sup.start(project)
    except Exception as exc:  # noqa: BLE001 - lifecycle tool returns structured errors
        store.set_status(slug, "error")
        return {"error": f"restart failed: {exc}"}
    ok, _ = sup.health(handle["url"])
    store.set_status(slug, "running" if ok else "error")
    return {
        "slug": slug,
        "status": "running" if ok else "error",
        "url": handle["url"],
        "health_ok": ok,
    }


def app_stop(slug: str) -> dict:
    """Stop a deployed app's container (keeps its definition so it can restart)."""
    store = _store()
    project = store.get(slug)
    if project is None:
        return {"error": f"unknown app: {slug}"}
    _sup().stop(project)
    store.set_status(slug, "stopped")
    return {"slug": slug, "status": "stopped"}
