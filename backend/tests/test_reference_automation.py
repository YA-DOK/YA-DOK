"""Publishing a case finds and AI-reviews references for its items by itself."""
from __future__ import annotations

from typing import Any, ClassVar

import pytest

from app.ai.examiner import library_cli
from app.ai.examiner import reference_automation as auto
from app.ai.examiner import reference_library as lib
from app.core.config import settings

BLUEPRINT: dict[str, Any] = {
    "history_items": [{"id": "fever"}, {"id": "cough"}],
    "exam_items": [{"id": "respiratory_rate"}],
    "ground_truth": {"final_diagnosis": {"id": "community_acquired_pneumonia"}},
}


class Session:
    commits: ClassVar[list[int]] = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def commit(self):
        Session.commits.append(1)


class Snapshot:
    def __init__(self, covered: set[str]):
        self.covered = covered

    def for_item(self, key):
        return ["quote"] if key in self.covered else []


@pytest.fixture(autouse=True)
def _setup(monkeypatch):
    Session.commits = []
    monkeypatch.setattr(settings, "reference_auto_propose_on_publish", True)
    monkeypatch.setattr(library_cli, "published_blueprint", lambda db, code: BLUEPRINT)


def _all_keys() -> set[str]:
    keys = {key for key, _c, _i in lib.case_items(BLUEPRINT)}
    return keys | {lib.DIAGNOSIS_KEY, lib.MANAGEMENT_KEY}


def test_items_without_an_approved_quote_are_listed(monkeypatch):
    covered = _all_keys() - {lib.MANAGEMENT_KEY}
    monkeypatch.setattr(lib, "load_snapshot", lambda db, dx: Snapshot(covered))
    assert auto.items_without_reference(object(), BLUEPRINT) == [lib.MANAGEMENT_KEY]


def test_a_case_whose_items_all_have_references_costs_nothing(monkeypatch):
    monkeypatch.setattr(lib, "load_snapshot", lambda db, dx: Snapshot(_all_keys()))

    def never(*a, **k):
        raise AssertionError("no search or model call when nothing is missing")

    monkeypatch.setattr(library_cli, "propose_for_case", never)
    assert auto.references_for_published_case("CASE-1", Session) == {"status": "complete"}


def test_missing_items_are_proposed_and_reviewed_and_shown_at_once(monkeypatch):
    monkeypatch.setattr(lib, "load_snapshot", lambda db, dx: Snapshot(set()))
    calls: list[tuple[str, bool]] = []
    cleared: list[int] = []

    def propose(db, code, *, use_llm):
        calls.append((code, use_llm))
        return "community_acquired_pneumonia", ["e1", "e2"], {"approved": 1, "unsure": 1}

    monkeypatch.setattr(library_cli, "propose_for_case", propose)
    monkeypatch.setattr(lib, "clear_cache", lambda: cleared.append(1))
    out = auto.references_for_published_case("CASE-1", Session)
    assert calls == [("CASE-1", True)]
    assert out["status"] == "proposed" and out["proposed"] == 2 and out["missing"] == len(_all_keys())
    assert out["review"] == {"approved": 1, "unsure": 1}
    assert Session.commits and cleared


def test_a_failed_run_never_raises(monkeypatch):
    monkeypatch.setattr(lib, "load_snapshot", lambda db, dx: Snapshot(set()))

    def broken(*a, **k):
        raise RuntimeError("book search down")

    monkeypatch.setattr(library_cli, "propose_for_case", broken)
    out = auto.references_for_published_case("CASE-1", Session)
    assert out["status"] == "failed" and "book search down" in out["error"]


def test_the_setting_turns_it_off(monkeypatch):
    monkeypatch.setattr(settings, "reference_auto_propose_on_publish", False)
    assert auto.references_for_published_case("CASE-1", Session) == {"status": "off"}


def test_publishing_schedules_the_run_after_the_commit(monkeypatch):
    from app.api.routes import case_lifecycle
    from tests.test_case_lifecycle_api import FakeDB, client_for, uri

    ran: list[tuple[str, int]] = []
    db = FakeDB()
    monkeypatch.setattr(case_lifecycle, "references_for_published_case",
                        lambda code: ran.append((code, db.commits)))
    response = client_for(db).post(uri("/versions/1/publish"))
    assert response.status_code == 200, response.text
    assert ran == [("SYNTHETIC-CASE-01", 1)]  # after the publish committed


def test_a_blocked_publish_schedules_nothing(monkeypatch):
    from app.api.routes import case_lifecycle
    from tests.test_case_lifecycle_api import FakeDB, client_for, uri

    ran: list[str] = []
    monkeypatch.setattr(case_lifecycle, "references_for_published_case", lambda code: ran.append(code))
    response = client_for(FakeDB(version_exists=False)).post(uri("/versions/1/publish"))
    assert response.status_code == 404
    assert ran == []


def test_nothing_new_in_the_books_is_reported_as_such(monkeypatch):
    monkeypatch.setattr(lib, "load_snapshot", lambda db, dx: Snapshot(set()))
    monkeypatch.setattr(library_cli, "propose_for_case",
                        lambda db, code, *, use_llm: ("community_acquired_pneumonia", [], None))
    monkeypatch.setattr(lib, "clear_cache", lambda: None)
    out = auto.references_for_published_case("CASE-1", Session)
    assert out["status"] == "no_new_quotes" and out["proposed"] == 0
    assert set(out["missing_items"]) == _all_keys()
