
import pytest
from test_f04_core import FakeModel, FakeRepo
from test_f04_general import part, question, result

from app.ai.f04.service import (
    ChatService,
    literal_history_coverage,
)

CLEAN = "fever \u0623\u0648 shortness of breath"
RAW = "\u202b" + CLEAN + "\u202c"


@pytest.mark.parametrize("spans,expected", [
    ([CLEAN], True),
    ([RAW], True),
    (["fever", "\u0623\u0648 shortness of breath"], True),
    (["fever"], False),
    (["fever and shortness of breath"], False),
    (["fever \u0623\u0648 vomiting"], False),
])
def test_unicode_coverage(spans, expected):
    assert literal_history_coverage(RAW, spans) is expected


@pytest.mark.asyncio
async def test_unicode_question_preserves_original_storage():
    repo = FakeRepo()

    prediction = result([
        part("fever", ["fever__0"], "She has a fever."),
        part(
            "\u0623\u0648 shortness of breath",
            [], "", "unknown"
        )
    ], reply="She has a fever, but I don't know about shortness of breath.")

    model = FakeModel(prediction)

    await ChatService(repo, model).send(
        session_id=repo.session_id,
        user_id=repo.owner,
        request=question(RAW),
    )

    assert model.calls == 1
    assert model.last_messages[-1]["content"] == CLEAN
    assert repo.messages[0].content == RAW
    assert len(repo.events) == 1

@pytest.mark.parametrize(
    "question_text,spans,expected",
    [
        (
            "\u0639\u0646\u062f\u0647\u0627 fever \u0623\u0648 shortness of breath\u061f",
            ["fever", "shortness of breath"],
            True,
        ),
        (
            "fever or shortness of breath?",
            ["fever", "shortness of breath"],
            True,
        ),
        (
            "\u0639\u0646\u062f\u0647\u0627 fever \u0623\u0648 shortness of breath\u061f",
            ["fever"],
            False,
        ),
        (
            "fever or shortness of breath?",
            ["fever"],
            False,
        ),
        (
            "\u0639\u0646\u062f\u0647\u0627 fever \u0623\u0648 shortness of breath\u061f",
            ["fever", "\u0623\u0648 shortness of breath"],
            True,
        ),
    ],
)
def test_or_connector_coverage(question_text, spans, expected):
    assert literal_history_coverage(question_text, spans) is expected
