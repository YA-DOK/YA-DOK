"""Patient replies follow the student's language, and compound name questions verify.

Decision (2026-12-18): English -> English; Arabic, Arabizi or mixed -> Egyptian Arabic.
"""
from __future__ import annotations

from uuid import uuid4

import pytest
from test_f04_core import FakeModel, FakeRepo, blueprint

from app.ai.f04.blueprint import project_history
from app.ai.f04.contracts import PatientChatResult, QuestionPart, SendMessageRequest
from app.ai.f04.service import ChatService, student_reply_language, validate_prediction


def question(text: str) -> SendMessageRequest:
    return SendMessageRequest(client_message_id=uuid4(), content=text)


@pytest.mark.parametrize("text,expected", [
    ("What brings you here today?", "en"),
    ("How long has she had the fever?", "en"),
    ("Is her SpO2 low? Any H1N1 contacts? Second or 2nd episode?", "en"),
    ("Did she get 5mg of anything? Any 3d echo or 7yo siblings?", "en"),
    ("بدأت إمتى وبتزيد ولا لأ؟", "ar"),
    ("عندها fever من امتى؟", "ar"),
    ("ezay el so5ona?", "ar"),
    ("3ndha ka7a?", "ar"),
    ("bentek 3amla eh?", "ar"),
    ("39", "ar"),  # nothing language-bearing: case default (ar-EG)
])
def test_student_reply_language(text, expected):
    assert student_reply_language(text, case_language="ar-EG") == expected


def test_digits_only_follow_an_english_case():
    assert student_reply_language("39", case_language="en") == "en"


@pytest.mark.asyncio
async def test_english_question_gets_english_policy_on_arabic_case():
    repo = FakeRepo()
    model = FakeModel(PatientChatResult(
        intent="history_question", answerability="answered", fact_ids=["fever__0"],
        parts=[QuestionPart(span="Does he have a fever?", answerability="answered",
                            fact_ids=["fever__0"], reply="Yes, it started two days ago.")],
        reply="Yes, the fever started two days ago, doctor.",
    ))
    r = await ChatService(repo, model).send(
        session_id=repo.session_id, user_id=repo.owner, request=question("Does he have a fever?"))
    assert r.reply == "Yes, the fever started two days ago, doctor."
    system = model.last_messages[0]["content"]
    assert "natural, brief English" in system
    assert "REPLY LANGUAGE" in system
    assert "Egyptian speech" not in system


@pytest.mark.asyncio
async def test_arabic_question_keeps_egyptian_policy():
    repo, model = FakeRepo(), FakeModel()
    await ChatService(repo, model).send(
        session_id=repo.session_id, user_id=repo.owner, request=question("هل عنده سخونية؟"))
    system = model.last_messages[0]["content"]
    assert "Egyptian Arabic" in system
    assert "REPLY LANGUAGE" not in system


@pytest.mark.asyncio
async def test_english_clinical_redirect_is_english():
    repo = FakeRepo()
    model = FakeModel(PatientChatResult(
        intent="diagnosis_attempt", answerability="not_applicable", fact_ids=[], parts=[], reply="x"))
    r = await ChatService(repo, model).send(
        session_id=repo.session_id, user_id=repo.owner, request=question("What is the diagnosis?"))
    assert r.reply == "I do not know the diagnosis, doctor. You will decide after examining me."


def test_patient_name_is_a_citable_fact():
    projection = project_history(blueprint())
    assert "demographic_name__0" in projection.ids
    facts = {f["id"]: f["fact"] for f in projection.demographic_facts}
    assert facts["demographic_name__0"] == "The patient's name is Fictional."


def test_compound_name_and_complaint_question_verifies():
    """Voice question that got AI_RESPONSE_REJECTED on 2026-12-18."""
    projection = project_history(blueprint())
    q = "مريضك اسمه إيه وبيشتكي من إيه؟"
    predicted = PatientChatResult(
        intent="history_question", answerability="answered",
        fact_ids=["demographic_name__0", "fever__0"],
        parts=[
            QuestionPart(span="مريضك اسمه إيه", answerability="answered",
                         fact_ids=["demographic_name__0"], reply="اسمه Fictional."),
            QuestionPart(span="وبيشتكي من إيه؟", answerability="answered",
                         fact_ids=["fever__0"], reply="عنده سخونية من يومين."),
        ],
        reply="اسمه Fictional يا دكتور، وعنده سخونية من يومين.",
    )
    _reply, fact_ids, status = validate_prediction(predicted, projection, question=q, arabic=True)
    assert status == "answered"
    assert fact_ids == ["demographic_name__0", "fever__0"]
