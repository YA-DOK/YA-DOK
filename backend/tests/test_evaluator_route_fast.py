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
        await asyncio.sleep(0.3)
        return json.dumps(FIRST_RUN_VERDICT, ensure_ascii=False)


def _setup(monkeypatch, judge):
    session, bp = load_session()
    session.session_id = "route-fast-test"
    monkeypatch.setattr(route, "_load_owned_session_and_blueprint", lambda sid, user: (session, bp, None))
    monkeypatch.setattr(route, "_optional_judge", lambda: judge)
    monkeypatch.setattr(route, "_optional_llm", lambda: None)
    monkeypatch.setattr(route, "_LOCAL_EVALUATIONS", {})
    route._IN_FLIGHT.clear()
    route._COMPLETED_SESSIONS.clear()
    route._QUICK_REPORTS.clear()
    judge_module._VERDICT_CACHE.clear()  # each test pays for its own judge call
    return session


def _get(**kw):
    params = {"refresh": False, "lang": "en", "judge": True, **kw}
    return route.get_simulation_evaluation("route-fast-test", {"id": "u"}, **params)


def test_quick_report_comes_first_and_the_judged_run_starts_with_it(monkeypatch):
    judge = CountingJudge()
    _setup(monkeypatch, judge)

    async def flow():
        quick = await _get(judge=False)
        # The quick answer does not wait for the judge (it sleeps 300 ms).
        assert quick.ai_review_pending and quick.scoring_method == "rules"
        full = await _get()
        again = await _get(judge=False)
        return full, again

    full, again = asyncio.run(flow())
    assert judge.calls == 1  # started by the quick request, awaited by the full one
    assert full.scoring_method == "rules+judge" and not full.ai_review_pending
    # Once the judged report exists, even the quick request returns it.
    assert again.scoring_method == "rules+judge"


def test_completed_session_is_loaded_once(monkeypatch):
    _setup(monkeypatch, CountingJudge())
    loads = []
    real = route._load_owned_session_and_blueprint
    monkeypatch.setattr(route, "_load_owned_session_and_blueprint",
                        lambda sid, user: loads.append(sid) or real(sid, user))

    async def flow():
        await _get(judge=False)
        await _get()

    asyncio.run(flow())
    assert len(loads) == 1


def test_duplicate_quick_requests_share_one_computation(monkeypatch):
    _setup(monkeypatch, CountingJudge())
    runs = []
    real = route.AIEvaluatorService.evaluate_session

    async def counting(self, *a, **kw):
        runs.append(self.judge_llm is None)
        return await real(self, *a, **kw)

    monkeypatch.setattr(route.AIEvaluatorService, "evaluate_session", counting)

    async def both():
        return await asyncio.gather(_get(judge=False), _get(judge=False))

    asyncio.run(both())
    assert runs.count(True) == 1  # one quick (rules-only) computation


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


class FlakyJudge(CountingJudge):
    """Unreadable twice (the judge's own second try included), then a good one."""

    async def generate(self, messages, **kwargs):
        self.calls += 1
        if self.calls <= 2:
            return "sorry, no JSON today"
        return json.dumps(FIRST_RUN_VERDICT, ensure_ascii=False)


def test_a_failed_judge_is_provisional_and_the_next_request_tries_again(monkeypatch):
    judge = FlakyJudge()
    _setup(monkeypatch, judge)

    async def flow():
        first = await _get()
        second = await _get()
        return first, second

    first, second = asyncio.run(flow())
    assert first.ai_review_failed and first.ai_review_pending and first.scoring_method == "rules"
    assert route._LOCAL_EVALUATIONS.get("route-fast-test:en") is not None  # only the good one is kept
    assert second.scoring_method == "rules+judge" and not second.ai_review_failed
    assert judge.calls == 3
