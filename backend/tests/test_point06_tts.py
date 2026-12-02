"""Point06 TTS: mocked provider and repository; no live requests."""
import asyncio
import json
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from voice_repo_fixture import voice_repo
from app.api.routes import voice
from app.services.voice_tts import MAX_AUDIO_BYTES, synthesize


@pytest.mark.asyncio
async def test_tts_contract():
    def handler(request):
        assert request.url.path == "/v1/text-to-speech/mother123"
        assert request.url.params["output_format"] == "mp3_44100_128"
        assert request.headers["xi-api-key"] == "mock-key"
        assert json.loads(request.content) == {"text": "saved reply", "model_id": "eleven_v4_turbo", "voice_settings": {"speed": 0.85}}
        return httpx.Response(200, headers={"content-type": "audio/mpeg"}, content=b"fake mp3")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert await synthesize(client, "mock-key", "mother123", "saved reply") == b"fake mp3"


@pytest.mark.asyncio
@pytest.mark.parametrize("code,mime,body,expected", [
    (401, "application/json", b"private upstream error", 503),
    (429, "application/json", b"rate limit", 429),
    (500, "application/json", b"error", 503),
    (200, "application/json", b"error", 502),
    (200, "audio/mpeg", b"", 502),
    (200, "audio/mpeg", b"x" * (MAX_AUDIO_BYTES + 1), 502),
], ids=[
    "unauthorized",
    "rate_limited",
    "server_error",
    "invalid_mime",
    "empty_audio",
    "oversized_audio",
])
async def test_bad_provider_response(code, mime, body, expected):
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(code, headers={"content-type": mime}, content=body))) as client:
        with pytest.raises(HTTPException) as error:
            await synthesize(client, "mock-key", "mother123", "saved reply")
    assert error.value.status_code == expected
    assert "private upstream error" not in str(error.value.detail)


@pytest.mark.asyncio
@pytest.mark.parametrize("voice_id,text,expected", [("../bad", "hello", 503), ("mother123", " ", 422), ("mother123", "x" * 651, 422)])
async def test_invalid_input(voice_id, text, expected):
    def fail(request):
        pytest.fail("Unexpected provider call")
    async with httpx.AsyncClient(transport=httpx.MockTransport(fail)) as client:
        with pytest.raises(HTTPException) as error:
            await synthesize(client, "mock-key", voice_id, text)
    assert error.value.status_code == expected


@pytest.mark.parametrize("scenario,expected", [
    ("ok", 200), ("disabled", 503), ("production", 503),
    ("no_key", 503), ("no_voice", 503), ("no_consent", 403),
    ("wrong_owner", 404), ("missing_session", 404), ("paused", 409),
    ("completed", 409), ("unapproved", 409), ("no_reply", 404),
    ("wrong_reply", 404), ("wrong_content", 409), ("extra_text", 422),
    ("no_client", 503),
])
def test_speak_route(monkeypatch, scenario, expected):
    owner, sid, mid = uuid4(), uuid4(), uuid4()
    repo = voice_repo(sid, owner, scenario, mid)
    calls = []


    def provider(request):
        calls.append(json.loads(request.content))
        return httpx.Response(200, headers={"content-type": "audio/mpeg"}, content=b"fake mp3")

    monkeypatch.setattr(voice.settings, "app_env", "production" if scenario == "production" else "development")
    monkeypatch.setattr(voice.settings, "voice_enabled", scenario != "disabled")
    monkeypatch.setattr(voice.settings, "elevenlabs_api_key", "" if scenario == "no_key" else "mock-key")
    monkeypatch.setattr(voice.settings, "elevenlabs_voice_id", "" if scenario == "no_voice" else "mother123")
    monkeypatch.setattr(voice, "_repository", lambda: repo)
    app = FastAPI()
    app.include_router(voice.router)
    app.dependency_overrides[voice.get_current_user] = lambda: {"id": str(owner)}
    upstream = httpx.AsyncClient(transport=httpx.MockTransport(provider))
    if scenario != "no_client":
        app.state.f04_http_client = upstream
    headers = {} if scenario == "no_consent" else {"X-YADOK-Voice-Consent": "1"}
    body = {"client_message_id": str(mid), "content": "student question"}
    if scenario == "extra_text":
        body["text"] = "caller supplied text"
    try:
        with TestClient(app) as client:
            response = client.post(f"/simulation/sessions/{sid}/voice/speak", headers=headers, json=body)
        assert response.status_code == expected
        assert len(calls) == (1 if scenario == "ok" else 0)
        if scenario == "ok":
            assert response.content == b"fake mp3"
            assert response.headers["cache-control"] == "no-store"
            assert calls == [{"text": "saved patient reply", "model_id": "eleven_v4_turbo", "voice_settings": {"speed": 0.85}}]
    finally:
        asyncio.run(upstream.aclose())
