"""The evaluation endpoint: quick rules report first, one judged run per session."""
from __future__ import annotations

import asyncio
import json

from app.ai.examiner import judge as judge_module
from app.api.routes import tutor_evaluator as route
from tests.test_examiner_judge import FIRST_RUN_VERDICT
from tests.test_examiner_phase1 import load_session


class CountingJudge:
    timeout = 5.0

    def __init__(self):
        self.calls = 0

    async def generate(self, messages, **kwargs):
        self.calls += 1
        await asyncio.sleep(0.05)
        return json.dumps(FIRST_RUN_VERDICT, ensure_ascii=False)


def _setup(monkeypatch, judge):
    session, bp = load_session()
    session.session_id = "route-fast-test"
    monkeypatch.setattr(route, "_load_owned_session_and_blueprint", lambda sid, user: (session, bp, None))
    monkeypatch.setattr(route, "_optional_judge", lambda: judge)
    monkeypatch.setattr(route, "_optional_llm", lambda: None)
    monkeypatch.setattr(route, "_LOCAL_EVALUATIONS", {})
    route._IN_FLIGHT.clear()
    judge_module._VERDICT_CACHE.clear()  # each test pays for its own judge call
    return session


def _get(**kw):
    params = {"refresh": False, "lang": "en", "judge": True, **kw}
    return route.get_simulation_evaluation("route-fast-test", {"id": "u"}, **params)


def test_quick_report_needs_no_llm_and_says_the_judge_follows(monkeypatch):
    judge = CountingJudge()
    _setup(monkeypatch, judge)
    quick = asyncio.run(_get(judge=False))
    assert judge.calls == 0
    assert quick.ai_review_pending and quick.scoring_method == "rules"
    full = asyncio.run(_get())
    assert full.scoring_method == "rules+judge" and not full.ai_review_pending
    # Once the judged report exists, even the quick request returns it.
    assert asyncio.run(_get(judge=False)).scoring_method == "rules+judge"


def test_concurrent_requests_share_one_judged_run(monkeypatch):
    judge = CountingJudge()
    _setup(monkeypatch, judge)

    async def both():
        return await asyncio.gather(_get(), _get())

    a, b = asyncio.run(both())
    assert judge.calls == 1
    assert a.evaluation_id == b.evaluation_id


def test_without_a_judge_the_quick_path_is_the_full_report(monkeypatch):
    _setup(monkeypatch, None)
    report = asyncio.run(_get(judge=False))
    assert not report.ai_review_pending
