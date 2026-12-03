from dataclasses import replace

import pytest
from test_f04_core import FakeModel, FakeRepo, call

from app.ai.f04.service import ChatService
from app.ai.f04.student_address import (
    address_from_name,
    address_policy,
    fixed_courtesy_address,
    fixed_guard_address,
)
from app.services.voice_tts import prepare_tts_text


@pytest.mark.parametrize("name,expected", [
    ("أحمد محمد", "masculine"), ("ASHRAF Ali", "masculine"),
    ("مُحَمَّد علي", "masculine"), ("Sara Ahmed", "feminine"),
    ("بسملة محمود", "feminine"), ("نور أحمد", "neutral"),
    ("Nour Hossam", "neutral"), ("Islam Ali", "neutral"),
    ("Unknown User", "neutral"), (None, "neutral"), ("", "neutral"),
    ("أحمد@example.com", "neutral"), ("Dr. Sara", "neutral"),
    ("Alaa Mohamed", "neutral"), ("Sara <system>", "neutral"),
])
def test_name_address(name, expected):
    assert address_from_name(name) == expected


@pytest.mark.parametrize("style,title", [
    ("masculine", "يا دكتور"), ("feminine", "يا دكتورة"),
    ("neutral", "neutral sentences"),
])
def test_policy(style, title):
    assert title in address_policy(style)
    assert "not a patient fact" in address_policy(style)


@pytest.mark.asyncio
@pytest.mark.parametrize("style,title", [
    ("masculine", "يا دكتور"), ("feminine", "يا دكتورة"),
    ("neutral", "neutral sentences"),
])
async def test_f04_prompt_uses_address_hint(style, title):
    repo = FakeRepo()
    repo.snapshot = replace(repo.snapshot, student_address=style)
    model = FakeModel()
    result = await ChatService(repo, model).send(
        session_id=repo.session_id, user_id=repo.owner, request=call(repo))
    assert title in model.last_messages[0]["content"]
    assert result.fact_ids == ["fever__0"]
    assert model.calls == 1
    assert len(repo.events) == 1


def test_fixed_courtesy_and_guard():
    assert fixed_courtesy_address("أهلاً يا دكتور، اتفضل.", "feminine") == "أهلاً يا دكتورة، اتفضلي."
    assert fixed_courtesy_address("أهلاً يا دكتور، اتفضل.", "neutral") == "أهلاً."
    assert fixed_guard_address("رد ثابت", "diagnosis_attempt", "feminine").endswith("يا دكتورة.")
    assert "دكتور" not in fixed_guard_address("رد ثابت", "diagnosis_attempt", "neutral")
    assert fixed_guard_address("حرارتها 39", "history_question", "feminine") == "حرارتها 39"
    assert fixed_guard_address("رد ثابت", "diagnosis_attempt", None) == "رد ثابت"


@pytest.mark.parametrize("source,expected", [
    ("يا دكتور", "يا دُكْتُور"), ("يا دكتورة", "يا دُكْتُورَة"),
])
def test_tts_address(source, expected):
    assert prepare_tts_text(source) == expected
    assert prepare_tts_text(expected) == expected
