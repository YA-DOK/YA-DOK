from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from test_f04_core import FakeModel, FakeRepo, call

from app.ai.f04.contracts import StoredMessage
from app.ai.f04.postgres_repository import _chat_messages
from app.ai.f04.service import ChatService
from app.core import security


@pytest.mark.asyncio
async def test_auth_pool_validates_each_token_and_fails_closed(monkeypatch):
    monkeypatch.setattr(security.settings, "supabase_url", "https://example.invalid")
    monkeypatch.setattr(security.settings, "supabase_key", "mock-key")
    seen = []
    def handler(request):
        seen.append(request.headers["Authorization"])
        assert request.url.path == "/auth/v1/user"
        assert request.headers["apikey"] == "mock-key"
        if request.headers["Authorization"] == "Bearer bad":
            return httpx.Response(401, json={})
        return httpx.Response(200, json={"id": "fake-user"})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(yadok_auth_http_client=client)))
        for token in ("one", "two"):
            user = await security.get_current_user(HTTPAuthorizationCredentials(scheme="Bearer", credentials=token), request=request)
            assert user["id"] == "fake-user"
        with pytest.raises(HTTPException) as exc:
            await security.get_current_user(HTTPAuthorizationCredentials(scheme="Bearer", credentials="bad"), request=request)
        assert exc.value.status_code == 401
        with pytest.raises(HTTPException) as exc:
            await security.get_current_user(None, request=request)
        assert exc.value.status_code == 401
        assert not client.is_closed
    assert seen == ["Bearer one", "Bearer two", "Bearer bad"]


def test_history_snapshot_order_and_filtering():
    row = SimpleNamespace(state_json={"messages": [
        {"action":"patient_question", "content":"one"},
        {"action":"exam", "content":"private"},
        {"action":"patient_response", "content":"two"},
        {"action":"patient_question", "content":"x"*1100},
    ]})
    result = _chat_messages(row, 2)
    assert [(x.role, x.content) for x in result] == [("patient", "two"), ("student", "x"*1000)]


@pytest.mark.asyncio
@pytest.mark.parametrize("history", [(), (StoredMessage(role="student", content="Previous question"),)])
async def test_context_from_reservation_avoids_separate_query(history):
    class Repo(FakeRepo):
        async def reserve_message(self, **kwargs):
            return replace(await super().reserve_message(**kwargs), recent_context=history)
        async def recent_messages(self, *args, **kwargs):
            raise AssertionError("Unexpected context round-trip")
    repo, model = Repo(), FakeModel()
    reply = await ChatService(repo, model).send(session_id=repo.session_id, user_id=repo.owner, request=call(repo))
    assert reply.fact_ids == ["fever__0"]
    assert len(repo.events) == 1
    assert model.calls == 1
    assert len(model.last_messages) == 3 + len(history)
    if history:
        assert model.last_messages[-2]["content"] == history[0].content
