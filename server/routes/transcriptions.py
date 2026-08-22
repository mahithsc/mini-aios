from __future__ import annotations

from fastapi import APIRouter, File, Form, UploadFile

from server.services.transcriptions import TranscriptionResponse, transcribe_upload

router = APIRouter(tags=["transcriptions"])


@router.post("/transcriptions", response_model=TranscriptionResponse)
async def create_transcription(
    file: UploadFile = File(...),
    startedAt: int | None = Form(None),
    endedAt: int | None = Form(None),
    mimeType: str | None = Form(None),
) -> TranscriptionResponse:
    return await transcribe_upload(
        file,
        started_at=startedAt,
        ended_at=endedAt,
        mime_type=mimeType,
    )
