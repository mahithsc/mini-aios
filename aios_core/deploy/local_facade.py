"""Crash-safe device facade for one committed app handoff.

The cloud still owns deployment sequencing.  This module owns the smaller but
important local transaction: turn one immutable Codex handoff into one uploaded
release and submit it once, even when the process dies between those actions.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import stat
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from ..app_git import AppGitError, resolve_commit, resolve_tree
from .aggregate_contract import (
    AggregateDeploymentStage,
    AggregateDeploymentStatus,
    AggregateErrorCode,
    AggregateErrorResponse,
    DeploymentAcceptedResponse,
    ErrorResponseStatus,
)
from .archive import create_git_artifact_archive
from .cloud_client import CloudDeployClient, CloudDeployError, DeploymentComponent
from .handoff_artifacts import (
    ArtifactHandoffReceipt,
    persist_artifact_handoff_receipt,
)
from .manifest import ManifestValidationError
from .worktree_handoff import (
    WorktreeHandoffError,
    WorktreeRecord,
    WorktreeRegistry,
    WorktreeStatus,
)

_MAX_OPERATION_BYTES = 1024 * 1024
_ARTIFACT_ID = re.compile(r"^art_[A-Za-z0-9]+$")
_DEPLOYMENT_ID = re.compile(r"^(?:dep|pip)_[A-Za-z0-9][A-Za-z0-9_-]*$")


class LocalDeploymentOperation(BaseModel):
    """Secret-free durable journal for the local half of a deployment."""

    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    operation_id: str = Field(pattern=r"^lop_[a-f0-9]{32}$")
    target: Literal["live"] = "live"
    handoff_id: str
    worktree_id: str
    owner_job_id: str
    app_id: str
    repository: str
    source_commit: str
    source_tree: str
    provenance_commit: str | None = None
    lifecycle_owner: str
    idempotency_key: str
    created_at: str
    updated_at: str
    verified_at: str
    claimed_at: str | None = None
    sealed_at: str | None = None
    artifact_registered_at: str | None = None
    artifact_uploaded_at: str | None = None
    release_receipt_at: str | None = None
    cleanup_at: str | None = None
    aggregate_accepted_at: str | None = None
    deployment_receipt_at: str | None = None
    artifact_id: str | None = None
    inventory_sha256: str | None = None
    archive_sha256: str | None = None
    manifest_sha256: str | None = None
    archive_size: int | None = None
    file_count: int | None = None
    total_bytes: int | None = None
    components: list[DeploymentComponent] = Field(default_factory=list)
    deployment_id: str | None = None
    deployment_status: AggregateDeploymentStatus | None = None


FaultHook = Callable[[str, LocalDeploymentOperation], None]


class _StagedCloudError(CloudDeployError):
    def __init__(
        self, error: CloudDeployError, stage: AggregateDeploymentStage
    ) -> None:
        super().__init__(
            str(error),
            error_code=error.error_code,
            retryable=error.retryable,
            deployment_id=error.deployment_id,
        )
        self.stage = stage


class LocalDeploymentStore:
    """Atomic, process-locked storage for aggregate deployment operations."""

    def __init__(
        self,
        registry: WorktreeRegistry,
        root: str | Path | None = None,
    ) -> None:
        expected_parent = registry.root.parent.resolve()
        self.root = (
            Path(root).resolve()
            if root is not None
            else (expected_parent / "aggregate-deployments").resolve()
        )
        if self.root.parent != expected_parent:
            raise WorktreeHandoffError("Deployment operation store escaped its root")
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.root.is_symlink() or not self.root.is_dir():
            raise WorktreeHandoffError(
                "Deployment operation store must be a regular directory"
            )

    @contextmanager
    def locked(self, operation_id: str) -> Iterator[None]:
        lock_path = self.root / f".{operation_id}.lock"
        with lock_path.open("a+") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def load(self, operation_id: str) -> LocalDeploymentOperation | None:
        path = self._path(operation_id)
        flags = os.O_RDONLY
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        try:
            descriptor = os.open(path, flags)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise WorktreeHandoffError(
                f"Could not open deployment operation {operation_id}: {exc}"
            ) from exc
        try:
            metadata = os.fstat(descriptor)
            if not stat.S_ISREG(metadata.st_mode):
                raise WorktreeHandoffError(
                    "Deployment operation must be a regular file"
                )
            if metadata.st_size <= 0 or metadata.st_size > _MAX_OPERATION_BYTES:
                raise WorktreeHandoffError("Deployment operation has an invalid size")
            with os.fdopen(descriptor, "r", encoding="utf-8") as handle:
                descriptor = -1
                payload = handle.read(_MAX_OPERATION_BYTES + 1)
        except (OSError, UnicodeError) as exc:
            raise WorktreeHandoffError(
                f"Could not read deployment operation {operation_id}: {exc}"
            ) from exc
        finally:
            if descriptor >= 0:
                os.close(descriptor)
        try:
            operation = LocalDeploymentOperation.model_validate_json(payload)
        except ValueError as exc:
            raise WorktreeHandoffError(
                f"Invalid deployment operation {operation_id}: {exc}"
            ) from exc
        if operation.operation_id != operation_id:
            raise WorktreeHandoffError("Deployment operation identity mismatch")
        return operation

    def save(self, operation: LocalDeploymentOperation) -> None:
        operation.updated_at = _now()
        path = self._path(operation.operation_id)
        temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(operation.model_dump_json(indent=2))
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
            os.chmod(path, 0o600)
            directory_descriptor = os.open(self.root, os.O_RDONLY)
            try:
                os.fsync(directory_descriptor)
            finally:
                os.close(directory_descriptor)
        finally:
            temporary.unlink(missing_ok=True)

    def _path(self, operation_id: str) -> Path:
        if not re.fullmatch(r"lop_[a-f0-9]{32}", operation_id):
            raise WorktreeHandoffError("Invalid deployment operation ID")
        return self.root / f"{operation_id}.json"


def deploy_app_from_handoff(
    handoff_id: str,
    *,
    registry: WorktreeRegistry,
    cloud: CloudDeployClient,
    store: LocalDeploymentStore | None = None,
    fault_hook: FaultHook | None = None,
) -> DeploymentAcceptedResponse | AggregateErrorResponse:
    """Upload and submit one handoff, replaying all durable local boundaries."""

    operations = store or LocalDeploymentStore(registry)
    try:
        record = registry.get_handoff(handoff_id)
        operation_id = _operation_id(record)
        with operations.locked(operation_id):
            return _deploy_locked(
                handoff_id,
                registry=registry,
                cloud=cloud,
                store=operations,
                fault_hook=fault_hook,
            )
    except (ManifestValidationError, AppGitError) as exc:
        return _error(
            exc,
            code=AggregateErrorCode.SOURCE_CORRECTION_REQUIRED,
            retryable=False,
        )
    except WorktreeHandoffError as exc:
        return _error(
            exc,
            code=AggregateErrorCode.VALIDATION_FAILED,
            retryable=False,
        )
    except _StagedCloudError as exc:
        return _error(
            exc,
            code=_cloud_error_code(exc.error_code),
            retryable=exc.retryable if exc.retryable is not None else True,
            stage=exc.stage,
            deployment_id=exc.deployment_id,
        )
    except CloudDeployError as exc:
        return _error(
            exc,
            code=AggregateErrorCode.RETRYABLE_FAILURE,
            retryable=True,
        )
    except OSError as exc:
        return _error(
            exc,
            code=AggregateErrorCode.RETRYABLE_FAILURE,
            retryable=True,
        )


def _deploy_locked(
    handoff_id: str,
    *,
    registry: WorktreeRegistry,
    cloud: CloudDeployClient,
    store: LocalDeploymentStore,
    fault_hook: FaultHook | None,
) -> DeploymentAcceptedResponse:
    record = registry.get_handoff(handoff_id)
    operation_id = _operation_id(record)
    operation = store.load(operation_id)
    if operation is None:
        operation = _new_operation(record, operation_id)
        store.save(operation)
        _fault(fault_hook, "handoff_verified", operation)
    else:
        _validate_operation_identity(operation, record)

    if operation.deployment_receipt_at is not None:
        return _accepted(operation)

    record = _claim_or_recover(registry, operation, record)
    if operation.claimed_at is None:
        operation.claimed_at = _now()
        store.save(operation)
        _fault(fault_hook, "handoff_claimed", operation)

    if operation.artifact_id is None:
        artifact_id = _seal_and_upload(
            registry=registry,
            record=record,
            operation=operation,
            store=store,
            cloud=cloud,
            fault_hook=fault_hook,
        )
        if not _ARTIFACT_ID.fullmatch(artifact_id):
            raise WorktreeHandoffError("Cloud returned an invalid artifact ID")
        operation.artifact_id = artifact_id
        operation.artifact_registered_at = _now()
        operation.artifact_uploaded_at = operation.artifact_registered_at
        store.save(operation)
        _fault(fault_hook, "artifact_registered", operation)
        _fault(fault_hook, "artifact_uploaded", operation)

    if operation.release_receipt_at is None:
        operation.release_receipt_at = _now()
        store.save(operation)
        _fault(fault_hook, "release_receipt_persisted", operation)

    record = registry.get(operation.worktree_id)
    if operation.cleanup_at is None:
        if record.status == WorktreeStatus.SEALING:
            record = registry.transition(
                record.worktree_id,
                WorktreeStatus.SEALED,
                owner=operation.lifecycle_owner,
                expected={WorktreeStatus.SEALING},
            )
        if record.status != WorktreeStatus.REMOVED:
            record = registry.cleanup(record)
        if record.status != WorktreeStatus.REMOVED:
            raise WorktreeHandoffError(
                f"Disposable worktree cleanup ended in {record.status}"
            )
        persist_artifact_handoff_receipt(
            registry,
            _artifact_receipt(operation, WorktreeStatus.REMOVED),
        )
        operation.cleanup_at = _now()
        store.save(operation)
        _fault(fault_hook, "worktree_cleanup_recorded", operation)

    if operation.deployment_id is None:
        try:
            accepted = cloud.enqueue_aggregate_deployment(
                app_id=operation.app_id,
                artifact_id=operation.artifact_id or "",
                source_commit=operation.source_commit,
                idempotency_key=operation.idempotency_key,
            )
            deployment_id = accepted.get("deployment_id")
            if not isinstance(deployment_id, str) or not _DEPLOYMENT_ID.fullmatch(
                deployment_id
            ):
                raise CloudDeployError("Cloud returned an invalid deployment ID")
            deployment_status = _aggregate_status(accepted.get("status"))
        except CloudDeployError as exc:
            raise _StagedCloudError(exc, AggregateDeploymentStage.PREFLIGHT) from exc
        operation.deployment_id = deployment_id
        operation.deployment_status = deployment_status
        operation.aggregate_accepted_at = _now()
        store.save(operation)
        _fault(fault_hook, "aggregate_submission_accepted", operation)

    if operation.deployment_receipt_at is None:
        operation.deployment_receipt_at = _now()
        store.save(operation)
        _fault(fault_hook, "deployment_receipt_persisted", operation)
    return _accepted(operation)


def _new_operation(
    record: WorktreeRecord, operation_id: str
) -> LocalDeploymentOperation:
    if record.status != WorktreeStatus.HANDOFF_READY:
        raise WorktreeHandoffError(
            f"Handoff is not ready; current state is {record.status}"
        )
    if not record.source_commit or not record.source_tree:
        raise WorktreeHandoffError("Ready handoff has no immutable source identity")
    commit = resolve_commit(record.repository, record.source_commit)
    tree = resolve_tree(record.repository, commit)
    if commit != record.source_commit or tree != record.source_tree:
        raise WorktreeHandoffError("Handoff source identity no longer matches Git")
    now = _now()
    lifecycle_owner = f"artifact:{operation_id}"
    return LocalDeploymentOperation(
        operation_id=operation_id,
        handoff_id=record.handoff_id,
        worktree_id=record.worktree_id,
        owner_job_id=record.owner_job_id,
        app_id=record.app_id,
        repository=record.repository,
        source_commit=commit,
        source_tree=tree,
        provenance_commit=record.provenance_commit,
        lifecycle_owner=lifecycle_owner,
        idempotency_key=f"aggregate-device:{operation_id}",
        created_at=now,
        updated_at=now,
        verified_at=now,
    )


def _claim_or_recover(
    registry: WorktreeRegistry,
    operation: LocalDeploymentOperation,
    record: WorktreeRecord,
) -> WorktreeRecord:
    if record.status == WorktreeStatus.HANDOFF_READY:
        record = registry.claim_artifact(
            operation.handoff_id,
            artifact_run_id=operation.operation_id,
        )
    elif record.owner != operation.lifecycle_owner:
        raise WorktreeHandoffError("Handoff belongs to a different artifact operation")
    allowed = {
        WorktreeStatus.ARTIFACT_CLAIMED,
        WorktreeStatus.VERIFYING,
        WorktreeStatus.SANITIZING,
        WorktreeStatus.SEALING,
        WorktreeStatus.SEALED,
        WorktreeStatus.CLEANUP_PENDING,
        WorktreeStatus.CLEANUP_FAILED,
        WorktreeStatus.FAILED,
        WorktreeStatus.REMOVED,
    }
    if record.status not in allowed:
        raise WorktreeHandoffError(
            f"Handoff cannot resume from lifecycle state {record.status}"
        )
    return record


def _seal_and_upload(
    *,
    registry: WorktreeRegistry,
    record: WorktreeRecord,
    operation: LocalDeploymentOperation,
    store: LocalDeploymentStore,
    cloud: CloudDeployClient,
    fault_hook: FaultHook | None,
) -> str:
    if record.status == WorktreeStatus.ARTIFACT_CLAIMED:
        record = registry.transition(
            record.worktree_id,
            WorktreeStatus.VERIFYING,
            owner=operation.lifecycle_owner,
            expected={WorktreeStatus.ARTIFACT_CLAIMED},
        )
    if record.status == WorktreeStatus.VERIFYING:
        record = registry.sanitize_claimed(record)
    if record.status == WorktreeStatus.SANITIZING:
        record = registry.transition(
            record.worktree_id,
            WorktreeStatus.SEALING,
            owner=operation.lifecycle_owner,
            expected={WorktreeStatus.SANITIZING},
        )
    if record.status not in {
        WorktreeStatus.SEALING,
        WorktreeStatus.SEALED,
        WorktreeStatus.FAILED,
        WorktreeStatus.REMOVED,
    }:
        raise WorktreeHandoffError(
            f"Artifact cannot be recovered from lifecycle state {record.status}"
        )

    commit = resolve_commit(operation.repository, operation.source_commit)
    tree = resolve_tree(operation.repository, commit)
    if commit != operation.source_commit or tree != operation.source_tree:
        raise WorktreeHandoffError("Committed source identity changed during sealing")
    with tempfile.TemporaryDirectory(prefix="aios-aggregate-artifact-") as directory:
        archive = create_git_artifact_archive(
            operation.repository,
            operation.source_commit,
            Path(directory) / "artifact.tar.gz",
        )
        if archive.manifest.app_id != operation.app_id:
            raise ManifestValidationError(
                "Deployment manifest app_id does not match workspace handoff"
            )
        manifest_json = json.dumps(
            archive.manifest.model_dump(mode="json", exclude_none=True),
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        components: list[DeploymentComponent] = [
            component
            for component in ("database", "server", "frontend")
            if getattr(archive.manifest, component) is not None
        ]
        identity = {
            "inventory_sha256": archive.source.sha256,
            "archive_sha256": archive.sha256,
            "manifest_sha256": hashlib.sha256(manifest_json).hexdigest(),
            "archive_size": archive.size,
            "file_count": archive.source.file_count,
            "total_bytes": archive.source.total_bytes,
            "components": components,
        }
        if operation.sealed_at is not None:
            for field, value in identity.items():
                if getattr(operation, field) != value:
                    raise WorktreeHandoffError(
                        "Rebuilt artifact does not match its durable sealed identity"
                    )
        else:
            for field, value in identity.items():
                setattr(operation, field, value)
            operation.sealed_at = _now()
            store.save(operation)
            _fault(fault_hook, "artifact_sealed", operation)
        return cloud.upload_artifact(archive)


def _artifact_receipt(
    operation: LocalDeploymentOperation,
    cleanup_status: WorktreeStatus,
) -> ArtifactHandoffReceipt:
    required = (
        operation.artifact_id,
        operation.inventory_sha256,
        operation.archive_sha256,
        operation.manifest_sha256,
        operation.archive_size,
        operation.file_count,
        operation.total_bytes,
    )
    if any(value is None for value in required):
        raise WorktreeHandoffError(
            "Deployment operation has no complete release identity"
        )
    return ArtifactHandoffReceipt(
        artifact_id=operation.artifact_id or "",
        app_id=operation.app_id,
        source_commit=operation.source_commit,
        source_tree=operation.source_tree,
        provenance_commit=operation.provenance_commit,
        worktree_id=operation.worktree_id,
        handoff_id=operation.handoff_id,
        inventory_sha256=operation.inventory_sha256 or "",
        archive_sha256=operation.archive_sha256 or "",
        manifest_sha256=operation.manifest_sha256 or "",
        archive_size=operation.archive_size or 0,
        file_count=operation.file_count or 0,
        total_bytes=operation.total_bytes or 0,
        verification_status="source_identity_validated",
        components=operation.components,
        cleanup_status=cleanup_status,
    )


def _validate_operation_identity(
    operation: LocalDeploymentOperation, record: WorktreeRecord
) -> None:
    expected = (
        operation.handoff_id,
        operation.worktree_id,
        operation.owner_job_id,
        operation.app_id,
        Path(operation.repository).resolve(),
        operation.source_commit,
        operation.source_tree,
        operation.provenance_commit,
    )
    actual = (
        record.handoff_id,
        record.worktree_id,
        record.owner_job_id,
        record.app_id,
        Path(record.repository).resolve(),
        record.source_commit,
        record.source_tree,
        record.provenance_commit,
    )
    if actual != expected:
        raise WorktreeHandoffError(
            "Durable deployment operation does not match the handoff identity"
        )


def _operation_id(record: WorktreeRecord) -> str:
    if not record.source_commit or not record.source_tree:
        raise WorktreeHandoffError("Handoff has no immutable source identity")
    identity = json.dumps(
        {
            "owner_job_id": record.owner_job_id,
            "app_id": record.app_id,
            "handoff_id": record.handoff_id,
            "source_commit": record.source_commit,
            "source_tree": record.source_tree,
            "target": "live",
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return "lop_" + hashlib.sha256(identity).hexdigest()[:32]


def _aggregate_status(value: object) -> AggregateDeploymentStatus:
    if value == "queued":
        return AggregateDeploymentStatus.QUEUED
    if value in {
        "running",
        "pending",
        "blocked",
        "validating",
        "provisioning",
        "building",
        "deploying",
        "health_checking",
    }:
        return AggregateDeploymentStatus.RUNNING
    try:
        return AggregateDeploymentStatus(str(value))
    except ValueError as exc:
        raise CloudDeployError("Cloud returned an invalid deployment status") from exc


def _accepted(operation: LocalDeploymentOperation) -> DeploymentAcceptedResponse:
    if operation.deployment_id is None or operation.deployment_status is None:
        raise WorktreeHandoffError("Deployment receipt is incomplete")
    return DeploymentAcceptedResponse(
        deployment_id=operation.deployment_id,
        status=operation.deployment_status,
    )


def _error(
    error: Exception,
    *,
    code: AggregateErrorCode,
    retryable: bool,
    stage: AggregateDeploymentStage = AggregateDeploymentStage.ARTIFACT,
    deployment_id: str | None = None,
) -> AggregateErrorResponse:
    return AggregateErrorResponse(
        status=(
            ErrorResponseStatus.ERROR if retryable else ErrorResponseStatus.REJECTED
        ),
        error_code=code,
        error_message=str(error) or type(error).__name__,
        retryable=retryable,
        deployment_id=deployment_id,
        failing_stage=stage,
    )


def _cloud_error_code(value: str | None) -> AggregateErrorCode:
    try:
        return AggregateErrorCode(value)
    except (TypeError, ValueError):
        return AggregateErrorCode.RETRYABLE_FAILURE


def _fault(
    hook: FaultHook | None,
    boundary: str,
    operation: LocalDeploymentOperation,
) -> None:
    if hook is not None:
        hook(boundary, operation.model_copy(deep=True))


def _now() -> str:
    return datetime.now(UTC).isoformat()
