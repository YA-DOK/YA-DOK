"""Development-only voice for approved simulation sessions."""
import asyncio
from time import perf_counter
from typing import Annotated
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.requests import ClientDisconnect

from app.ai.f04.contracts import SendMessageRequest
from app.api.routes.patient_chat import _repository, _user_id
from app.core.config import settings
from app.core.security import get_current_user, log_stage
from app.services.voice_stt import AUDIO_TYPES, MAX_AUDIO_BYTES, MODEL, transcribe
from app.services.voice_tts import (
    is_temperature_question,
    synthesize,
    synthesize_stream,
)

router = APIRouter(prefix="/simulation/sessions", tags=["Point06 Voice"])


class Transcript(BaseModel):
    text: str
    model: str


def _voice_client(request: Request):
    if settings.app_env != "development" or not settings.voice_enabled:
        raise HTTPException(503, "Development voice feature is disabled.")
    if request.headers.get("X-YADOK-Voice-Consent") != "1":
        raise HTTPException(403, "Simulated-audio consent is required.")
    client = getattr(request.app.state, "f04_http_client", None)
    if client is None or not settings.elevenlabs_api_key:
        raise HTTPException(503, "Voice connection is not configured.")
    return client


@router.post("/{session_id}/voice/realtime-token")
async def realtime_token(session_id: UUID, request: Request, user: Annotated[dict, Depends(get_current_user)]):
    client = _voice_client(request)
    await _repository().authorize_voice(session_id, _user_id(user), issue_token=True)
    # The issuance transaction ends before the provider request. Count failed attempts too.
    try:
        # Allow a slow TLS handshake within a single deadline below browser startup expiry.
        response = await asyncio.wait_for(client.post(
            "https://api.elevenlabs.io/v1/single-use-token/realtime_scribe",
            params={"max_session_duration_seconds": 45},
            headers={"xi-api-key": settings.elevenlabs_api_key},
            timeout=httpx.Timeout(4.0),
        ), timeout=4.5)
        response.raise_for_status()
        token = response.json()["token"]
        if not isinstance(token, str) or not 1 <= len(token) <= 4096:
            raise ValueError
    except (httpx.HTTPError, TimeoutError, KeyError, ValueError, TypeError):
        raise HTTPException(503, "Realtime recognition could not start.") from None
    return JSONResponse({"token": token}, headers={"Cache-Control": "no-store"})


@router.post("/{session_id}/voice/transcribe", response_model=Transcript)
async def voice_transcribe(
    session_id: UUID,
    request: Request,
    user: Annotated[dict, Depends(get_current_user)],
):
    client = _voice_client(request)
    mime = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if mime not in AUDIO_TYPES:
        raise HTTPException(415, "Unsupported audio format.")
    await _repository().authorize_voice(session_id, _user_id(user))

    audio = bytearray()
    try:
        async for chunk in request.stream():
            if len(audio) + len(chunk) > MAX_AUDIO_BYTES:
                raise HTTPException(413, "Audio recording is too large.")
            audio.extend(chunk)
    except ClientDisconnect:
        raise HTTPException(499, "Audio upload cancelled.") from None
    text = await transcribe(client, settings.elevenlabs_api_key, bytes(audio), mime)
    return Transcript(text=text, model=MODEL)


@router.post("/{session_id}/voice/speak", response_class=Response)
async def voice_speak(
    session_id: UUID,
    payload: SendMessageRequest,
    request: Request,
    user: Annotated[dict, Depends(get_current_user)],
    stream_audio: bool = False,
):
    client = _voice_client(request)
    if not settings.elevenlabs_voice_id:
        raise HTTPException(503, "Patient voice is not configured.")
    repo = _repository()
    started = perf_counter()
    # The student's question is used ONLY to match the existing idempotency key.
    # The provider receives the committed patient reply, never caller-supplied text.
    reply = await repo.voice_reply(session_id, _user_id(user), payload.client_message_id, payload.content.strip())
    if reply is None or reply.session_id != session_id or reply.client_message_id != payload.client_message_id:
        raise HTTPException(404, "Saved patient reply not found.")
    log_stage(request, "speak_lookup", started)
    temperature_answer = reply.intent == "history_question" and is_temperature_question(payload.content)
    if stream_audio:
        started = perf_counter()
        response = await synthesize_stream(client, settings.elevenlabs_api_key, settings.elevenlabs_voice_id, reply.reply,
                                           temperature_answer=temperature_answer)
        log_stage(request, "tts_first_chunk", started)
        return response
    audio = await synthesize(client, settings.elevenlabs_api_key, settings.elevenlabs_voice_id, reply.reply,
                             temperature_answer=temperature_answer)
    return Response(content=audio, media_type="audio/mpeg", headers={"Cache-Control": "no-store"})
