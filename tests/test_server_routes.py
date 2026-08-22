from __future__ import annotations

from server.app import app


def test_core_routes_are_registered() -> None:
    registered_paths = {route.path for route in app.routes}

    assert {
        "/health",
        "/attachments",
        "/transcriptions",
        "/session-artifacts/{chat_id}/{artifact_path:path}",
        "/internal/updater/ready",
    } <= registered_paths
