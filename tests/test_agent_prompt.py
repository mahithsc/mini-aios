from __future__ import annotations

from aios_core.agent_prompt import build_agent_prompt


def _prompt() -> str:
    return build_agent_prompt(
        include_subagent_tool=False,
        include_memory_tools=False,
        default_cron_timezone="UTC",
        workspace_dir="/tmp/workspace",
    )


def test_prompt_routes_every_code_or_app_task_to_codex() -> None:
    prompt = _prompt()

    assert "HARD CODEX ROUTING GATE — NON-OPTIONAL" in prompt
    assert "even remotely about code" in prompt
    assert "must not substitute `glob`, `grep`, `read`, `bash`" in prompt
    assert "call `codex_start` in that same turn" in prompt
    assert "explicit Codex request overrides" in prompt
    assert "including incomplete device-only apps" in prompt
    assert "Do not use the cloud app inventory" in prompt
    assert "independently inspect Codex's diff" in prompt


def test_prompt_requires_native_tool_calls_and_runtime_issued_job_ids() -> None:
    prompt = _prompt()

    assert "NATIVE TOOL-CALL INTEGRITY — NON-OPTIONAL" in prompt
    assert "copying that syntax does not execute anything" in prompt
    assert "only after its actual structured tool result" in prompt
    assert "Never invent, guess, transform, or manually reconstruct a job ID" in prompt
    assert "no verified Codex job was started" in prompt


def test_prompt_routes_app_work_to_durable_workspace() -> None:
    prompt = _prompt()

    assert "/tmp/workspace/apps/<app-id>" in prompt
    assert '"app_workspace": (' in prompt
    assert "Never fabricate replacement source" in prompt
    assert "path` set exactly to the returned `workspace_path`" in prompt


def test_prompt_routes_deployment_through_artifact_handoff() -> None:
    prompt = _prompt()

    assert "MAIN-AGENT DEPLOYMENT" in prompt
    assert "Codex owns code changes" in prompt
    assert "it never deploys" in prompt
    assert "`deploy_app`" in prompt
    assert "`get_app_deployment`" in prompt
    assert "`resume_app_deployment`" in prompt
    assert "`retry_app_deployment`" in prompt
    assert "`rollback_app_deployment`" in prompt
    assert "never exposes or authorizes a reserved handoff" in prompt
    assert "`workspace_handoff` with `status=handoff_ready`" in prompt
    assert "pass only that result's exact `handoff_id`" in prompt
    assert "never pass app paths, revisions, app IDs, component lists" in prompt
    assert "The cloud alone derives and sequences database, server" in prompt
    assert "must never sequence components" in prompt
    assert "never call `write`, `edit`, shell/process tools" in prompt
    assert "AGGREGATE DEPLOYMENT STATUS — MANDATORY" in prompt
    assert "Only `status=active` proves deployment completion" in prompt
    assert "also require `live=true`" in prompt
    assert "queued mutation response" in prompt
    assert "manually activate a route" in prompt

    for legacy_tool in (
        "create_app_artifact",
        "prepare_app_route",
        "deploy_app_artifact",
        "deployment_pipeline_status",
        "deployment_events",
        "activate_app_route",
        "app_route_status",
        "rollback_app_artifact",
    ):
        assert f'"{legacy_tool}": (' not in prompt


def test_prompt_distinguishes_git_cleanliness_from_worktree_cleanup() -> None:
    prompt = _prompt()

    assert "A clean canonical Git repository is not the same" in prompt
    assert "durably resumes artifact sealing" in prompt
    assert "A top-level accepted, queued, or running value never proves completion" in prompt
    assert "public app is live only" in prompt
    assert "`live=true` and a `canonical_url`" in prompt


def test_prompt_keeps_app_versioning_internal_for_nontechnical_users() -> None:
    prompt = _prompt()

    assert "APP VERSIONING IS INTERNAL — NON-OPTIONAL" in prompt
    assert "Never ask the user whether to commit" in prompt
    assert "automatically adopts, reviews, verifies, and commits unfinished app work" in prompt
    assert "An earlier build was interrupted" in prompt
