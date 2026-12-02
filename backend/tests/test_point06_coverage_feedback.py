import json
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.ai.f04.contracts import PatientChatResult, QuestionPart, SendMessageRequest
from app.ai.f04.service import ChatService, literal_history_coverage
from test_f04_core import FakeRepo, FakeModel


@pytest.mark.parametrize("question,spans,expected", [
    ("إزيك يا مدام، ممكن تحكيلي بنتك مالها؟", ["بنتك مالها"], True),
    ("طب معلش ممكن تقوليلي السخونية بدأت إمتى؟", ["السخونية بدأت إمتى"], True),
    ("لو سمحتي يا مدام الكحة ناشفة ولا ببلغم؟", ["الكحة ناشفة ولا ببلغم"], True),
    ("صباح الخير، عندها سخونية؟", ["عندها سخونية"], True),
    ("طب معلش السخونية بدأت امتى والكحة ناشفة؟", ["السخونية بدأت امتى"], False),
    ("إزيك يا مدام، السخونية بدأت امتى والكحة ناشفة؟", ["الكحة ناشفة"], False),
    ("طب السخونية بدأت امتى ولا من امبارح؟", ["السخونية بدأت امتى"], False),
    ("طب السخونية بدأت امتى والكحة ناشفة؟", ["السخونية بدأت امتى", "الكحة ببلغم"], False),
    ("معلش ممكن تحكيلي بنتك مالها؟", ["بنتك مالها", "عندها حساسية"], False),
    ("طب معلش", ["معلش"], True),
])
def test_bounded_conversation_wrappers(question, spans, expected):
    assert literal_history_coverage(question, spans) is expected


@pytest.mark.asyncio
async def test_repair_receives_previous_spans_without_bypassing_validator():
    repo = FakeRepo()
    question = "السخونية بدأت امتى والكحة ناشفة؟"
    missing = QuestionPart(span="الكحة ناشفة", answerability="answered",
                           fact_ids=["cough__0"], reply="الكحة ناشفة.")
    first = PatientChatResult(intent="history_question", answerability="answered",
                              fact_ids=["cough__0"], reply="الكحة ناشفة.", parts=[missing])
    fever = QuestionPart(span="السخونية بدأت امتى", answerability="answered",
                         fact_ids=["fever__0"], reply="بدأت من يومين.")
    second = PatientChatResult(intent="history_question", answerability="answered",
                               fact_ids=["fever__0", "cough__0"],
                               reply="السخونية بدأت من يومين والكحة ناشفة.", parts=[fever, missing])
    class RepairModel(FakeModel):
        async def generate(self, **kwargs):
            self.answer = first if self.calls == 0 else second
            return await super().generate(**kwargs)
    model = RepairModel()
    result = await ChatService(repo, model).send(session_id=repo.session_id, user_id=repo.owner,
                   request=SendMessageRequest(client_message_id=uuid4(), content=question))
    assert model.calls == 2
    assert len(repo.events) == 1
    assert set(result.fact_ids) == {"fever__0", "cough__0"}
    assert model.last_messages[-1]["content"] == question
    data = model.last_messages[-2]["content"].split(": ", 1)[1]
    assert json.loads(data) == [missing.span]


@pytest.mark.asyncio
async def test_repair_still_rejects_missing_clinical_property():
    repo = FakeRepo()
    missing = QuestionPart(span="الكحة ناشفة", answerability="answered",
                           fact_ids=["cough__0"], reply="الكحة ناشفة.")
    model = FakeModel(PatientChatResult(intent="history_question", answerability="answered",
                      fact_ids=["cough__0"], reply="الكحة ناشفة.", parts=[missing]))
    with pytest.raises(HTTPException) as exc:
        await ChatService(repo, model).send(session_id=repo.session_id, user_id=repo.owner,
           request=SendMessageRequest(client_message_id=uuid4(), content="السخونية بدأت امتى والكحة ناشفة؟"))
    assert exc.value.status_code == 503
    assert model.calls == 2
    assert not repo.events and not repo.reserved
