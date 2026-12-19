"""Pinned references: the report looks references up, it never searches.

Regression for 2026-12-19: the same item cited different (and sometimes
off-topic) passages depending on what else the student asked, because the
report searched the books every time.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from app.ai.examiner import AIEvaluatorService, pinned
from app.ai.examiner.pinned import CasePins, Pin, load_case_pins, resolve
from app.ai.rag.models import KnowledgeChunk
from app.ai.rag.retriever import default_knowledge_dir, load_chunks
from tests.test_examiner_phase1 import load_session

CASE = "SYN-PED-RESP-001"


PINS_DIR = pinned.default_pins_dir()


def _approved_copy(tmp_path: Path) -> Path:
    doc = json.loads((PINS_DIR / f"{CASE}.json").read_text(encoding="utf-8"))
    for item_pins in doc["items"].values():
        for p in item_pins:
            p["status"] = "approved"
    (tmp_path / f"{CASE}.json").write_text(json.dumps(doc), encoding="utf-8")
    return tmp_path


@pytest.fixture
def approved(tmp_path, monkeypatch):
    directory = _approved_copy(tmp_path)
    monkeypatch.setattr(pinned, "default_pins_dir", lambda: directory)
    pinned._resolved_from_files.cache_clear()
    yield
    pinned._resolved_from_files.cache_clear()


def _report(session, bp):
    return asyncio.run(AIEvaluatorService().evaluate_session(session, full_blueprint=bp))


def _refs_by_item(report) -> dict[str, list[tuple[str, str]]]:
    out: dict[str, list[tuple[str, str]]] = {}
    for a in [*report.evaluated_actions, *report.missed_critical_and_high_actions]:
        out[a.action_name] = [(r.chunk_id, r.supporting_passage) for r in a.references]
    return out


def test_every_pin_of_the_case_is_verbatim_in_its_chunk():
    pins = load_case_pins(CASE)
    assert pins is not None and pins.case_code == CASE
    for item_pins in pins.items.values():
        for p in item_pins:
            p.status = "approved"
    resolved = resolve(pins, load_chunks(default_knowledge_dir()))
    assert resolved.dropped == ()
    assert set(pins.items) >= {"temperature", "respiratory_rate", "cbc", "final_diagnosis", "management"}


def test_pins_cover_every_item_of_the_case_blueprint():
    _, bp = load_session()
    pins = load_case_pins(CASE)
    ids = {i["id"] for k in ("history_items", "exam_items", "investigations", "imaging") for i in bp.get(k) or []}
    assert ids | {pinned.DIAGNOSIS_KEY, pinned.MANAGEMENT_KEY} == set(pins.items)


def test_unapproved_pins_show_no_reference():
    session, bp = load_session()
    pinned._resolved_from_files.cache_clear()
    report = _report(session, bp)  # the committed pins are all "proposed"
    assert all(not refs for refs in _refs_by_item(report).values())
    assert not report.diagnosis_evaluation.references
    assert report.knowledge_search == "pinned"


def test_report_shows_the_pinned_passages(approved):
    session, bp = load_session()
    report = _report(session, bp)
    refs = _refs_by_item(report)
    temp = next(v for k, v in refs.items() if "temperature" in k.lower())
    assert temp == [("clinical-cases-paediatrics:0019",
                     "Temperature : Increased (lower in viral than bacterial pneumonia).")]
    assert report.diagnosis_evaluation.references[0].chunk_id == "clinical-cases-paediatrics:0024"


def test_same_item_same_reference_whatever_else_was_asked(approved):
    """Skipping the vaccination question no longer moves its passage to another item."""
    session, bp = load_session()
    full = _refs_by_item(_report(session, bp))
    session2, _ = load_session()
    session2.events = [e for e in session2.events
                       if "التطعيمات" not in str((e.details or {}).get("question") or "")]
    fewer = _refs_by_item(_report(session2, bp))
    for name, refs in fewer.items():
        if name in full:
            assert refs == full[name], name


def test_pin_whose_lines_left_the_chunk_is_dropped():
    chunk = KnowledgeChunk(chunk_id="b:1", source_id="b", source_title="B", source_type="textbook",
                           chapter="Pneumonia", section="History taking", page_start=1, page_end=1,
                           text="Ask for :\n- The presence and characteristics of cough.")
    pins = CasePins(case_code="X", items={
        "cough": [Pin(chunk_id="b:1", lines=["- The presence and characteristics of cough."], status="approved")],
        "fever": [Pin(chunk_id="b:1", lines=["Fever for three days."], status="approved")],
        "gone": [Pin(chunk_id="b:9", lines=["anything"], status="approved")],
    })
    resolved = resolve(pins, [chunk])
    assert [r.supporting_passage for r in resolved.for_item("cough")] == [
        "- The presence and characteristics of cough."]
    assert resolved.for_item("fever") == [] and resolved.for_item("gone") == []
    assert set(resolved.dropped) == {"fever:b:1", "gone:b:9"}


def test_cached_report_is_rebuilt_when_pins_are_approved(tmp_path, monkeypatch):
    from app.api.routes import tutor_evaluator as route

    session, bp = load_session()
    pinned._resolved_from_files.cache_clear()
    before = _report(session, bp)
    assert before.references_version == "" and route._still_current(before)
    directory = _approved_copy(tmp_path)
    monkeypatch.setattr(pinned, "default_pins_dir", lambda: directory)
    pinned._resolved_from_files.cache_clear()
    assert not route._still_current(before)  # new approved pins -> rebuild
    after = _report(session, bp)
    assert after.references_version and route._still_current(after)
    pinned._resolved_from_files.cache_clear()
