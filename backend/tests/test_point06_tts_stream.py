"""Offline regression tests for streaming the already-validated patient reply."""
import json

import httpx
import pytest
from fastapi import HTTPException
from starlette.requests import ClientDisconnect

from app.services import voice_tts as tts


class FakeAudio(httpx.AsyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks
        self.read_count = 0
        self.closed = False

    async def __aiter__(self):
        for chunk in self.chunks:
            self.read_count += 1
            yield chunk

    async def aclose(self):
        self.closed = True


@pytest.mark.asyncio
async def test_first_audio_chunk_without_buffering_all():
    audio = FakeAudio([b"first", b"second", b"third"])
    original = "\u0643\u062d\u0629"
    def handler(request):
        assert request.url.path.endswith("/mother123/stream")
        assert request.url.params["output_format"] == "mp3_44100_128"
        assert json.loads(request.content) == {
            "text": "\u0643\u064f\u062d\u0651\u064e\u0629",
            "model_id": "eleven_v4_turbo", "voice_settings": {"speed": 0.85},
        }
        return httpx.Response(200, headers={"content-type": "audio/mpeg"}, stream=audio)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        response = await tts.synthesize_stream(client, "mock-key", "mother123", original)
        assert audio.read_count == 1
        assert not audio.closed
        assert response.media_type == "audio/mpeg"
        parts = [chunk async for chunk in response.body_iterator]
        assert parts == [b"first", b"second", b"third"]
        assert audio.closed
        assert original == "\u0643\u062d\u0629"


@pytest.mark.parametrize("status,mime,chunks,expected", [
    (429, "application/json", [b"error"], 429),
    (402, "application/json", [b"error"], 503),
    (200, "application/json", [b"error"], 502),
    (200, "audio/mpeg", [], 502),
])
@pytest.mark.asyncio
async def test_provider_failure_before_stream_headers(status, mime, chunks, expected):
    audio = FakeAudio(chunks)
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(status, headers={"content-type": mime}, stream=audio)
    )) as client:
        with pytest.raises(HTTPException) as exc:
            await tts.synthesize_stream(client, "mock-key", "mother123", "saved reply")
        assert exc.value.status_code == expected
        assert audio.closed


@pytest.mark.asyncio
async def test_disconnect_closes_upstream_even_before_body():
    audio = FakeAudio([b"first", b"second"])
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, headers={"content-type": "audio/mpeg"}, stream=audio)
    )) as client:
        response = await tts.synthesize_stream(client, "mock-key", "mother123", "saved reply")
        async def receive():
            return {"type": "http.disconnect"}
        async def send(message):
            raise OSError("client disconnected")
        with pytest.raises((ClientDisconnect, OSError)):
            await response({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send)
        assert audio.closed


@pytest.mark.asyncio
async def test_stream_size_limit(monkeypatch):
    monkeypatch.setattr(tts, "MAX_AUDIO_BYTES", 5)
    audio = FakeAudio([b"first", b"second"])
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, headers={"content-type": "audio/mpeg"}, stream=audio)
    )) as client:
        response = await tts.synthesize_stream(client, "mock-key", "mother123", "saved reply")
        assert await anext(response.body_iterator) == b"first"
        with pytest.raises(RuntimeError):
            await anext(response.body_iterator)
        assert audio.closed
