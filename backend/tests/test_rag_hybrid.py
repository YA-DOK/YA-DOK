"""Hybrid retrieval (2026-12-18): knowledge base in Postgres, BM25 + embeddings.

The embedder here is a deterministic bag-of-concepts fake, so the tests need
no network and no model.  The database round-trip runs only when a pgvector
database is given in YADOK_PGVECTOR_TEST_URL (CI has none).
"""
from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Sequence

import httpx
import pytest

from app.ai.examiner.references import (
    SUPPORT_SEMANTIC_GUIDELINE,
    ReferenceFinder,
)
from app.ai.rag import ingest
from app.ai.rag import retriever as retriever_module
from app.ai.rag.embeddings import (
    OPENROUTER_EMBEDDINGS_URL,
    OpenRouterEmbedder,
    QueryVectorCache,
    dot,
    normalize,
)
from app.ai.rag.models import KnowledgeChunk, RetrievedEvidence
from app.ai.rag.passages import is_chart, split_passages
from app.ai.rag.retriever import LocalKnowledgeRetriever

# Concepts the fake embedder knows; Arabic words map to the same concept, as a
# multilingual model would.
_CONCEPTS = {
    "oxygen": ("oxygen", "saturation", "spo2", "oximeter", "أكسجين", "الأكسجين"),
    "breathing": ("breathing", "respiratory", "tachypnoea", "indrawing", "نفس", "النفس"),
    "fever": ("fever", "temperature", "سخونية", "حرارة"),
    "blood": ("blood", "cbc", "leucocytosis", "count"),
    "diarrhoea": ("diarrhoea", "stool", "dehydration", "إسهال"),
}


class FakeEmbedder:
    model = "fake/concepts"

    def __init__(self) -> None:
        self.calls = 0

    def _one(self, text: str) -> list[float]:
        low = text.lower()
        vec = [float(sum(low.count(w) for w in words)) for words in _CONCEPTS.values()]
        # 1024 dimensions, like bge-m3 and the vector(1024) columns.
        return normalize([*vec, 0.05] + [0.0] * (1024 - len(vec) - 1))

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls += 1
        return [self._one(t) for t in texts]

    async def aembed(self, texts: Sequence[str]) -> list[list[float]]:
        return self.embed(texts)


def _chunk(cid: str, text: str, *, chapter: str = "Pneumonia and Empyema", section: str | None = None,
           source: str = "book", kind: str = "textbook", page: int = 1) -> KnowledgeChunk:
    return KnowledgeChunk(
        chunk_id=cid, source_id=source, source_title=source.title(), source_type=kind,
        chapter=chapter, section=section, page_start=page, page_end=page, text=text,
    )


CHUNKS = [
    _chunk("book-1", "Physical examination:\nRespiratory distress with tachypnoea and chest indrawing.\n"
           "Measure oxygen saturation with a pulse oximeter; give oxygen if below 90%.",
           section="Physical examination", page=14),
    _chunk("book-2", "Investigations:\nComplete blood count shows leucocytosis.\nChest X-ray shows opacity.",
           section="Investigations", page=17),
    _chunk("book-3", "Diarrhoea causes dehydration; examine the stool and the skin pinch.",
           chapter="Diarrhoea and Dehydration", page=40),
]


@pytest.fixture()
def hybrid() -> LocalKnowledgeRetriever:
    embedder = FakeEmbedder()
    passages, vectors = ingest.prepare(CHUNKS, embedder)
    by_chunk: dict[str, list] = {}
    for p in passages:
        by_chunk.setdefault(p.chunk_id, []).append(p)
    return LocalKnowledgeRetriever(
        CHUNKS, chunk_vectors=vectors, passages=by_chunk,
        query_vectors=QueryVectorCache(embedder), embedding_model=embedder.model, origin="test",
    )


# ---- passages -------------------------------------------------------------

def test_passages_are_exact_excerpts_with_offsets():
    text = "History taking:\n" + "\n".join(f"Line {i} about cough and fever in children." for i in range(30))
    chunk = _chunk("c", text, section="History taking")
    passages = split_passages(chunk)
    assert len(passages) > 1
    for i, p in enumerate(passages):
        assert p.passage_id == f"c#p{i}"
        assert text[p.start:p.end] == p.text
        assert len(p.text) <= 360 + 60  # one line may overflow the window
    assert passages[0].section == "History taking"


def test_chart_passages_are_short_and_have_no_textbook_sections():
    text = "\n".join(f"Row {i}: fast breathing, chest indrawing, give oral amoxicillin." for i in range(12))
    passages = split_passages(_chunk("g", text, kind="guideline", source="who-imci-chart-booklet", section=None))
    assert all(len(p.text) <= 200 + 70 for p in passages)
    assert all(p.section is None for p in passages)


def test_prose_guideline_gets_textbook_length_passages():
    # The WHO Pocket Book is a guideline written as prose, not a chart.
    text = "\n".join(f"Line {i}: give oxygen to all children with oxygen saturation < 90%." for i in range(12))
    chunk = _chunk("p", text, kind="guideline", source="who-pocket-book-hospital-care-children")
    assert not is_chart(chunk)
    assert max(len(p.text) for p in split_passages(chunk)) > 270


# ---- embeddings -----------------------------------------------------------

def test_openrouter_embedder_batches_orders_and_normalises():
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == OPENROUTER_EMBEDDINGS_URL
        assert request.headers["Authorization"] == "Bearer k"
        body = json.loads(request.content)
        seen.append(body)
        rows = [{"index": i, "embedding": [3.0, 4.0]} for i in range(len(body["input"]))]
        return httpx.Response(200, json={"data": list(reversed(rows))})

    embedder = OpenRouterEmbedder("k", transport=httpx.MockTransport(handler))
    vectors = embedder.embed([f"t{i}" for i in range(70)])
    assert len(vectors) == 70 and [len(b["input"]) for b in seen] == [64, 6]
    assert seen[0]["model"] == "baai/bge-m3"
    assert vectors[0] == pytest.approx([0.6, 0.8])


def test_openrouter_embedder_rejects_short_responses():
    transport = httpx.MockTransport(lambda r: httpx.Response(200, json={"data": []}))
    with pytest.raises(ValueError):
        OpenRouterEmbedder("k", transport=transport).embed(["a"])


def test_query_cache_prefetches_once_and_survives_failures():
    embedder = FakeEmbedder()
    cache = QueryVectorCache(embedder, max_items=2)
    assert asyncio.run(cache.prefetch(["oxygen", "fever", "oxygen", ""])) == 2
    assert asyncio.run(cache.prefetch(["oxygen"])) == 0
    assert embedder.calls == 1
    assert cache.get("oxygen") is not None
    asyncio.run(cache.prefetch(["blood"]))  # evicts the least recently used ("fever")
    assert cache.get("fever") is None

    class Broken(FakeEmbedder):
        async def aembed(self, texts):
            raise httpx.ConnectError("down")

    broken = QueryVectorCache(Broken())
    assert asyncio.run(broken.prefetch(["oxygen"])) == 0
    assert broken.get("oxygen") is None
    assert asyncio.run(QueryVectorCache(None).prefetch(["x"])) == 0


# ---- hybrid retrieval -----------------------------------------------------

def test_arabic_query_finds_english_passage_by_meaning(hybrid):
    vector = FakeEmbedder()._one("قِس الأكسجين")
    hits = hybrid.retrieve("", query_vector=vector, limit=2)
    assert hits and hits[0].chunk.chunk_id == "book-1"
    assert "oxygen" in hits[0].passage.lower()
    assert hits[0].semantic is not None and hits[0].semantic > 0.5


def test_hybrid_prefers_the_passage_in_the_wanted_section(hybrid):
    vector = FakeEmbedder()._one("complete blood count")
    hits = hybrid.retrieve("complete blood count", query_vector=vector, prefer_section="Investigations")
    assert hits[0].chunk.chunk_id == "book-2"
    assert hits[0].passage_section == "Investigations"
    assert "leucocytosis" in hits[0].passage


def test_without_vectors_it_is_plain_bm25():
    plain = LocalKnowledgeRetriever(CHUNKS)
    assert not plain.semantic
    hits = plain.retrieve("stool dehydration", min_score=0.1, min_coverage=0.1)
    assert hits[0].chunk.chunk_id == "book-3" and hits[0].semantic is None


def _hit(kind: str, semantic: float, passage: str) -> RetrievedEvidence:
    chunk = _chunk("x", passage, kind=kind, source="who-imci-chart-booklet" if kind == "guideline" else "book")
    return RetrievedEvidence(chunk=chunk, score=1, coverage=1, passage=passage, semantic=semantic)


def test_support_check_textbook_and_guideline():
    terms = {"work", "breath"}
    # Meaning alone is not support: the quote must also name the item.
    assert not ReferenceFinder._supports(_hit("textbook", 0.9, "History of contact with anyone."), terms, 2)
    assert ReferenceFinder._supports(_hit("textbook", 0.5, "Assess the work of breathing."), terms, 2)
    # A guideline chart line must also share the item's words.
    garbled = _hit("guideline", 0.9, "refer for possible TB or asthma")
    assert not ReferenceFinder._supports(garbled, terms, 2)
    weak = _hit("guideline", SUPPORT_SEMANTIC_GUIDELINE - 0.01, "Look at the work of breathing.")
    assert not ReferenceFinder._supports(weak, terms, 2)
    good = _hit("guideline", SUPPORT_SEMANTIC_GUIDELINE, "Look at the work of breathing.")
    assert ReferenceFinder._supports(good, terms, 2)
    # Weak meaning without shared words is never support.
    assert not ReferenceFinder._supports(_hit("textbook", 0.5, "unrelated text"), terms, 2)


def test_get_retriever_falls_back_to_files_when_db_unusable(monkeypatch):
    from app.core.config import settings

    def boom(_vectors):
        raise RuntimeError("no database")

    monkeypatch.setattr(retriever_module, "_from_database", boom)
    monkeypatch.setattr(settings, "knowledge_store", "auto")
    retriever_module.reset_retriever()
    try:
        rag = retriever_module.get_retriever()
        assert rag.origin == "files" and len(rag) > 100
        monkeypatch.setattr(settings, "knowledge_store", "database")
        retriever_module.reset_retriever()
        with pytest.raises(RuntimeError):
            retriever_module.get_retriever()
    finally:
        retriever_module.reset_retriever()


# ---- ingestion ------------------------------------------------------------

def test_ingest_dry_run_and_emit_sql(tmp_path, capsys):
    path = tmp_path / "book.chunks.jsonl"
    path.write_text("\n".join(c.model_dump_json() for c in CHUNKS), encoding="utf-8")
    assert ingest.main(["--jsonl", str(path), "--embed", "none", "--dry-run"]) == 0
    assert "3 chunks" in capsys.readouterr().out

    out = tmp_path / "kb.sql"
    assert ingest.main(["--jsonl", str(path), "--embed", "none", "--emit-sql", str(out)]) == 0
    sql = out.read_text(encoding="utf-8")
    assert sql.startswith("BEGIN;") and sql.rstrip().endswith("COMMIT;")
    assert sql.count("INSERT INTO knowledge_chunks") == 3
    assert "DELETE FROM knowledge_chunks WHERE source_id = 'book';" in sql
    assert "DROP" not in sql.upper()


def test_emit_sql_escapes_quotes_and_writes_vectors():
    chunk = _chunk("q", "The child's oxygen saturation is low.")
    passages, vectors = ingest.prepare([chunk], FakeEmbedder())
    sql = ingest.emit_sql([chunk], passages, vectors, "fake/concepts", "active")
    assert "child''s" in sql
    assert "'[" in sql and "'fake/concepts'" in sql


# ---- optional: real Postgres + pgvector round trip -----------------------

PG_URL = os.environ.get("YADOK_PGVECTOR_TEST_URL")


@pytest.mark.skipif(not PG_URL, reason="set YADOK_PGVECTOR_TEST_URL to a migrated pgvector database")
def test_store_round_trip_in_postgres():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from app.ai.rag.store import load_knowledge, replace_source

    embedder = FakeEmbedder()
    chunks = [c.model_copy(update={"source_id": "zz-test-source", "chunk_id": f"zz-{c.chunk_id}"})
              for c in CHUNKS]
    passages, vectors = ingest.prepare(chunks, embedder)
    engine = create_engine(PG_URL)
    with Session(engine) as db:
        try:
            replace_source(db, chunks=chunks, passages=passages, chunk_vectors=vectors,
                           embedding_model=embedder.model, status="active")
            replace_source(db, chunks=chunks, passages=passages, chunk_vectors=vectors,
                           embedding_model=embedder.model, status="active")  # idempotent
            kb = load_knowledge(db)
            mine = [c for c in kb.chunks if c.source_id == "zz-test-source"]
            assert [c.chunk_id for c in mine] == [c.chunk_id for c in chunks]
            v = kb.chunk_vectors.get("zz-book-1")
            if v is not None:  # mixed models in the DB drop vectors on purpose
                assert dot(v, vectors["zz-book-1"]) == pytest.approx(1.0, abs=1e-5)
            assert sum(len(kb.passages.get(c.chunk_id, [])) for c in mine) == len(passages)
        finally:
            db.rollback()


# ---- resilience: a database blip must not disable semantic search ---------

def test_db_failure_falls_back_then_recovers_in_background(monkeypatch, hybrid):
    from app.core.config import settings

    calls = {"n": 0}

    def flaky(_vectors):
        calls["n"] += 1
        if calls["n"] < 3:
            raise OSError("dns lookup failed")
        return hybrid

    monkeypatch.setattr(retriever_module, "_from_database", flaky)
    monkeypatch.setattr(retriever_module, "RETRY_BACKOFF", (0.01,))
    monkeypatch.setattr(settings, "knowledge_store", "auto")
    retriever_module.reset_retriever()
    try:
        first = retriever_module.get_retriever()
        assert first.origin == "files"
        status = retriever_module.knowledge_status()
        assert status["degraded"] and status["reason"] == "database_unavailable"
        assert status["last_error"] == "OSError"
        thread = retriever_module._retry_thread
        assert thread is not None
        thread.join(timeout=5)
        assert retriever_module.get_retriever() is hybrid
        status = retriever_module.knowledge_status()
        assert status["origin"] == "test" and status["semantic"] and not status["degraded"]
        assert calls["n"] == 3
    finally:
        retriever_module.reset_retriever()


def test_reset_stops_a_pending_retry(monkeypatch):
    from app.core.config import settings

    def down(_vectors):
        raise OSError("down")

    monkeypatch.setattr(retriever_module, "_from_database", down)
    monkeypatch.setattr(retriever_module, "RETRY_BACKOFF", (0.05,))
    monkeypatch.setattr(settings, "knowledge_store", "auto")
    retriever_module.reset_retriever()
    retriever_module.get_retriever()
    thread = retriever_module._retry_thread
    retriever_module.reset_retriever()
    thread.join(timeout=5)
    assert not thread.is_alive()
    assert retriever_module.knowledge_status() == {"loaded": False}


def test_health_knowledge_endpoint(monkeypatch):
    from fastapi.testclient import TestClient

    from app.api.routes import health
    from app.main import app

    monkeypatch.setattr(health, "knowledge_status", lambda: {
        "loaded": True, "origin": "files", "semantic": False, "degraded": True,
        "reason": "database_unavailable"})
    body = TestClient(app).get("/api/health/knowledge").json()
    assert body["status"] == "degraded" and body["origin"] == "files"


def test_finder_reports_search_mode(hybrid):
    finder = ReferenceFinder(hybrid, "pneumonia", age_months=18)
    assert finder.search_mode == "keyword"
    asyncio.run(finder.prefetch(["Physical examination: oxygen saturation"]))
    assert finder.search_mode == "hybrid"


def test_status_answers_while_the_knowledge_base_is_loading(monkeypatch, hybrid):
    """/health/knowledge must not wait for a slow startup load (slow network)."""
    import threading
    import time

    from app.core.config import settings

    release = threading.Event()

    def slow(_vectors):
        release.wait(5)
        return hybrid

    monkeypatch.setattr(retriever_module, "_from_database", slow)
    monkeypatch.setattr(settings, "knowledge_store", "auto")
    retriever_module.reset_retriever()
    try:
        loader = threading.Thread(target=retriever_module.get_retriever)
        loader.start()
        time.sleep(0.05)
        started = time.monotonic()
        status = retriever_module.knowledge_status()
        assert time.monotonic() - started < 0.5
        assert status["reason"] == "loading" and status["origin"] is None
        release.set()
        loader.join(timeout=5)
        assert retriever_module.knowledge_status()["origin"] == "test"
    finally:
        release.set()
        retriever_module.reset_retriever()


def test_readability_rejects_scanned_tables_and_run_together_chart_rows():
    from app.ai.rag.passages import readability, readable_lines

    table = ("oe in Various areas\nss on affected lobe\nAuscultation\nAir En Decreased\n"
             "Type of breathing\naffected lobe\nconfluent broncho\nVocal resonance increased with")
    assert readability(table) < 0.8
    prose = ("Physical examination:\nGeneral look :\n- Pale and toxic.\n"
             "- Respiratory distress (acting alae nasi, expiratory grunting).")
    assert readability(prose) == 1.0
    row = "If yes, ask: Look, listen, feel*: Any general danger sign Pink: Give first dose"
    assert readability(row) == 1.0 and readability(row, chart=True) == 0.0
    assert readable_lines("Decreased in septic shock.\nAir En Decreased") == "Decreased in septic shock."


def test_curated_ocr_fix_for_respiratory_rate_cut_offs():
    from app.ai.rag.retriever import default_knowledge_dir, load_chunks

    chunk = next(c for c in load_chunks(default_knowledge_dir())
                 if c.chunk_id == "clinical-cases-paediatrics:0019")
    assert "* 2 months - 1 year: > 50 cycles/min." in chunk.text
    assert "1s considered" not in chunk.text and "===" not in chunk.text


def test_lines_cut_by_the_scan_are_not_quoted():
    from collections import Counter

    from app.ai.rag.passages import readable_lines

    vocab = Counter({"history": 9, "of": 9, "contact": 9, "with": 9, "anyone": 9, "having": 9,
                     "side": 9, "the": 9, "affected": 9})
    text = "History of contact with anyone havin\nted side.\nHistory of contact with anyone having the affected side."
    assert readable_lines(text, vocab=vocab) == "History of contact with anyone having the affected side."
    assert readable_lines(text) == text  # no vocabulary: shape rules only


def test_cbc_heading_carries_its_finding():
    from app.ai.rag.retriever import default_knowledge_dir, load_chunks

    chunk = next(c for c in load_chunks(default_knowledge_dir())
                 if c.chunk_id == "clinical-cases-paediatrics:0022")
    assert "2. Complete blood picture :\nLeucocytosis occurs more in bacterial Pneumonia." in chunk.text
    assert "Oncave" not in chunk.text


def test_a_label_line_opens_the_passage_it_introduces():
    lines = [f"Line {i} describing the chest X-ray findings in lobar pneumonia." for i in range(5)]
    text = "\n".join([*lines, "2. Complete blood picture :", "Leucocytosis occurs more in bacterial Pneumonia."])
    passages = split_passages(_chunk("cbc", text, section="Investigations"))
    holder = next(p for p in passages if "Complete blood picture" in p.text)
    assert "Leucocytosis" in holder.text
    assert holder.text.startswith("2. Complete blood picture :")


def test_auscultation_table_is_rebuilt_as_readable_rows():
    from app.ai.rag.passages import readability
    from app.ai.rag.retriever import default_knowledge_dir, load_chunks

    chunk = next(c for c in load_chunks(default_knowledge_dir())
                 if c.chunk_id == "clinical-cases-paediatrics:0021")
    assert chunk.text.startswith("Auscultation (lobar pneumonia / bronchopneumonia):")
    assert "bronchial breathing on the affected lobe" in chunk.text
    assert readability(chunk.text.split("In every case")[0]) == 1.0


def test_guideline_quote_must_name_the_item():
    """An IMCI eye-treatment line shares only action words with an allergy question."""
    terms = {"history", "allergy", "treatment", "check", "plann"}
    eye = _hit("guideline", 0.6, "Give paracetamol for pain relief.\nCheck the mother's understanding of the treatment.")
    assert not ReferenceFinder._supports(eye, terms, 2, specific={"allergy"})
    named = _hit("guideline", 0.6, "Check for drug allergy before you give the treatment.")
    assert ReferenceFinder._supports(named, terms, 2, specific={"allergy"})


def test_orphan_wrap_lines_are_dropped_with_their_line():
    from app.ai.rag.passages import readable_lines

    text = ("History of preceding diseases as measles,\nor skin infection,\n"
            "History of contact with anyone havin\nmembers especially tuberculosis).\n"
            "History of foreign body aspiration.")
    vocab = {"having": 3, "history": 5}
    out = readable_lines(text, vocab=vocab)
    assert "or skin infection," in out  # its line was kept
    assert "members especially" not in out and "havin\n" not in out


def test_history_list_fragments_are_rebuilt():
    from app.ai.rag.retriever import default_knowledge_dir, load_chunks

    chunk = next(c for c in load_chunks(default_knowledge_dir())
                 if c.chunk_id == "clinical-cases-paediatrics:0018")
    assert "- History of preceding diseases as measles, gastroenteritis, rickets, malnutrition, or skin infection.\n" in chunk.text
    assert "when did they begin?" in chunk.text
    assert "\nto treatment.\n" not in chunk.text


def test_exam_item_never_cites_a_history_passage():
    from app.ai.examiner.references import ReferenceFinder as RF

    finder = RF.__new__(RF)
    finder.skip_young_infant = False
    finder.topic_chapters = {}
    history = _chunk("h", "History of foreign body aspiration.", section="History taking")
    exam = _chunk("e", "Temperature : Increased.", section="Physical examination")
    hit = lambda c: RetrievedEvidence(chunk=c, score=1, coverage=1, passage=c.text)
    assert not finder._eligible(hit(history), "physical_examination")
    assert finder._eligible(hit(exam), "physical_examination")
    assert finder._eligible(hit(history), "history_taking")


def test_numbered_section_starts_at_its_heading_not_at_the_page_top():
    from app.ai.rag.chunker import chunk_pages

    filler = "Some sentence about children and their care in hospital wards."
    data = {
        "title": "Pocket", "chapters": [
            {"title": "4.1 Child presenting with cough", "start_page": 76},
            {"title": "4.2 Pneumonia", "start_page": 80},
            {"title": "4.2.1 Severe pneumonia", "start_page": 80},
        ],
        "pages": [
            {"page": 79, "text": "\n".join([filler] * 3)},
            {"page": 80, "text": "\n".join([f"End of cough section. {filler}", "4.2 Pneumonia",
                                              f"Pneumonia is caused by viruses or bacteria. {filler}",
                                              "4.2.1 Severe pneumonia", f"Diagnosis of severe pneumonia. {filler} {filler}"])},
        ],
    }
    chunks = chunk_pages(data, source_id="pocket", source_type="guideline", ocr=False, max_chars=900)
    by_text = {c.chapter: c.text for c in chunks}
    assert "End of cough section" in by_text["4.1 Child presenting with cough"]
    assert by_text["4.2 Pneumonia"].startswith("4.2 Pneumonia")
    assert "Diagnosis of severe pneumonia" in by_text["4.2.1 Severe pneumonia"]


def test_layout_page_cleaning_drops_page_furniture():
    from app.ai.rag.layout_pdf import clean_page, join_hyphenation

    raw = ("                        PNEUMONIA\n\n                        4.2        Pneumonia\n"
           "                        \x02 Admit the child to hospital.\n             4. COUGH\n"
           "                        Classifi cation of pneu-\n                        monia\n\n"
           "                        80\n\nPB2_ch4.indd 80                         5/06/13 10:06 AM")
    page = join_hyphenation([clean_page(raw), "pneumonia"])[0]
    assert page.split("\n") == ["4.2 Pneumonia", "- Admit the child to hospital.", "Classification of pneumonia"]


@pytest.mark.skipif(not PG_URL, reason="set YADOK_PGVECTOR_TEST_URL to a migrated pgvector database")
def test_database_search_matches_in_memory_search(hybrid):
    """Vectors compared inside PostgreSQL give the same hits as in memory."""
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import sessionmaker

    from app.ai.rag.db_search import DatabaseSearchRetriever, vector_schema
    from app.ai.rag.store import load_knowledge, replace_source

    embedder = FakeEmbedder()
    chunks = [c.model_copy(update={"source_id": "zz-dbsearch", "chunk_id": f"zzs-{c.chunk_id}"}) for c in CHUNKS]
    passages, vectors = ingest.prepare(chunks, embedder)
    factory = sessionmaker(create_engine(PG_URL))
    try:
        with factory() as db:
            replace_source(db, chunks=chunks, passages=passages, chunk_vectors=vectors,
                           embedding_model=embedder.model, status="active")
            db.commit()
            schema = vector_schema(db)
            kb = load_knowledge(db, vectors=False)
        assert not kb.chunk_vectors  # nothing but text was downloaded
        mine = [c for c in kb.chunks if c.source_id == "zz-dbsearch"]
        mine_passages = {c.chunk_id: kb.passages.get(c.chunk_id, []) for c in mine}
        assert all(p.embedding is None for ps in mine_passages.values() for p in ps)
        db_search = DatabaseSearchRetriever(
            mine, passages=mine_passages, session_factory=factory, vector_schema=schema,
            query_vectors=QueryVectorCache(embedder), embedding_model=embedder.model)
        memory = hybrid
        for query in ("oxygen saturation pulse oximetry", "treatment amoxicillin", "history fever cough"):
            qv = embedder.embed([query])[0]
            a = db_search.retrieve(query, limit=3, query_vector=qv)
            b = memory.retrieve(query, limit=3, query_vector=qv)
            assert [(h.chunk.chunk_id.removeprefix("zzs-"), h.passage) for h in a] == \
                   [(h.chunk.chunk_id, h.passage) for h in b]
            assert [h.semantic for h in a] == pytest.approx([h.semantic for h in b], abs=1e-4)
    finally:
        with factory() as db:
            db.execute(text("DELETE FROM knowledge_sources WHERE id = 'zz-dbsearch'"))
            db.commit()
