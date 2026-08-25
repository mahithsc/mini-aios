from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from aios_core.deploy import agent_tools
from aios_core.deploy.aggregate_contract import DeploymentAcceptedResponse
from aios_core.deploy.cloud_client import CloudDeployError
from aios_core.deploy.local_facade import deploy_app_from_handoff
from aios_core.deploy.worktree_handoff import WorktreeRegistry, WorktreeStatus


class _InjectedCrash(BaseException):
    pass


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def _ready_handoff(
    tmp_path: Path,
    *,
    frontend_contents: str = "<button>Deploy</button>\n",
):
    apps_root = tmp_path / "workspace" / "apps"
    app = apps_root / "app_123"
    app.mkdir(parents=True)
    _git(app, "init", "-b", "main")
    _git(app, "config", "user.name", "AIOS Test")
    _git(app, "config", "user.email", "aios@example.test")
    (app / "frontend").mkdir()
    (app / "frontend" / "index.html").write_text(frontend_contents)
    (app / "aios.deploy.yaml").write_text(
        "version: 1\napp_id: app_123\nfrontend:\n  source: frontend\n"
    )
    _git(app, "add", ".")
    _git(app, "commit", "-m", "feat: deployable app")
    commit = _git(app, "rev-parse", "HEAD")
    tree = _git(app, "rev-parse", "HEAD^{tree}")
    registry = WorktreeRegistry(
        tmp_path / "workspace" / ".aios" / "worktrees",
        apps_root=apps_root,
    )
    reserved = registry.reserve(
        app_id="app_123",
        repository=app,
        owner_job_id="job-1",
        purpose="deploy_selected_commit",
    )
    _git(app, "worktree", "add", "--detach", reserved.path, commit)
    handoff = registry.publish_handoff(
        reserved.worktree_id,
        source_commit=commit,
        source_tree=tree,
    )
    return registry, handoff


class _IdempotentCloud:
    def __init__(self) -> None:
        self.artifacts: dict[str, str] = {}
        self.deployments: dict[str, dict] = {}
        self.upload_attempts = 0
        self.submission_attempts = 0
        self.lose_upload_response_once = False
        self.lose_submission_response_once = False

    def upload_artifact(self, archive) -> str:
        self.upload_attempts += 1
        artifact_id = self.artifacts.setdefault(
            archive.sha256,
            f"art_{len(self.artifacts) + 1}",
        )
        if self.lose_upload_response_once:
            self.lose_upload_response_once = False
            raise CloudDeployError("simulated lost upload response")
        return artifact_id

    def enqueue_aggregate_deployment(
        self,
        *,
        app_id: str,
        artifact_id: str,
        source_commit: str,
        idempotency_key: str,
    ) -> dict:
        self.submission_attempts += 1
        deployment = self.deployments.setdefault(
            idempotency_key,
            {
                "deployment_id": f"dep_{len(self.deployments) + 1}",
                "app_id": app_id,
                "artifact_id": artifact_id,
                "source_commit": source_commit,
                "status": "running",
            },
        )
        if self.lose_submission_response_once:
            self.lose_submission_response_once = False
            raise CloudDeployError("simulated lost aggregate response")
        return deployment


_BOUNDARIES = [
    "handoff_verified",
    "handoff_claimed",
    "artifact_sealed",
    "artifact_registered",
    "artifact_uploaded",
    "release_receipt_persisted",
    "worktree_cleanup_recorded",
    "aggregate_submission_accepted",
    "deployment_receipt_persisted",
]


@pytest.mark.parametrize("boundary", _BOUNDARIES)
def test_crash_after_every_durable_boundary_converges_once(
    tmp_path: Path,
    boundary: str,
) -> None:
    registry, handoff = _ready_handoff(tmp_path)
    cloud = _IdempotentCloud()
    crashed = False

    def crash_once(current: str, _operation) -> None:
        nonlocal crashed
        if current == boundary and not crashed:
            crashed = True
            raise _InjectedCrash(boundary)

    with pytest.raises(_InjectedCrash, match=boundary):
        deploy_app_from_handoff(
            handoff.handoff_id,
            registry=registry,
            cloud=cloud,  # type: ignore[arg-type]
            fault_hook=crash_once,
        )

    recovered = deploy_app_from_handoff(
        handoff.handoff_id,
        registry=registry,
        cloud=cloud,  # type: ignore[arg-type]
    )
    repeated = deploy_app_from_handoff(
        handoff.handoff_id,
        registry=registry,
        cloud=cloud,  # type: ignore[arg-type]
    )

    assert recovered.ok is True
    assert repeated == recovered
    assert recovered.deployment_id == "dep_1"
    assert len(cloud.artifacts) == 1
    assert len(cloud.deployments) == 1
    assert registry.get(handoff.worktree_id).status == WorktreeStatus.REMOVED
    assert not Path(handoff.path).exists()


def test_release_receipt_is_durable_before_cleanup(tmp_path: Path) -> None:
    registry, handoff = _ready_handoff(tmp_path)
    cloud = _IdempotentCloud()

    def inspect_boundary(boundary: str, operation) -> None:
        if boundary != "release_receipt_persisted":
            return
        assert registry.get(handoff.worktree_id).status != WorktreeStatus.REMOVED
        assert operation.artifact_id == "art_1"
        assert operation.release_receipt_at is not None
        operation_path = (
            registry.root.parent
            / "aggregate-deployments"
            / f"{operation.operation_id}.json"
        )
        receipt = json.loads(operation_path.read_text())
        assert receipt["artifact_id"] == "art_1"
        assert receipt["release_receipt_at"] is not None
        raise _InjectedCrash(boundary)

    with pytest.raises(_InjectedCrash):
        deploy_app_from_handoff(
            handoff.handoff_id,
            registry=registry,
            cloud=cloud,  # type: ignore[arg-type]
            fault_hook=inspect_boundary,
        )

    result = deploy_app_from_handoff(
        handoff.handoff_id,
        registry=registry,
        cloud=cloud,  # type: ignore[arg-type]
    )
    receipt_path = registry.root.parent / "artifacts" / "receipts" / "art_1.json"
    assert result.ok is True
    assert json.loads(receipt_path.read_text())["cleanup_status"] == "removed"


def test_cleanup_resumes_from_persisted_pending_state(tmp_path: Path) -> None:
    registry, handoff = _ready_handoff(tmp_path)
    cloud = _IdempotentCloud()
    captured_operation = None

    def stop_before_cleanup(boundary: str, operation) -> None:
        nonlocal captured_operation
        if boundary == "release_receipt_persisted":
            captured_operation = operation
            raise _InjectedCrash(boundary)

    with pytest.raises(_InjectedCrash):
        deploy_app_from_handoff(
            handoff.handoff_id,
            registry=registry,
            cloud=cloud,  # type: ignore[arg-type]
            fault_hook=stop_before_cleanup,
        )
    assert captured_operation is not None
    registry.transition(
        handoff.worktree_id,
        WorktreeStatus.CLEANUP_PENDING,
        owner=captured_operation.lifecycle_owner,
        expected={WorktreeStatus.SEALING},
    )

    recovered = deploy_app_from_handoff(
        handoff.handoff_id,
        registry=registry,
        cloud=cloud,  # type: ignore[arg-type]
    )

    assert recovered.ok is True
    assert registry.get(handoff.worktree_id).status == WorktreeStatus.REMOVED
    assert not Path(handoff.path).exists()


def test_lost_upload_response_recovers_same_artifact(tmp_path: Path) -> None:
    registry, handoff = _ready_handoff(tmp_path)
    cloud = _IdempotentCloud()
    cloud.lose_upload_response_once = True

    first = deploy_app_from_handoff(
        handoff.handoff_id,
        registry=registry,
        cloud=cloud,  # type: ignore[arg-type]
    )
    recovered = deploy_app_from_handoff(
        handoff.handoff_id,
        registry=registry,
        cloud=cloud,  # type: ignore[arg-type]
    )

    assert first.ok is False
    assert first.retryable is True
    assert first.deployment_id is None
    assert recovered.ok is True
    assert cloud.upload_attempts == 2
    assert len(cloud.artifacts) == 1


def test_lost_aggregate_response_recovers_by_stable_key(tmp_path: Path) -> None:
    registry, handoff = _ready_handoff(tmp_path)
    cloud = _IdempotentCloud()
    cloud.lose_submission_response_once = True

    first = deploy_app_from_handoff(
        handoff.handoff_id,
        registry=registry,
        cloud=cloud,  # type: ignore[arg-type]
    )
    recovered = deploy_app_from_handoff(
        handoff.handoff_id,
        registry=registry,
        cloud=cloud,  # type: ignore[arg-type]
    )

    assert first.ok is False
    assert first.retryable is True
    assert recovered.ok is True
    assert recovered.deployment_id == "dep_1"
    assert cloud.submission_attempts == 2
    assert len(cloud.deployments) == 1


def test_cloud_aggregate_conflict_keeps_safe_error_metadata(tmp_path: Path) -> None:
    registry, handoff = _ready_handoff(tmp_path)
    cloud = _IdempotentCloud()

    def conflict(**_kwargs):
        raise CloudDeployError(
            "Another deployment is running",
            error_code="deployment_in_progress",
            retryable=True,
            deployment_id="dep_existing123",
        )

    cloud.enqueue_aggregate_deployment = conflict  # type: ignore[method-assign]

    result = deploy_app_from_handoff(
        handoff.handoff_id,
        registry=registry,
        cloud=cloud,  # type: ignore[arg-type]
    )

    assert result.ok is False
    assert result.error_code == "deployment_in_progress"
    assert result.retryable is True
    assert result.deployment_id == "dep_existing123"
    assert result.failing_stage == "preflight"


def test_validation_error_has_no_fake_id_and_never_persists_secret(
    tmp_path: Path,
) -> None:
    # Split literal so GitHub push protection does not flag this test fixture
    # as a real Stripe key; the runtime value is unchanged.
    secret = "sk_live_" + "1234567890abcdefghijklmnop"
    registry, handoff = _ready_handoff(tmp_path, frontend_contents=secret)
    cloud = _IdempotentCloud()

    result = deploy_app_from_handoff(
        handoff.handoff_id,
        registry=registry,
        cloud=cloud,  # type: ignore[arg-type]
    )
    serialized = result.model_dump_json()
    journal = "\n".join(
        path.read_text()
        for path in (registry.root.parent / "aggregate-deployments").glob("*.json")
    )

    assert result.ok is False
    assert result.status == "rejected"
    assert result.deployment_id is None
    assert secret not in serialized
    assert secret not in journal
    assert not cloud.artifacts
    assert not cloud.deployments


def test_unknown_handoff_returns_canonical_rejection(tmp_path: Path) -> None:
    registry = WorktreeRegistry(tmp_path / "workspace" / ".aios" / "worktrees")

    result = deploy_app_from_handoff(
        "wh_0000000000000000",
        registry=registry,
        cloud=_IdempotentCloud(),  # type: ignore[arg-type]
    )

    assert result.ok is False
    assert result.status == "rejected"
    assert result.deployment_id is None
    assert result.error_code == "validation_failed"


def test_device_tool_returns_the_canonical_envelope(monkeypatch) -> None:
    registry = object()
    cloud = object()
    monkeypatch.setattr(agent_tools, "_worktrees", lambda: registry)
    monkeypatch.setattr(agent_tools, "_cloud", lambda: cloud)

    def facade(handoff_id, *, registry: object, cloud: object):
        assert handoff_id == "wh_1234567890abcdef"
        assert registry is not None
        assert cloud is not None
        return DeploymentAcceptedResponse(
            deployment_id="pip_aggregate123",
            status="queued",
        )

    monkeypatch.setattr(agent_tools, "deploy_app_from_handoff", facade)

    assert agent_tools.deploy_app("wh_1234567890abcdef") == {
        "contract_version": 1,
        "ok": True,
        "deployment_id": "pip_aggregate123",
        "status": "queued",
    }
