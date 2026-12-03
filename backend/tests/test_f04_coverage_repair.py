
import pytest
from fastapi import HTTPException
from test_f04_core import FakeModel, FakeRepo, history_prediction
from test_f04_general import part, question, result

from app.ai.f04.contracts import PatientChatResult
from app.ai.f04.service import ChatService


class SequenceModel(FakeModel):
    def __init__(self, answers):
        super().__init__()
        self.answers = iter(answers)

    async def generate(self, **kwargs):
        self.answer = next(self.answers)
        return await super().generate(**kwargs)


@pytest.mark.asyncio
async def test_repair_paraphrased_span():
    repo = FakeRepo()
    q = question("When did the fever start?")
    bad = history_prediction(
        "Fever duration", "Two days ago.", ["fever__0"]
    )
    good = history_prediction(
        q.content, "Two days ago.", ["fever__0"]
    )
    model = SequenceModel([bad, good])

    reply = await ChatService(repo, model).send(
        session_id=repo.session_id,
        user_id=repo.owner,
        request=q,
    )

    assert reply.reply == good.reply
    assert model.calls == 2
    assert len(repo.events) == 1


@pytest.mark.asyncio
async def test_repair_missing_second_question():
    repo = FakeRepo()
    q = question("Any fever and cough?")
    bad = result([
        part("Any fever", ["fever__0"], "Yes.")
    ])
    good = result([
        part("Any fever", ["fever__0"], "Yes."),
        part("cough", ["cough__0"], "A dry cough.")
    ])

    model = SequenceModel([bad, good])

    await ChatService(repo, model).send(
        session_id=repo.session_id,
        user_id=repo.owner,
        request=q,
    )

    assert model.calls == 2
    assert len(repo.events) == 1


@pytest.mark.parametrize("failure_type", [
    "incomplete",
    "diagnosis_leak",
    "unsupported_number",
    "intent_bypass",
])
@pytest.mark.asyncio
async def test_repair_cannot_bypass_guards(failure_type):
    repo = FakeRepo()
    q = question("When did the fever start?")
    bad = history_prediction(
        "Fever duration", "Two days ago.", ["fever__0"]
    )

    alternatives = {
        "incomplete": bad,
        "diagnosis_leak": history_prediction(
            q.content, "Pneumonia.", ["fever__0"]
        ),
        "unsupported_number": history_prediction(
            q.content, "99 days ago.", ["fever__0"]
        ),
        "intent_bypass": PatientChatResult(
            intent="other", answerability="not_applicable",
            fact_ids=[], parts=[], reply="Hello."
        ),
    }

    model = SequenceModel([bad, alternatives[failure_type]])

    with pytest.raises(HTTPException):
        await ChatService(repo, model).send(
            session_id=repo.session_id,
            user_id=repo.owner,
            request=q,
        )

    assert model.calls == 2
    assert not repo.events
    assert not repo.reserved
