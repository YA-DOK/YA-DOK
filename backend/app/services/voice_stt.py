"""Scribe adapter: simulated audio in, draft transcript out."""
import asyncio

import httpx
from fastapi import HTTPException

from app.ai.f04.errors import failure

MODEL = "scribe_v2_medical"
MAX_AUDIO_BYTES = 2 * 1024 * 1024
AUDIO_TYPES = {
    "audio/webm": "webm",
    "audio/ogg": "ogg",
    "audio/mp4": "m4a",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/mpeg": "mp3",
}


async def transcribe(client: httpx.AsyncClient, api_key: str, audio: bytes, mime: str) -> str:
    if mime not in AUDIO_TYPES:
        raise HTTPException(415, "Unsupported audio format.")
    if not audio:
        raise failure(422, "EMPTY_AUDIO", "Empty audio recording.")
    if len(audio) > MAX_AUDIO_BYTES:
        raise HTTPException(413, "Audio recording is too large.")
    try:
        response = await asyncio.wait_for(
            client.post(
                "https://api.elevenlabs.io/v1/speech-to-text",
                headers={"xi-api-key": api_key},
                data={
                    "model_id": MODEL,
                    "tag_audio_events": "false",
                    "no_verbatim": "false",
                    "diarize": "false",
                    "timestamps_granularity": "none",
                    "temperature": "0.0",
                },
                files={"file": (f"turn.{AUDIO_TYPES[mime]}", audio, mime)},
                timeout=httpx.Timeout(20.0, connect=3.0),
            ),
            timeout=25.0,
        )
    except (httpx.RequestError, TimeoutError):
        raise HTTPException(503, "Speech recognition is temporarily unavailable.") from None
    if response.status_code == 429:
        raise HTTPException(429, "Speech recognition rate limit reached.")
    if response.status_code == 422:
        # The batch API also uses 422 for malformed inputs. Never echo its body
        # or assume a provider validation error means silence.
        raise failure(422, "STT_INPUT_REJECTED", "Recording was not accepted. Start a new question.")
    if not response.is_success:
        raise HTTPException(503, "Speech recognition is temporarily unavailable.")
    try:
        data = response.json()
        text = data.get("text") if isinstance(data, dict) else None
    except ValueError:
        text = None
    if not isinstance(text, str):
        raise HTTPException(502, "Invalid speech recognition response.")
    text = text.strip()
    if not text:
        raise failure(422, "NO_SPEECH", "No speech recognized. Start voice again when ready.")
    if len(text) > 1000:
        raise failure(422, "TRANSCRIPT_TOO_LONG", "Transcript is too long. Use a shorter question.")
    return text
