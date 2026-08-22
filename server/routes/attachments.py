from __future__ import annotations

from fastapi import APIRouter, File, Form, UploadFile

from server.services.uploads import save_uploads

router = APIRouter(tags=["attachments"])


@router.post("/attachments")
async def upload_attachments(
    chatId: str = Form(...),
    files: list[UploadFile] = File(...),
) -> dict[str, object]:
    attachments = await save_uploads(chatId, files)
    return {
        "attachments": [
            attachment.model_dump(mode="json") for attachment in attachments
        ]
    }
