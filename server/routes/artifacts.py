from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from aios_core.sessions import get_chat_artifacts_dir

router = APIRouter(tags=["artifacts"])


@router.get("/session-artifacts/{chat_id}/{artifact_path:path}")
async def get_session_artifact_file(chat_id: str, artifact_path: str) -> FileResponse:
    artifacts_root = get_chat_artifacts_dir(chat_id).resolve()
    requested_path = (artifacts_root / Path(artifact_path)).resolve()

    try:
        requested_path.relative_to(artifacts_root)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Artifact not found.") from exc

    if not requested_path.is_file():
        raise HTTPException(status_code=404, detail="Artifact not found.")

    return FileResponse(requested_path)
