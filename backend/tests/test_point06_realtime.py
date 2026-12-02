import json
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_f04_general import FakeModel, FakeRepo, case_items, part, question, result
from voice_repo_fixture import voice_repo

from app.ai.f04.provider import InvalidModelOutput, ModelSettings, OpenRouterTextModel
from app.ai.f04.service import ChatService
from app.api.routes import voice
from app.services.voice_tts import prepare_tts_text


@pytest.mark.parametrize("scenario,expected", [
    ("ok", 200), ("no_consent", 403), ("unsigned", 401), ("wrong_owner", 404),
    ("paused", 409), ("completed", 409), ("unapproved", 409), ("disabled", 503),
    ("production", 503), ("provider_failure", 503), ("provider_timeout", 503), ("bad_json", 503),
])
def test_single_use_token_boundary(monkeypatch, scenario, expected):
    sid, owner = uuid4(), uuid4()
    repo = voice_repo(sid, owner, scenario)
    app = FastAPI()
    app.include_router(voice.router)
    if scenario != "unsigned":
        app.dependency_overrides[voice.get_current_user] = lambda: {"id": str(owner)}
    monkeypatch.setattr(voice, "_repository", lambda: repo)
    monkeypatch.setattr(voice.settings, "app_env", "production" if scenario == "production" else "development")
    monkeypatch.setattr(voice.settings, "voice_enabled", scenario != "disabled")
    monkeypatch.setattr(voice.settings, "elevenlabs_api_key", "fixture-issuer")
    calls = []
    def provider(request):
        calls.append(1)
        assert request.url.path == "/v1/single-use-token/realtime_scribe"
        assert dict(request.url.params) == {"max_session_duration_seconds": "45"}
        assert request.headers["xi-api-key"] == "fixture-issuer"
        if scenario == "provider_timeout":
            raise TimeoutError
        if scenario == "provider_failure":
            return httpx.Response(401, text="internal fixture error")
        return httpx.Response(200, json={} if scenario == "bad_json" else {"token": "synthetic-single-use"})
    app.state.f04_http_client = httpx.AsyncClient(transport=httpx.MockTransport(provider))
    try:
        with TestClient(app) as client:
            res = client.post(f"/simulation/sessions/{sid}/voice/realtime-token",
                              headers={} if scenario == "no_consent" else {"X-YADOK-Voice-Consent": "1"})
        assert res.status_code == expected
        assert len(calls) == int(scenario in {"ok", "bad_json", "provider_failure", "provider_timeout"})
        assert "internal fixture error" not in res.text and "fixture-issuer" not in res.text
        if expected == 200:
            assert res.headers["cache-control"] == "no-store"
            assert res.json() == {"token": "synthetic-single-use"}
    finally:
        import asyncio
        asyncio.run(app.state.f04_http_client.aclose())


@pytest.mark.parametrize("source,expected", [
    ("حرارتها ٣٩.", "حرارتها تِسْعَة وَتَلاتِين."),
    ("حرارتها كانت 39", "حَرارْتَها كانِت تِسْعَة وَتَلاتِين"),
    ("السخونية وصلت لـ٣٩ درجة", "السُّخُونِيَّة وصلت لـ تِسْعَة وَتَلاتِين دَرَجَة"),
    ("عمرها ١٨ شهر", "عمرها تَمَنْتاشَر شَهْر"),
    ("نفسها تلعب", "نفسها تلعب"), ("نفسها سريع", "نَفَسْها سَرِيع"),
    ("الكحة مع سخونية", "الكُحَّة مع سُخُونِيَّة"),
    ("باراسيتامول ٢٫٥ mg", "باراسِيتامُول ٢٫٥ mg"),
    ("٣٨ – ٣٩ درجة", "٣٨ – ٣٩ درجة"), ("٣٨ إلى ٣٩ درجة", "٣٨ إلى ٣٩ درجة"),
    ("− ٣٩ درجة", "− ٣٩ درجة"), ("١/٢ ساعة", "١/٢ ساعة"),
    ("code39، 39", "code39، 39"), ("٣٩٫٢٥ درجة", "٣٩٫٢٥ درجة"),
])
def test_speech_context(source, expected):
    assert prepare_tts_text(source) == expected
    assert prepare_tts_text(expected) == expected


@pytest.mark.parametrize("digits", ["39", "٣٩", "٣٩."])
def test_bare_temperature_requires_verified_single_property_question(digits):
    from app.services.voice_tts import is_temperature_question
    for q in ("الحرارة وصلت كام؟", "what was her temperature?"):
        assert prepare_tts_text(digits, temperature_answer=is_temperature_question(q)) == "تِسْعَة وَتَلاتِين" + ("." if digits.endswith(".") else "")
    for q in ("جرعة الدوا كام؟", "الحرارة وصلت كام والجرعة كام؟"):
        assert prepare_tts_text(digits, temperature_answer=is_temperature_question(q)) == digits


def test_every_local_pronunciation_rule_preserves_letters_and_punctuation():
    import re

    from app.services.voice_tts import _SPEECH_PHRASES
    for source in _SPEECH_PHRASES:
        spoken = prepare_tts_text(source)
        assert re.sub(r"[\u064b-\u0652]", "", spoken) == source
        assert prepare_tts_text(spoken) == spoken


@pytest.mark.asyncio
async def test_allergies_and_specific_exposure_are_distinct():
    repo = FakeRepo()
    repo.snapshot.blueprint["history_items"] = case_items([("allergy", ["No known drug allergies."])])
    clinical = "على حد علمي مفيش حساسية معروفة، بس مش فاكرة إذا كانت خدت بنسلين قبل كده."
    model = FakeModel(result([
        part("عندها حساسية معروفة", ["allergy__0"], "على حد علمي مفيش حساسية معروفة."),
        part("خدت بنسلين قبل كده", [], "", "unknown"),
    ], reply=clinical))
    saved = await ChatService(repo, model).send(session_id=repo.session_id, user_id=repo.owner,
        request=question("عندها حساسية معروفة وخدت بنسلين قبل كده؟"))
    assert (saved.answerability, saved.fact_ids, saved.reply) == ("partial", ["allergy__0"], clinical)
    assert "exposure, tolerance or a reaction" in model.last_messages[0]["content"]


@pytest.mark.asyncio
async def test_wrong_model_rejected_even_with_valid_json(monkeypatch):
    monkeypatch.setenv("YA_DOK_F04_LOW_REASONING", "1")
    def provider(request):
        payload = json.loads(request.content)
        assert payload["model"] == "openai/gpt-6-luna"
        assert "reasoning" not in payload and "models" not in payload and "sort" not in payload["provider"]
        return httpx.Response(200, json={"model":"other", "choices":[{"message":{"content":json.dumps(
            {"intent":"other","parts":[],"fact_ids":[],"answerability":"not_applicable","reply":"Hi"})}}]})
    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
        with pytest.raises(InvalidModelOutput, match="model identity"):
            await OpenRouterTextModel(ModelSettings("fixture"), client).generate(messages=[], allowed_fact_ids=[], session_key="fixture")


@pytest.mark.asyncio
@pytest.mark.parametrize("mixed", [False, True])
async def test_general_allergy_fact_cannot_certify_a_named_drug(mixed):
    repo = FakeRepo()
    repo.snapshot.blueprint["history_items"] = case_items([("allergy", ["No known drug allergies."])])
    if mixed:
        q = "عندها حساسية معروفة وخدت بنسلين قبل كده؟"
        prediction = result([part("عندها حساسية معروفة", ["allergy__0"], "مفيش حساسية معروفة."),
                             part("خدت بنسلين قبل كده", [], "", "unknown")],
                            reply="مش فاكرة إذا خدت بنسلين، بس معندهاش حساسية من البنسلين.")
    else:
        q = "عندها حساسية من البنسلين؟"
        prediction = result([part(q, ["allergy__0"], "معندهاش حساسية من البنسلين.")])
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as exc:
        await ChatService(repo, FakeModel(prediction)).send(session_id=repo.session_id, user_id=repo.owner, request=question(q))
    assert exc.value.detail["code"] == "AI_RESPONSE_REJECTED" and not repo.events
