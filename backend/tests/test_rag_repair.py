"""OCR repair of the textbook knowledge base (2026-12-18).

Before: pages 12-18 (Pneumonia) were labelled "Bronchial Asthma" and words were
split across lines, so every respiratory citation pointed at the wrong chapter.
"""
from __future__ import annotations

from collections import Counter

from app.ai.rag.repair import (
    curated_chapter,
    is_debris,
    join_broken_words,
    repair_chunks,
)
from app.ai.rag.retriever import default_knowledge_dir, load_chunks

BOOK = "clinical-cases-paediatrics"


def test_curated_chapters_split_pneumonia_from_asthma():
    assert curated_chapter(BOOK, 1) is None
    assert curated_chapter(BOOK, 15) == "Bronchial Asthma"
    assert curated_chapter(BOOK, 16) == "Pneumonia and Empyema"
    assert curated_chapter(BOOK, 24) == "Pneumonia and Empyema"
    assert curated_chapter(BOOK, 25).startswith("Rheumatic Fever")
    assert curated_chapter(BOOK, 142) == "Cerebral Palsy"
    assert curated_chapter("who-imci-chart-booklet", 16) is None


def test_join_only_when_the_joined_word_is_known():
    vocab = Counter({"pneumonia": 9, "tachypnoea": 4, "the": 50, "patient": 30, "nia": 0})
    assert join_broken_words("lobar pneumo\nnia", vocab) == "lobar pneumonia"
    assert join_broken_words("severe tachyp-\nnoea", vocab) == "severe tachypnoea"
    assert join_broken_words("the\npatient", vocab) == "the\npatient"
    assert join_broken_words("unknown frag\nment", vocab) == "unknown frag\nment"


def test_debris_lines_only():
    vocab = Counter({"ask": 40, "for": 90, "cns": 12})
    assert is_debris("a | I!", vocab)
    assert is_debris("Ul", vocab)
    assert not is_debris("Ask for :", vocab)
    assert not is_debris("CNS :", vocab)
    assert not is_debris("Pulse 120", vocab)
    assert not is_debris("Cigarette smoke", vocab)


def test_shipped_knowledge_base_is_repaired():
    chunks = {c.chunk_id: c for c in load_chunks(default_knowledge_dir())}
    pneumonia = chunks[f"{BOOK}:0018"]
    assert pneumonia.chapter == "Pneumonia and Empyema"
    assert pneumonia.chapter_confidence == "curated"
    assert pneumonia.section == "History taking"
    assert all(c.quality is not None for c in chunks.values())
    assert chunks["who-imci-chart-booklet:0001"].chapter_confidence == "exact"


def test_repair_keeps_text_and_chapters_stable():
    chunks = load_chunks(default_knowledge_dir())
    again = repair_chunks(chunks)
    for before, after in zip(chunks, again, strict=True):
        assert (before.text, before.chapter, before.section) == (after.text, after.chapter, after.section)


def test_running_page_headers_and_page_numbers_are_dropped():
    from app.ai.rag.repair import is_running_header

    for line in ("Ofinical Pediat es cumonia", "Clinical Pediatrics -12- ~netine", ", -15- Ps",
                 "rics ~89.", "-18- Rheumatic Fever", "| 04- Cereb, al p", "Clinical Pediatrics"):
        assert is_running_header(line), line
    for line in ("1. Pulse:", "Weight = 60-80% of expected", "Age : 5- 15y years, maximum between 10-15",
                 "See Basic Clinical Pediatrics (pages 87-89).", "2. Lobar pneumonia :",
                 "- Average peak flow rate (liters/min) = 5 x height in cm - 400."):
        assert not is_running_header(line), line


def test_garbled_investigations_heading_is_a_section():
    from app.ai.rag.repair import section_spans

    text = "Abdomen :\nFor organomegaly.\nWT nvestigations .\n1. Chest X-ray :\n2. Complete blood picture :"
    spans = section_spans(text)
    assert [name for name, _, _ in spans] == ["Investigations"]
    assert text[spans[0][1]:].startswith("WT nvestigations")
