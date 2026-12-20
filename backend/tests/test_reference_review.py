"""AI reviewer of proposed reference quotes (measured first, then applied)."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

from app.ai.examiner import reference_review as review
from tests.test_reference_library import _entry, pg_db  # noqa: F401 - fixture

FIXTURE = Path(__file__).parent / "fixtures" / "evaluator" / "syn_ped_resp_001_arabic_session.json"
BLUEPRINT = json.loads(FIXTURE.read_text(encoding="utf-8"))["blueprint"]
PG_URL = os.environ.get("YADOK_PGVECTOR_TEST_URL")


class FakeReviewer:
    """Answers from a table keyed by the quote's first line."""

    model = "fake/reviewer"

    def __init__(self, answers: dict[str, tuple[str, float]]) -> None:
        self.answers = answers
        self.prompts: list[str] = []

    async def generate(self, messages, **_kw) -> str:
        prompt = messages[-1]["content"]
        self.prompts.append(prompt)
        out = {}
        for n, first in re.findall(r"QUOTE (\d+) for ITEM .*?\n  from .*?\n    \| (.*)", prompt):
            verdict, confidence = self.answers.get(first, ("approve", 0.5))
            out[n] = {"verdict": verdict, "confidence": confidence, "reason": f"{verdict} because test"}
        return json.dumps({"quotes": out})


def test_parse_review_keeps_only_valid_answers():
    text = 'ok {"quotes": {"1": {"verdict": "approve", "confidence": 0.93, "reason": "fits"}, ' \
           '"2": {"verdict": "maybe", "confidence": 0.9}, "3": {"verdict": "reject", "confidence": 2}, ' \
           '"9": {"verdict": "reject", "confidence": 0.9}}}'
    verdicts = review.parse_review(text, 3)
    assert list(verdicts) == [1]
    assert verdicts[1].approve and verdicts[1].confidence == 0.93
    assert review.parse_review("not json", 3) == {}


def test_prompt_names_the_item_and_the_diagnosis_rule():
    entry = _entry("zz_dx", "respiratory_rate", ["Respiratory rate: tachypnoea."], status="proposed")
    prompt = review.review_prompt("Pneumonia", 18, [entry], review.item_descriptions(BLUEPRINT))
    assert "QUOTE 1 for ITEM respiratory_rate" in prompt and "| Respiratory rate: tachypnoea." in prompt
    assert "complication" in review.REVIEWER_SYSTEM and "does NOT have to cover" in review.REVIEWER_SYSTEM


def test_prompt_shows_the_book_lines_around_the_quote():
    entry = _entry("zz_dx", "chest_auscultation", ["* Distant bronchial breathing."], status="proposed")
    chunk_text = "Empyema\nPhysical examination:\n- Auscultation :\n* Distant bronchial breathing.\nNext line."
    prompt = review.review_prompt("Pneumonia", 18, [entry], {}, {entry.chunk_id: chunk_text})
    context = prompt.split("CONTEXT:")[1]
    assert ": Empyema" in context and ": [QUOTE]" in context and ": Next line." in context


@pytest.mark.skipif(not PG_URL, reason="set YADOK_PGVECTOR_TEST_URL to a pgvector database")
def test_apply_records_sure_verdicts_and_leaves_the_rest(pg_db):  # noqa: F811
    sure = _entry("zz_dx", "respiratory_rate", ["Respiratory rate: tachypnoea."], status="proposed")
    surer = _entry("zz_dx", "respiratory_rate", ["Tachypnoea > 40/min over 1 year."], status="proposed",
                   chunk_id="book:2")
    wrong = _entry("zz_dx", "chest_auscultation", ["Distant bronchial breathing."], status="proposed")
    unsure = _entry("zz_dx", "heart_rate", ["Pulse: tachycardia."], status="proposed")
    pg_db.add_all([sure, surer, wrong, unsure])
    pg_db.commit()
    llm = FakeReviewer({
        "Respiratory rate: tachypnoea.": ("approve", 0.92),
        "Tachypnoea > 40/min over 1 year.": ("approve", 0.97),
        "Distant bronchial breathing.": ("reject", 0.95),
        "Pulse: tachycardia.": ("approve", 0.6),
    })
    counts = review.apply(pg_db, "zz_dx", BLUEPRINT, llm, min_confidence=0.9, model="fake/reviewer")
    assert counts == {"approved": 1, "rejected": 1, "left_for_a_person": 2}
    for e in (sure, surer, wrong, unsure):
        pg_db.refresh(e)
    assert surer.status == "approved" and surer.reviewer_name.startswith("AI reviewer (fake/reviewer, 0.97")
    assert sure.status == "proposed"  # one automatic approval per item
    assert wrong.status == "rejected"
    assert unsure.status == "proposed" and unsure.note.startswith("AI reviewer unsure (0.60)")


@pytest.mark.skipif(not PG_URL, reason="set YADOK_PGVECTOR_TEST_URL to a pgvector database")
def test_measure_compares_with_human_reviews_only(pg_db):  # noqa: F811
    human_ok = _entry("zz_dx", "respiratory_rate", ["Respiratory rate: tachypnoea."])
    human_ok.reviewer_name = "Ashraf Amr"
    human_no = _entry("zz_dx", "chest_auscultation", ["Distant bronchial breathing."], status="rejected")
    human_no.reviewer_name = "Ashraf Amr"
    machine = _entry("zz_dx", "heart_rate", ["Pulse: tachycardia."])
    machine.reviewer_name = "AI reviewer (x, 0.95)"
    pg_db.add_all([human_ok, human_no, machine])
    pg_db.commit()
    llm = FakeReviewer({"Respiratory rate: tachypnoea.": ("approve", 0.9),
                        "Distant bronchial breathing.": ("approve", 0.8)})
    duplicate = _entry("zz_dx", "respiratory_rate", ["Respiratory rate", "Respiratory rate: tachypnoea."],
                       status="rejected", chunk_id="book:3")
    duplicate.reviewer_name = "Ashraf Amr"
    pg_db.add(duplicate)
    pg_db.commit()
    result = review.measure(pg_db, "zz_dx", BLUEPRINT, llm)
    assert result["human_decisions"] == 2 and result["duplicates_skipped"] == 1
    assert result["agree"] == 1 and result["agreement"] == 0.5
    assert result["false_approvals"] == 1 and result["false_rejections"] == 0 and not result["ready"]


def test_measure_failure_names_http_status_and_message():
    import httpx

    from app.ai.examiner.library_cli import describe_error

    request = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions")
    response = httpx.Response(
        402, request=request, json={"error": {"message": "Insufficient credits for this model", "code": 402}}
    )
    exc = httpx.HTTPStatusError("Payment Required", request=request, response=response)
    assert describe_error(exc) == "HTTP 402: Insufficient credits for this model"

    plain = httpx.HTTPStatusError(
        "Not found", request=request, response=httpx.Response(404, request=request, text="no such model")
    )
    assert describe_error(plain) == "HTTP 404: no such model"
    assert describe_error(TimeoutError("read timed out")) == "TimeoutError: read timed out"


def test_propose_keeps_suggestions_when_the_auto_review_fails(monkeypatch):
    import httpx

    from app.ai.examiner import library_cli
    from app.core.config import settings

    class FakeDb:
        rolled_back = False

        def rollback(self):
            self.rolled_back = True

    monkeypatch.setattr(settings, "reference_auto_review", True)
    monkeypatch.setattr(library_cli, "published_blueprint", lambda db, code: BLUEPRINT)
    monkeypatch.setattr(library_cli, "search_retriever", lambda: None)
    monkeypatch.setattr(library_cli.lib, "propose", lambda *a, **k: ["draft"])
    monkeypatch.setattr(library_cli.lib, "add_drafts", lambda db, drafts, **k: ["id-1"])

    request = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions")
    response = httpx.Response(402, request=request, json={"error": {"message": "More credits needed"}})

    def failing_review(db, code):
        raise httpx.HTTPStatusError("402", request=request, response=response)

    monkeypatch.setattr(library_cli, "auto_review_case", failing_review)
    db = FakeDb()
    _, added, review = library_cli.propose_for_case(db, "CASE", use_llm=False)
    assert added == ["id-1"]
    assert review == {"error": "HTTP 402: More credits needed"}
    assert db.rolled_back

    monkeypatch.setattr(library_cli, "auto_review_case",
                        lambda db, code: {"approved": 1, "rejected": 0, "left_for_a_person": 2})
    assert library_cli.propose_for_case(FakeDb(), "CASE", use_llm=False)[2]["approved"] == 1


def test_reviewer_defaults_to_the_measured_model():
    from app.core.config import Settings

    fields = Settings.model_fields
    assert fields["reference_reviewer_model"].default == "openai/gpt-6.3-astra"
    assert fields["reference_auto_review"].default is True
