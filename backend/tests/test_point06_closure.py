from dataclasses import replace
from uuid import uuid4

import httpx
import pytest
from test_f04_core import FakeModel, FakeRepo, blueprint

from app.ai.f04.blueprint import project_history
from app.ai.f04.contracts import SendMessageRequest
from app.ai.f04.provider import ModelSettings, OpenRouterTextModel, ProviderUnavailable
from app.ai.f04.service import ChatService, straightforward_history
from app.services.voice_tts import prepare_tts_text


@pytest.mark.asyncio
async def test_peak_committed_once_with_literal_evidence():
    repo, model = FakeRepo(), FakeModel()
    repo.snapshot.blueprint["history_items"][0]["facts"] = ["The highest temperature measured at home was 38.0 degrees Celsius."]
    service = ChatService(repo, model)
    request = SendMessageRequest(client_message_id=uuid4(), content="الحرارة وصلت كام؟")
    async def send():
        return await service.send(session_id=repo.session_id, user_id=repo.owner, request=request)
    first = await send()
    assert first == await send()
    assert first.reply == "أعلى حرارة في البيت كانت 38 درجة."
    assert first.fact_ids == ["fever__0"] and first.model == "rules:grounded-history"
    assert model.calls == 0 and len(repo.events) == 1


def test_template_abstains_on_qualifiers_and_conflicting_evidence():
    p = project_history(blueprint())
    fact = {"id":"a", "fact":"The highest temperature measured at home was 39.0 degrees Celsius."}
    p = replace(p, facts=(fact,))
    for q in ("الحرارة وصلت كام بعد الدوا؟", "الحرارة وصلت كام وبقالها قد إيه؟", "بنتك عندها كام شهر؟"):
        assert straightforward_history(q, p) is None
    assert straightforward_history("الحرارة وصلت كام", replace(p, facts=(fact, fact))) is None
    assert straightforward_history("الحرارة وصلت كام", replace(p, facts=())) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("question,items,reply,citations", [
    ("السخونية بقالها قد إيه؟", [
        ("onset_duration", "Fever and cough started six days ago."),
        ("chief_complaint", "Fever and cough for six days."),
    ], "بدأت من 6 أيام.", ["onset_duration__0", "chief_complaint__0"]),
    ("عملت كام حفاضة مبلولة في آخر 12 ساعة؟", [
        ("urine_output", "Mother reports four wet diapers during the previous 12 hours."),
    ], "عملت 4 حفاضات مبلولة في آخر 12 ساعة.", ["urine_output__0"]),
])
async def test_additional_questions_use_case_evidence_and_finish_once(question, items, reply, citations):
    repo, model = FakeRepo(), FakeModel()
    repo.snapshot.blueprint["patient"]["sex"] = "female"
    repo.snapshot.blueprint["history_items"] = [
        {"id": category, "category": category, "known": True, "facts": [source]}
        for category, source in items
    ]
    service = ChatService(repo, model)
    req = SendMessageRequest(client_message_id=uuid4(), content=question)
    args = {"session_id": repo.session_id, "user_id": repo.owner, "request": req}
    first = await service.send(**args)
    assert first.reply == reply and first.fact_ids == citations
    assert first == await service.send(**args)
    assert first.model == "rules:grounded-history" and model.calls == 0
    assert len(repo.events) == 1 and len(repo.messages) == 2


@pytest.mark.parametrize("question,category,sources", [
    ("السخونية بقالها قد إيه؟", "fever", ("Fever for four days.", "Fever started five days ago.")),
    ("السخونية بقالها قد إيه؟", "fever", ("No fever for four days.",)),
    ("السخونية بقالها قد إيه؟", "fever", ("Fever started about four days ago.",)),
    ("السخونية بقالها قد إيه؟", "fever", ("Fever started two days ago.",)),
    ("السخونية بقالها قد إيه؟", "fever", ("Fever started fıve days ago.",)),
    ("السخونية بقالها قد إيه؟", "fever", ("Fever for four days.", "She was well until yesterday.")),
    ("السخونية بقالها قد إيه؟", "cough", ("Cough started four days ago.",)),
    ("السخونية بقالها قد إيه؟", "family_history", ("Fever for four days.",)),
    ("السخونية بقالها قد إيه ووصلت كام؟", "fever", ("Fever for four days.",)),
    ("عملت كام حفاضة مبلولة في آخر 24 ساعة؟", "urine_output",
     ("Mother reports four wet diapers during the previous 12 hours.",)),
    ("عملت كام حفاضة مبلولة في آخر 12 ساعة؟", "urine_output",
     ("Mother reports four wet diapers during the previous 12 hours.", "Mother is uncertain about the count.")),
    ("عملت كام حفاضة مبلولة في آخر 12 ساعة؟", "urine_output",
     ("Mother reports about four wet diapers during the previous 12 hours.",)),
    ("عملت كام حفاضة مبلولة في آخر 12 ساعة؟", "family_history",
     ("Mother reports four wet diapers during the previous 12 hours.",)),
])
def test_additional_questions_abstain(question, category, sources):
    case = blueprint()
    case["patient"]["sex"] = "female"
    case["history_items"] = [{"id": "observation", "category": category, "known": True, "facts": sources}]
    assert straightforward_history(question, project_history(case)) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("failure,expected", [(httpx.ConnectTimeout,2),(httpx.ReadTimeout,1),(httpx.WriteError,1)])
async def test_retry_only_before_transmission(failure, expected):
    calls = []
    def fail(request):
        calls.append(request.content)
        raise failure("fixture")
    async with httpx.AsyncClient(transport=httpx.MockTransport(fail)) as client:
        with pytest.raises(ProviderUnavailable):
            await OpenRouterTextModel(ModelSettings("fixture"),client).generate(messages=[],allowed_fact_ids=[],session_key="fixture")
    assert len(calls) == expected and len(set(calls)) == 1


@pytest.mark.parametrize("text,expected", [
    ("بتاخد نفسها", "بِتاخُد نَفَسْها"), ("مش فاكرة", "مِش فاكْرَة"),
    ("تسعة وتلاتين درجة", "تِسْعَة وَتَلاتِين دَرَجَة"), ("تمنتاشر شهر", "تَمَنْتاشَر شَهْر"),
    ("نفسها تلعب", "نفسها تلعب"),
])
def test_contextual_speech_rendering(text,expected):
    assert prepare_tts_text(text) == expected


@pytest.mark.parametrize("source,spoken", [
    ("ونفسها بقى تقيل، وفيه سحب خفيف تحت الضلوع مع كل نفس.",
     "ونَفَسْها بقى تقيل، وفيه سَحْب خفيف تحت الضُّلوع مع كل نَفَس."),
    ("مش متأكدة إذا كان فيه سحب بين الضلوع.", "مِش مِتأكْدَة إذا كان فيه سَحْب بين الضُّلوع."),
    ("نفسها تلعب بعد سحب العينة.", "نفسها تلعب بعد سحب العينة."),
    ("شد بسيط تحت الضلوع وهي بتتنفس.", "شَدّ بسيط تحت الضُّلوع وهي بِتِتْنَفِّس."),
    ("الحرارة وصلت ٣٩ وبتنزل شوية.", "الحرارة وصلت تِسْعَة وَتَلاتِين، وبتنزل شوية."),
    ("الحرارة وصلت ٣٩٫٥ وبتنزل شوية.", "الحرارة وصلت ٣٩٫٥ وبتنزل شوية."),
    ("من ٤ ساعات، مش من ٤٫٥ ساعات.", "من أَرْبَع ساعات، مش من ٤٫٥ ساعات."),
])
def test_delivery_depends_on_clause_context(source, spoken):
    assert prepare_tts_text(source) == spoken
    assert prepare_tts_text(spoken) == spoken


def test_maternal_greeting_is_brief_without_swallowing_a_clinical_question():
    from app.ai.f04.service import safe_greeting_reply
    assert safe_greeting_reply("عاملة إيه يا مدام؟", arabic=True) == "الحمد لله يا دكتور."
    assert safe_greeting_reply("عاملة إيه يا مدام؟ وبنتك حرارتها كام؟", arabic=True) is None
