"""Point 06 transactions against the suite's isolated loopback PostgreSQL fixture."""
import asyncio
import json
import logging
import math
import re
from datetime import UTC, datetime, timedelta
from statistics import median
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from pg_evidence import bypass_triggers, purge_approvals, receipt
from sqlalchemy import select, text
from test_f03_postgres_integration import pg as pg_fixture  # noqa: F401
from test_f04_core import FakeModel, blueprint, history_prediction

from app.ai.f04.contracts import SendMessageRequest
from app.ai.f04.postgres_repository import PostgresChatRepository
from app.ai.f04.service import ChatService
from app.api.routes import patient_chat, voice
from app.core.config import settings
from app.models.case import CaseVersion, ClinicalCase
from app.models.case_review import CaseReviewApproval
from app.models.simulation_action_request import SimulationActionRequestModel
from app.models.simulation_session import SimulationSessionModel


@pytest.fixture
def case_session(pg_fixture):  # noqa: F811
    service, owner, stranger, _ = pg_fixture
    case = blueprint()
    with service.session_factory.begin() as db:
        catalog = ClinicalCase(case_code=str(uuid4()))
        db.add(catalog)
        db.flush()
        version = CaseVersion(case_id=catalog.id, version_number=1, blueprint=case, published_at=datetime.now(UTC))
        db.add(version)
        db.flush()
        version_id = version.id
        db.add(CaseReviewApproval(
            case_version_id=version_id, reviewer_user_id=uuid4(), reviewer_name="Test reviewer",
            evidence_reference="test-evidence", blueprint_sha256=receipt(case),
        ))
        catalog_id = catalog.id
    session = service.create(owner, case, str(version_id))
    sid = UUID(session.session_id)
    try:
        yield PostgresChatRepository(service.session_factory), sid, UUID(owner), UUID(stranger)
    finally:
        with service.session_factory.begin() as db:
            db.delete(db.get(SimulationSessionModel, sid))
            db.flush()
            purge_approvals(db, [version_id])
            db.delete(db.get(CaseVersion, version_id))
            db.flush()
            db.delete(db.get(ClinicalCase, catalog_id))


@pytest.mark.asyncio
async def test_token_limit_concurrent_and_lifecycle(case_session):
    repo, sid, owner, stranger = case_session
    with pytest.raises(HTTPException) as denied:
        await repo.authorize_voice(sid, stranger, issue_token=True)
    assert denied.value.status_code == 404
    results = await asyncio.gather(*(repo.authorize_voice(sid, owner, issue_token=True) for _ in range(9)),
                                   return_exceptions=True)
    assert results.count(None) == 6
    assert [r.status_code for r in results if r is not None] == [429] * 3
    with repo.factory.begin() as db:
        record = db.scalars(select(SimulationActionRequestModel).where(SimulationActionRequestModel.session_id == sid)).one()
        assert list(record.response_json) == ["issued"]
        record.response_json = {"issued": [datetime.now(UTC).timestamp() - 61] * 6}
    await repo.authorize_voice(sid, owner, issue_token=True)
    with repo.factory.begin() as db:
        row = db.get(SimulationSessionModel, sid)
        row.created_at = datetime.now(UTC) - timedelta(minutes=2)
        row.state_json = {**row.state_json, "mode": "test", "duration_minutes": 1}
    with pytest.raises(HTTPException) as expired:
        await repo.authorize_voice(sid, owner, issue_token=True)
    assert expired.value.detail["code"] == "TIME_LIMIT_REACHED"


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["owner", "version", "lease", "expired", "paused", "approval"])
async def test_commit_rechecks_after_model_call(case_session, mutation):
    repo, sid, owner, stranger = case_session
    request = SendMessageRequest(client_message_id=uuid4(), content="هل عنده سخونية؟")

    class ChangeDuringGeneration(FakeModel):
        async def generate(self, **kwargs):
            # A second connection must be able to lock and update the session during inference.
            with repo.factory.begin() as db:
                row = db.get(SimulationSessionModel, sid, with_for_update={"nowait": True})
                if mutation == "owner":
                    row.user_id = stranger
                elif mutation == "version":
                    row.case_version_id = None
                elif mutation == "paused":
                    row.is_paused = True
                elif mutation == "approval":
                    # A legacy approval that certifies nothing (the only way certification can be lost).
                    bypass_triggers(db)
                    db.execute(
                        text("UPDATE case_review_approvals SET snapshot_sha256 = NULL WHERE case_version_id = :v"),
                        {"v": row.case_version_id},
                    )
                else:
                    record = db.get(SimulationActionRequestModel, (sid, request.client_message_id))
                    change = {"lease_token": "replacement"} if mutation == "lease" else {"expires_at": datetime.now(UTC).isoformat()}
                    record.response_json = {**record.response_json, **change}
            return await super().generate(**kwargs)

    with pytest.raises(HTTPException) as exc:
        await ChatService(repo, ChangeDuringGeneration()).send(session_id=sid, user_id=owner, request=request)
    assert exc.value.status_code == (404 if mutation == "owner" else 409)
    assert await repo.list_messages(session_id=sid, limit=10) == []


@pytest.mark.asyncio
async def test_duplicate_id_and_identical_replies_survive_history_reload(case_session):
    repo, sid, owner, _ = case_session
    model = FakeModel()
    service = ChatService(repo, model)
    q = "هل عنده سخونية؟"
    request = SendMessageRequest(client_message_id=uuid4(), content=q)
    async def send():
        return await service.send(session_id=sid, user_id=owner, request=request)
    races = await asyncio.gather(send(), send(), return_exceptions=True)
    assert model.calls == 1
    assert all(not isinstance(r, Exception) or isinstance(r, HTTPException) and r.status_code == 409 for r in races)
    first = await send()
    assert model.calls == 1
    second = await service.send(session_id=sid, user_id=owner, request=SendMessageRequest(client_message_id=uuid4(), content=q))
    history = await repo.list_messages(session_id=sid, limit=10)
    assert [r.client_message_id for r in history] == [first.client_message_id]*2 + [second.client_message_id]*2
    assert first.reply == second.reply and first.client_message_id != second.client_message_id
    assert len(repo.pg.load(str(owner), str(sid)).events) == 5
    with pytest.raises(HTTPException) as exc:
        await repo.find_completed_reply(session_id=sid, client_message_id=request.client_message_id, content="different")
    assert exc.value.status_code == 409


@pytest.mark.asyncio
async def test_correlated_stage_measurements(case_session, monkeypatch, caplog):
    """Exercise auth -> validated commit -> speak lookup on 20 isolated PG turns."""
    repo, sid, owner, _ = case_session
    app = FastAPI()
    app.include_router(patient_chat.router)
    app.include_router(voice.router)
    for module in (patient_chat, voice):
        monkeypatch.setattr(module, "_repository", lambda: repo)
    for key, value in {"supabase_url":"https://auth.invalid", "supabase_key":"fixture", "openrouter_api_key":"fixture",
                       "elevenlabs_api_key":"fixture", "elevenlabs_voice_id":"fixture", "voice_enabled":True}.items():
        monkeypatch.setattr(settings, key, value)
    def upstream(req):
        if req.url.host == "auth.invalid":
            return httpx.Response(200, json={"id":str(owner)})
        if req.url.host == "openrouter.ai":
            mock = FakeModel().answer.model_dump_json()
            return httpx.Response(200, json={"model":"openai/gpt-6-luna","choices":[{"message":{"content":mock}}]})
        assert req.url.host == "api.elevenlabs.io" and req.url.path.endswith("/stream")
        return httpx.Response(200, headers={"content-type":"audio/mpeg"}, content=b"fixture")
    samples = {}
    caplog.set_level(logging.INFO, logger="uvicorn.error")
    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as transport, \
               httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        app.state.f04_http_client = app.state.yadok_auth_http_client = transport
        for _ in range(20):
            mid = str(uuid4())
            payload = {"client_message_id":mid,"content":"هل عنده سخونية؟"}
            headers = {"Authorization":"Bearer fixture", "X-YADOK-Voice-Consent":"1", "X-YADOK-Turn-ID":mid}
            base = f"/simulation/sessions/{sid}"
            saved = await client.post(base + "/messages", headers=headers, json=payload)
            assert saved.status_code == 200 and saved.json()["request_id"] == mid
            response = await client.post(base + "/voice/speak?stream_audio=true", headers=headers, json=payload)
            assert response.status_code == 200
            for record in caplog.records:
                msg = record.getMessage()
                if record.name != "uvicorn.error" or "stage=" not in msg:
                    continue
                assert mid in msg and payload["content"] not in msg
                m = re.search(r"stage=(\w+) ms=([\d.]+)", msg)
                samples.setdefault(m[1], []).append(float(m[2]))
            caplog.clear()
    for stage in ("authentication","db_session","db_reserve","db_context_from_reservation","llm","db_finish","speak_lookup","tts_first_chunk"):
        assert len(samples[stage]) == (40 if stage == "authentication" else 20)
    print("Offline stage milliseconds", json.dumps({k:{"n":len(v), "p50":round(median(v), 2),
          "p95":sorted(v)[math.ceil(.95*len(v))-1]} for k,v in samples.items()}))


@pytest.mark.asyncio
async def test_submitted_student_words_survive_reload_and_retry(case_session):
    repo, sid, owner, _ = case_session
    question = "آه،  يا عمها كم سنة؟"
    model = FakeModel(history_prediction(question, "مش عارفة.", [], state="unknown"))
    service = ChatService(repo, model)
    request = SendMessageRequest(client_message_id=uuid4(), content=question)
    args = {"session_id": sid, "user_id": owner, "request": request}
    assert await service.send(**args) == await service.send(**args)
    history = await repo.list_messages(session_id=sid, limit=10)
    assert [(r.content, r.client_message_id) for r in history if r.role == "student"] == [(question, request.client_message_id)]
    assert model.calls == 1


@pytest.mark.asyncio
async def test_pending_and_quota_do_not_block_committed_retry(case_session, monkeypatch):
    repo, sid, owner, _ = case_session
    snapshot = await repo.get_session(sid)
    first = uuid4()
    async def reserve(mid):
        return await repo.reserve_message(session_id=sid, client_message_id=mid, content="fixture", snapshot=snapshot)
    claim = await reserve(first)
    with pytest.raises(HTTPException) as concurrent:
        await reserve(uuid4())
    assert concurrent.value.detail["code"] == "MESSAGE_IN_PROGRESS"
    await repo.release_reservation(session_id=sid, client_message_id=first, lease_token=claim.lease_token)
    monkeypatch.setattr("app.ai.f04.postgres_repository.MAX_QUESTIONS_PER_SESSION", 1)
    service = ChatService(repo, FakeModel())
    request = SendMessageRequest(client_message_id=first, content="هل عنده سخونية؟")
    accepted = await service.send(session_id=sid, user_id=owner, request=request)
    assert await service.send(session_id=sid, user_id=owner, request=request) == accepted
    with pytest.raises(HTTPException) as full:
        await reserve(uuid4())
    assert full.value.detail["code"] == "CHAT_LIMIT_REACHED"
