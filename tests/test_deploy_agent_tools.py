"""Main-agent lifecycle tools (step 6)."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from aios_core.deploy import agent_tools
from aios_core.deploy.models import Project, Spec
from aios_core.deploy.store import ProjectStore
from aios_core.deploy.supervisor import Supervisor, docker_available


@pytest.fixture
def temp_store(tmp_path, monkeypatch):
    store = ProjectStore(path=tmp_path / "projects.json")
    monkeypatch.setattr(agent_tools, "_store", lambda: store)
    return store, tmp_path


def test_unknown_app_errors(temp_store):
    assert "error" in agent_tools.app_status("nope")
    assert "error" in agent_tools.app_logs("nope")
    assert "error" in agent_tools.app_stop("nope")
    assert "error" in agent_tools.app_restart("nope")


def test_apps_list_uses_local_workspace_inventory(monkeypatch):
    monkeypatch.setattr(
        agent_tools,
        "list_app_workspaces",
        lambda: {
            "apps_dir": "/workspace/apps",
            "apps": [
                {
                    "app_id": "app_cloud123",
                    "name": "Himmarshee Plastic Surgery",
                    "workspace_path": "/workspace/apps/app_cloud123",
                    "has_manifest": False,
                }
            ],
        },
    )
    result = agent_tools.apps_list()
    assert result["apps"] == [
        {
            "app_id": "app_cloud123",
            "name": "Himmarshee Plastic Surgery",
            "workspace_path": "/workspace/apps/app_cloud123",
            "has_manifest": False,
        }
    ]


def test_app_create_reserves_cloud_identity_and_creates_workspace(monkeypatch):
    monkeypatch.setattr(agent_tools, "get_current_chat_id", lambda: "chat_123")

    class FakeCloud:
        def create_app(self, name, *, idempotency_key):
            assert name == "Example"
            assert idempotency_key.startswith("main-agent-app:")
            return {"id": "app_cloud123", "name": name, "status": "active"}

    monkeypatch.setattr(agent_tools, "_cloud", FakeCloud)
    monkeypatch.setattr(
        agent_tools,
        "create_app_workspace",
        lambda app_id, name, origin_chat_id=None: {
            "app_id": app_id,
            "name": name,
            "found": True,
            "workspace_path": f"/workspace/apps/{app_id}",
        },
    )
    result = agent_tools.app_create(" Example ")

    assert result["id"] == "app_cloud123"
    assert result["app_id"] == "app_cloud123"
    assert result["name"] == "Example"
    assert result["found"] is True
    assert result["workspace_path"].endswith(result["app_id"])
    assert result["status"] == "ready"
    assert result["cloud_app"]["status"] == "active"
    assert "stubbed" not in result


def test_app_create_rejects_empty_name():
    result = agent_tools.app_create("   ")

    assert result["status"] == "error"
    assert result["error"] == "name must not be empty"


def test_app_workspace_resolves_durable_source(monkeypatch):
    monkeypatch.setattr(
        agent_tools,
        "resolve_app_workspace",
        lambda app_id, origin_chat_id=None: {
            "app_id": app_id,
            "found": True,
            "workspace_path": f"/workspace/apps/{app_id}",
        },
    )

    assert agent_tools.app_workspace("app_cloud123") == {
        "app_id": "app_cloud123",
        "found": True,
        "workspace_path": "/workspace/apps/app_cloud123",
    }


def test_app_info_uses_cloud_endpoint(monkeypatch):
    class FakeCloud:
        def get_app_info(self, app_id):
            return {
                "app": {"id": app_id},
                "components": {
                    "server": {
                        "url": "https://server.example.test",
                        "active_deployment_id": "dep_internal",
                        "latest_status": "active",
                    }
                },
                "storage": {
                    "supabase_publishable_key": "must-not-leak",
                },
            }

    monkeypatch.setattr(agent_tools, "_cloud", FakeCloud)
    result = agent_tools.app_info("app_cloud123")
    assert result["app"]["id"] == "app_cloud123"
    assert result["components"]["server"] == {"latest_status": "active"}
    assert "storage" not in result
    assert "url" not in result["components"]["server"]
    assert "active_deployment_id" not in result["components"]["server"]


def test_secrets_list_returns_metadata_only(monkeypatch):
    class FakeCloud:
        def list_secret_metadata(self):
            return {
                "secrets": [
                    {
                        "id": "sec_cloud123",
                        "kind": "api_key",
                        "label": "Vendor",
                        "configured": True,
                    }
                ]
            }

    monkeypatch.setattr(agent_tools, "_cloud", FakeCloud)
    result = agent_tools.secrets_list()
    assert result["secrets"][0]["id"] == "sec_cloud123"
    assert "value" not in result["secrets"][0]


def test_legacy_deployment_reads_remain_available_for_rollout(monkeypatch):
    calls = []

    class FakeCloud:
        def check_app_status(self, app_id):
            calls.append(("app", app_id))
            return {"app_id": app_id, "overall_status": "in_process"}

        def get_deployment_pipeline(self, pipeline_id):
            calls.append(("pipeline", pipeline_id))
            return {"id": pipeline_id, "status": "running"}

        def get_deployment(self, deployment_id):
            calls.append(("deployment", deployment_id))
            return {"id": deployment_id, "status": "building", "url": None}

        def get_deployment_events(self, deployment_id, *, after):
            calls.append(("events", deployment_id, after))
            return {"events": [], "cursor": after}

    monkeypatch.setattr(agent_tools, "_cloud", FakeCloud)

    assert agent_tools.app_deployment_status("app_cloud123")["overall_status"] == (
        "in_process"
    )
    assert agent_tools.deployment_pipeline_status("pip_cloud123")["status"] == (
        "running"
    )
    assert agent_tools.deployment_status("dep_cloud123")["status"] == "building"
    assert agent_tools.deployment_events("dep_cloud123", after=4)["cursor"] == 4
    assert calls == [
        ("app", "app_cloud123"),
        ("pipeline", "pip_cloud123"),
        ("deployment", "dep_cloud123"),
        ("events", "dep_cloud123", 4),
    ]


def _write_app(dir_path: Path):
    (dir_path / "app.py").write_text(
        textwrap.dedent(
            """
            from http.server import BaseHTTPRequestHandler, HTTPServer
            class H(BaseHTTPRequestHandler):
                def do_GET(self):
                    self.send_response(200); self.end_headers(); self.wfile.write(b"life-ok")
                def log_message(self, *a):
                    pass
            HTTPServer(("0.0.0.0", 8000), H).serve_forever()
            """
        )
    )
    (dir_path / "project.json").write_text(
        '{"run": ["python", "app.py"], "port": 8000}'
    )


@pytest.mark.skipif(not docker_available(), reason="Docker not available")
def test_lifecycle_status_logs_stop_restart(temp_store):
    from aios_core.deploy.deployer import deploy

    store, tmp_path = temp_store
    _write_app(tmp_path)
    assert deploy("life1", tmp_path, store=store)["status"] == "running"
    project = Project(
        slug="life1",
        source_dir=tmp_path,
        spec=Spec(run=["python", "app.py"], port=8000),
    )
    try:
        assert agent_tools.app_status("life1")["running"] is True
        assert "logs" in agent_tools.app_logs("life1")

        assert agent_tools.app_stop("life1")["status"] == "stopped"
        assert agent_tools.app_status("life1")["running"] is False

        restarted = agent_tools.app_restart("life1")
        assert restarted["status"] == "running" and restarted["health_ok"] is True
        assert agent_tools.app_status("life1")["running"] is True
    finally:
        Supervisor().stop(project)
