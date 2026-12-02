"""Point06 STT tests; no database or real external requests."""
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from voice_repo_fixture import voice_repo
from app.api.routes import voice
from app.services.voice_stt import MAX_AUDIO_BYTES, transcribe


@pytest.mark.asyncio
async def test_stt_contract():
    def handler(request):
        assert request.url.path == "/v1/speech-to-text"
        assert request.headers["xi-api-key"] == "mock-key"
        assert b"scribe_v2_medical" in request.content
        assert b"turn.webm" in request.content
        assert b'name="no_verbatim"\r\n\r\nfalse' in request.content
        assert b'transcript_edit' not in request.content
        return httpx.Response(200, json={"text": " test question ", "edited_text":"rewritten"})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert await transcribe(client, "mock-key", b"fake audio", "audio/webm") == "test question"


@pytest.mark.asyncio
@pytest.mark.parametrize("code,payload,expected", [
    (401, {"detail": "private upstream error"}, 503),
    (429, {}, 429),
    (422, {"detail": [{"msg": "private upstream error"}]}, 422),
    (500, {}, 503),
    (200, {"text": ""}, 422),
    (200, {"text": "x" * 1001}, 422),
    (200, {"unexpected": True}, 502),
])
async def test_stt_rejects_bad_response(code, payload, expected):
    transport = httpx.MockTransport(lambda request: httpx.Response(code, json=payload))
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(HTTPException) as error:
            await transcribe(client, "mock-key", b"fake audio", "audio/webm")
    assert error.value.status_code == expected
    assert "private upstream error" not in str(error.value.detail)


@pytest.mark.parametrize("scenario,expected", [
    ("ok", 200), ("disabled", 503), ("production", 503),
    ("no_key", 503), ("no_consent", 403), ("wrong_owner", 404),
    ("missing_session", 404), ("paused", 409), ("completed", 409),
    ("unapproved", 409), ("unsupported", 415), ("oversized", 413),
    ("empty", 422),
])
def test_voice_route(monkeypatch, scenario, expected):
    owner = uuid4()
    session_id = uuid4()
    repo = voice_repo(session_id, owner, scenario)
    calls = []


    def provider(request):
        calls.append(request.url.path)
        return httpx.Response(200, json={"text": "test question"})

    monkeypatch.setattr(voice.settings, "app_env", "production" if scenario == "production" else "development")
    monkeypatch.setattr(voice.settings, "voice_enabled", scenario != "disabled")
    monkeypatch.setattr(voice.settings, "elevenlabs_api_key", "" if scenario == "no_key" else "mock-key")
    monkeypatch.setattr(voice, "_repository", lambda: repo)
    app = FastAPI()
    app.include_router(voice.router)
    app.dependency_overrides[voice.get_current_user] = lambda: {"id": str(owner)}
    import asyncio
    app.state.f04_http_client = httpx.AsyncClient(transport=httpx.MockTransport(provider))
    headers = {"Content-Type": "text/plain" if scenario == "unsupported" else "audio/webm;codecs=opus"}
    if scenario != "no_consent":
        headers["X-YADOK-Voice-Consent"] = "1"
    audio = b"" if scenario == "empty" else b"x" * (MAX_AUDIO_BYTES + 1) if scenario == "oversized" else b"fake audio"
    try:
        with TestClient(app) as client:
            response = client.post(f"/simulation/sessions/{session_id}/voice/transcribe", content=audio, headers=headers)
        assert response.status_code == expected
        assert len(calls) == (1 if scenario == "ok" else 0)
        if scenario == "ok":
            assert response.json() == {"text": "test question", "model": "scribe_v2_medical"}
    finally:
        asyncio.run(app.state.f04_http_client.aclose())
