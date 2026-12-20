"""Reference library: reviewed quotes per (diagnosis, item), looked up, never searched.

Regression for 2026-12-19: the same item cited different (sometimes off-topic)
passages depending on what else the student asked, because every report
searched the books.  The database tests need YADOK_PGVECTOR_TEST_URL.
"""
from __future__ import annotations

import asyncio
import json
import os
import uuid
from pathlib import Path

import pytest

from app.ai.examiner import AIEvaluatorService
from app.ai.examiner import reference_library as lib
from app.ai.rag.models import KnowledgeChunk
from app.ai.rag.retriever import default_knowledge_dir, load_chunks
from app.models.reference_library import ReferenceLibraryEntry
from tests.test_examiner_phase1 import load_session

PNEUMONIA = "community_acquired_pneumonia"
SEED = Path(__file__).resolve().parents[2] / "data" / "knowledge" / "reference-seeds" / f"{PNEUMONIA}.json"


def _chunk(cid: str, text: str, **kw) -> KnowledgeChunk:
    base = {"chunk_id": cid, "source_id": "book", "source_title": "Book", "source_type": "textbook",
                "chapter": "Pneumonia and Empyema", "section": "Physical examination", "page_start": 14, "page_end": 15}
    base.update(kw)
    return KnowledgeChunk(text=text, **base)


def _entry(dk: str, key: str, lines: list[str], status: str = "approved", chunk_id: str = "book:1",
           position: int = 0) -> ReferenceLibraryEntry:
    return ReferenceLibraryEntry(
        id=str(uuid.uuid4()), diagnosis_key=dk, item_key=key, position=position, status=status,
        source_id="book", source_title="Book", source_type="textbook", chunk_id=chunk_id,
        chapter="Pneumonia and Empyema", section="Physical examination", page_start=14, page_end=15,
        lines=lines, lines_hash=lib.lines_hash(lines), proposed_by="manual",
    )


def _seed_snapshot() -> lib.LibrarySnapshot:
    """The curated pneumonia seed, as if every quote had been approved."""
    chunks = {c.chunk_id: c for c in load_chunks(default_knowledge_dir())}
    drafts = lib.seed_drafts(json.loads(SEED.read_text(encoding="utf-8")), chunks)
    entries = []
    for d in drafts:
        e = lib._entry_from_draft(d, status="approved")
        entries.append(e)
    return lib.snapshot_from_entries(PNEUMONIA, entries)


def _refs_by_item(report) -> dict[str, list[tuple[str, str]]]:
    return {a.action_name: [(r.chunk_id, r.supporting_passage) for r in a.references]
            for a in [*report.evaluated_actions, *report.missed_critical_and_high_actions]}


# --- keys -------------------------------------------------------------------

def test_item_keys_have_one_spelling_across_cases():
    assert lib.item_key("allergy") == lib.item_key("allergies") == "allergies"
    assert lib.item_key("x", {"category": "vaccination"}) == "x"  # id first
    assert lib.item_key("", {"category": "past_history"}) == "past_medical_history"
    assert lib.item_key("SpO2") == "oxygen_saturation"
    assert lib.diagnosis_key({"ground_truth": {"final_diagnosis": {"id": "community_acquired_pneumonia"}}}) \
        == PNEUMONIA
    assert lib.diagnosis_key({"ground_truth": {"final_diagnosis": "Acute Bronchiolitis"}}) == "acute_bronchiolitis"


# --- lookup -----------------------------------------------------------------

def test_specific_quote_wins_generic_fills_and_unapproved_never_shows():
    snap = lib.snapshot_from_entries(PNEUMONIA, [
        _entry(PNEUMONIA, "temperature", ["Temperature : Increased."]),
        _entry(lib.GENERIC, "temperature", ["Measure the temperature."]),
        _entry(lib.GENERIC, "allergies", ["Ask about drug allergies."]),
        _entry(PNEUMONIA, "cough", ["The presence of cough."], status="proposed"),
        _entry("bronchiolitis", "respiratory_rate", ["Other diagnosis."]),
    ])
    assert [r.supporting_passage for r in snap.for_item("temperature")] == ["Temperature : Increased."]
    assert [r.supporting_passage for r in snap.for_item("allergies")] == ["Ask about drug allergies."]
    assert snap.for_item("cough") == [] and snap.for_item("respiratory_rate") == []
    assert snap.for_item("temperature")[0].chapter_confidence == "curated"


def test_fingerprint_follows_the_approved_quotes():
    a = _entry(PNEUMONIA, "cbc", ["Leucocytosis."])
    first = lib.snapshot_from_entries(PNEUMONIA, [a]).fingerprint
    assert first and first == lib.snapshot_from_entries(PNEUMONIA, [a]).fingerprint
    b = _entry(PNEUMONIA, "cbc", ["Leucocytosis.", "More in bacterial pneumonia."])
    b.id = a.id
    assert lib.snapshot_from_entries(PNEUMONIA, [b]).fingerprint != first
    assert lib.snapshot_from_entries(PNEUMONIA, []).fingerprint == ""


def test_seed_quotes_are_verbatim_and_cover_the_pneumonia_case():
    snap = _seed_snapshot()
    _, bp = load_session()
    keys = {k for k, _c, _i in lib.case_items(bp)} | {lib.DIAGNOSIS_KEY, lib.MANAGEMENT_KEY}
    covered = {k for k in keys if snap.for_item(k)}
    # The books have nothing direct on urine output, allergies or CRP: no reference.
    assert keys - covered == {"urine_output", "allergies", "crp"}


def test_report_shows_library_quotes_and_nothing_else():
    session, bp = load_session()
    report = asyncio.run(AIEvaluatorService().evaluate_session(
        session, full_blueprint=bp, references=_seed_snapshot()))
    refs = _refs_by_item(report)
    temp = next(v for k, v in refs.items() if "temperature" in k.lower())
    assert temp == [("clinical-cases-paediatrics:0019",
                     "Temperature : Increased (lower in viral than bacterial pneumonia).")]
    assert report.diagnosis_evaluation.references[0].chunk_id == "clinical-cases-paediatrics:0024"
    assert report.knowledge_search == "library" and report.references_version
    bare = asyncio.run(AIEvaluatorService().evaluate_session(session, full_blueprint=bp))
    assert all(not v for v in _refs_by_item(bare).values()) and not bare.diagnosis_evaluation.references


def test_same_item_same_quote_whatever_else_was_asked():
    """Skipping the vaccination question no longer moves its passage to another item."""
    snap = _seed_snapshot()
    session, bp = load_session()
    full = _refs_by_item(asyncio.run(AIEvaluatorService().evaluate_session(
        session, full_blueprint=bp, references=snap)))
    session2, _ = load_session()
    session2.events = [e for e in session2.events
                       if "التطعيمات" not in str((e.details or {}).get("question") or "")]
    fewer = _refs_by_item(asyncio.run(AIEvaluatorService().evaluate_session(
        session2, full_blueprint=bp, references=snap)))
    for name, refs in fewer.items():
        if name in full:
            assert refs == full[name], name


def test_cached_report_rebuilt_when_quotes_change_kept_when_library_down():
    from app.api.routes import tutor_evaluator as route

    session, bp = load_session()
    snap = _seed_snapshot()
    report = asyncio.run(AIEvaluatorService().evaluate_session(session, full_blueprint=bp, references=snap))
    assert route._still_current(report, snap)
    assert not route._still_current(report, lib.LibrarySnapshot(PNEUMONIA))  # quotes withdrawn
    down = lib.LibrarySnapshot(PNEUMONIA, fingerprint=lib.UNAVAILABLE)
    assert route._still_current(report, down)
    built_while_down = asyncio.run(AIEvaluatorService().evaluate_session(
        session, full_blueprint=bp, references=down))
    assert not route._still_current(built_while_down, snap)


def test_snapshot_is_unavailable_when_the_database_fails():
    lib.clear_cache()

    def broken():
        raise RuntimeError("no database")

    snap = lib.snapshot_for("zz_dx", broken)
    assert not snap.available and snap.for_item("cbc") == []


# --- proposals ----------------------------------------------------------------

def test_selector_answer_becomes_verbatim_lines_only():
    chunk = _chunk("book:1", "a\nb\nc")
    cands = [lib.Candidate("cbc", "laboratory_tests", "CBC", [(chunk, ["Line one.", "Line two.", "Line three."])])]
    text = 'Sure: {"items": {"cbc": {"passage": 1, "lines": [3, 1, 9], "why": "WBC"}, ' \
           '"crp": {"passage": 1, "lines": [1]}, "fever": "none"}}'
    drafts = lib.parse_selection(text, cands, "m")
    assert [(d.item_key, d.lines, d.note) for d in drafts] == [("cbc", ["Line one.", "Line three."], "WBC")]
    assert drafts[0].agreeing_sources == ["book"]
    assert lib.parse_selection("not json", cands, "m") == []


def test_quote_lines_must_be_whole_lines_of_the_chunk():
    chunk = _chunk("book:1", "Temperature : Increased.\nRespiratory rate:")
    assert lib.lines_in_chunk(["Temperature : Increased."], chunk.text)
    assert not lib.lines_in_chunk(["Temperature : Increased"], chunk.text)
    assert not lib.lines_in_chunk([], chunk.text)
    with pytest.raises(lib.ReferenceError):
        lib._entry_from_draft(lib.QuoteDraft(PNEUMONIA, "temperature", chunk, ["Made-up text."]))


# --- database -----------------------------------------------------------------

PG_URL = os.environ.get("YADOK_PGVECTOR_TEST_URL")


@pytest.fixture
def pg_db():
    from sqlalchemy import create_engine, delete
    from sqlalchemy.orm import Session

    engine = create_engine(PG_URL)
    ReferenceLibraryEntry.__table__.create(engine, checkfirst=True)
    with Session(engine) as db:
        yield db
        db.rollback()
        db.execute(delete(ReferenceLibraryEntry).where(ReferenceLibraryEntry.diagnosis_key.like("zz_%")))
        db.commit()
    lib.clear_cache()


@pytest.mark.skipif(not PG_URL, reason="set YADOK_PGVECTOR_TEST_URL to a pgvector database")
def test_propose_review_and_revalidate_in_postgres(pg_db):
    chunk = _chunk("zz-book:1", "Respiratory rate:\nTachypnoea with shallow breathing.\n* > 1 year: > 40 cycles/min.")
    draft = lib.QuoteDraft("zz_dx", "respiratory_rate", chunk, chunk.text.split("\n"))
    added = lib.add_drafts(pg_db, [draft, draft])
    assert len(added) == 1  # same quote stored once
    lookup = {chunk.chunk_id: chunk}.get
    assert lib.snapshot_for("zz_dx", lambda: _NoClose(pg_db)).for_item("respiratory_rate") == []
    entry = lib.review(pg_db, added[0], action="approve", reviewer_id="u1", reviewer_name="Dr A",
                       lines=["Respiratory rate:", "* > 1 year: > 40 cycles/min."], chunk_lookup=lookup)
    assert entry.status == "approved" and entry.reviewer_name == "Dr A" and len(entry.lines) == 2
    lib.clear_cache()
    snap = lib.snapshot_for("zz_dx", lambda: _NoClose(pg_db))
    assert snap.for_item("respiratory_rate")[0].supporting_passage == "Respiratory rate:\n* > 1 year: > 40 cycles/min."
    with pytest.raises(lib.ReferenceError):
        lib.review(pg_db, added[0], action="approve", reviewer_id="u1", reviewer_name="Dr A",
                   lines=["Typed by the reviewer."], chunk_lookup=lookup)
    # A reviewed item gets no new proposals.
    assert lib.add_drafts(pg_db, [lib.QuoteDraft("zz_dx", "respiratory_rate", chunk, ["Respiratory rate:"])]) == []
    # The book changes: the quote is stale and no longer shown.
    changed = chunk.model_copy(update={"text": "Respiratory rate: (new edition)"})
    counts = lib.revalidate(pg_db, {chunk.chunk_id: changed}.get)
    assert counts["stale"] >= 1
    assert pg_db.get(ReferenceLibraryEntry, added[0]).status == "stale"
    lib.clear_cache()
    assert lib.snapshot_for("zz_dx", lambda: _NoClose(pg_db)).for_item("respiratory_rate") == []


class _NoClose:
    """Lets snapshot_for use the test's session in a ``with`` block."""

    def __init__(self, db):
        self.db = db

    def __enter__(self):
        return self.db

    def __exit__(self, *exc):
        return False


def test_agreement_counts_distinct_sources_only():
    book = _chunk("book:1", "x")
    book2 = _chunk("book:2", "y")
    imci = _chunk("imci:1", "z", source_id="imci", source_type="guideline")
    cands = [lib.Candidate("respiratory_rate", "physical_examination", "RR",
                           [(book, ["RR > 40 is fast."]), (book2, ["Tachypnoea."]), (imci, ["40 breaths or more."])])]
    text = '{"items": {"respiratory_rate": {"passage": 1, "lines": [1], "agree": [2, 3, 7]}}}'
    (draft,) = lib.parse_selection(text, cands, "m")
    assert draft.agreeing_sources == ["book", "imci"]  # two chunks of one book count once


@pytest.mark.skipif(not PG_URL, reason="set YADOK_PGVECTOR_TEST_URL to a pgvector database")
def test_auto_approve_needs_enough_agreeing_sources(pg_db):
    chunk = _chunk("zz-book:2", "Tachypnoea is fast breathing.")
    strong = lib.QuoteDraft("zz_auto", "respiratory_rate", chunk, ["Tachypnoea is fast breathing."],
                            agreeing_sources=["imci"])
    weak = lib.QuoteDraft("zz_auto", "cough", chunk, ["Tachypnoea is fast breathing."])
    off = lib.add_drafts(pg_db, [strong, weak])
    assert {pg_db.get(ReferenceLibraryEntry, i).status for i in off} == {"proposed"}
    pg_db.execute(__import__("sqlalchemy").delete(ReferenceLibraryEntry).where(
        ReferenceLibraryEntry.diagnosis_key == "zz_auto"))
    pg_db.commit()
    on = lib.add_drafts(pg_db, [strong, weak], auto_approve_min_sources=2)
    by_item = {pg_db.get(ReferenceLibraryEntry, i).item_key: pg_db.get(ReferenceLibraryEntry, i) for i in on}
    assert by_item["respiratory_rate"].status == "approved"
    assert by_item["respiratory_rate"].reviewer_name.startswith("automatic")
    assert by_item["cough"].status == "proposed"


def test_candidates_take_each_source_best_first():
    from types import SimpleNamespace

    from app.ai.examiner.reference_library import _spread_sources

    def hit(source: str, n: int):
        return SimpleNamespace(chunk=SimpleNamespace(source_id=source), n=n)

    hits = [hit("book", 1), hit("book", 2), hit("book", 3), hit("pocket", 4), hit("imci", 5)]
    assert [h.n for h in _spread_sources(hits, 4)] == [1, 4, 5, 2]


def test_prose_book_never_suggests_figure_captions_or_table_rows():
    from app.ai.examiner.reference_library import quotable_lines

    pocket = _chunk("pb:1", "z", source_id="who-pocket-book-hospital-care-children", source_type="guideline")
    caption = "Normal chest X-ray | Lobar pneumonia of the right lower zone\nindicated by a consolidation (X-ray)"
    assert quotable_lines(pocket, caption) == []
    prose = "- Measure oxygen saturation with pulse oximetry in all children suspected\nof having pneumonia."
    assert quotable_lines(pocket, prose) == prose.split("\n")
    chart = _chunk("imci:9", "z", source_id="who-imci-chart-booklet", source_type="guideline")
    assert quotable_lines(chart, "Age | Fast breathing") == ["Age | Fast breathing"]


def test_a_quote_already_stored_for_the_item_is_not_suggested_again():
    from app.ai.examiner.reference_library import _repeats

    known = {"1. A case of right (or left) upper (or lower) lobar pneumonia, not complicated."}
    assert _repeats(["Diagnosis", *known], known)
    assert not _repeats(["Diagnosis", "2. A case of bronchopneumonia, not complicated."], known)
    assert not _repeats(["Diagnosis"], set())
