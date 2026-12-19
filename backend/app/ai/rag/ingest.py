"""Load knowledge sources into PostgreSQL (chunks, passages, embeddings).

Pipeline for a new book or guideline:
    python -m app.ai.rag.build  --input book.pdf --source-id ... --source-type textbook ...
    python -m app.ai.rag.repair            # OCR clean-up, chapters, sections
    python -m app.ai.rag.ingest --jsonl data/knowledge/<source-id>.chunks.jsonl

Examples
    python -m app.ai.rag.ingest --all                       # every file in data/knowledge
    python -m app.ai.rag.ingest --all --status draft        # stored, not cited until reviewed
    python -m app.ai.rag.ingest --all --embed none --dry-run
    python -m app.ai.rag.ingest --all --emit-sql out.sql    # SQL file instead of a connection

Embeddings use EMBEDDING_MODEL through OpenRouter (``--embed openrouter``,
the default when OPENROUTER_API_KEY is set), or the same open model run
locally (``--embed local``, needs sentence-transformers).  Re-running replaces
a source atomically.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .embeddings import DEFAULT_EMBEDDING_MODEL, OpenRouterEmbedder
from .models import KnowledgeChunk
from .passages import Passage, split_passages
from .retriever import default_knowledge_dir
from .store import content_hash

# Hugging Face name of the open model behind each OpenRouter slug (--embed local).
LOCAL_MODELS = {"baai/bge-m3": "BAAI/bge-m3"}


def chunk_embedding_text(chunk: KnowledgeChunk) -> str:
    head = " — ".join(x for x in (chunk.source_title, chunk.chapter, chunk.section) if x)
    return f"{head}\n{chunk.text}"[:6000]


def passage_embedding_text(chunk: KnowledgeChunk, passage: Passage) -> str:
    head = " — ".join(x for x in (chunk.chapter, passage.section) if x)
    return f"{head}: {passage.text}" if head else passage.text


class _LocalEmbedder:
    def __init__(self, model: str) -> None:
        from sentence_transformers import SentenceTransformer  # optional, heavy

        self.model = model
        self._m = SentenceTransformer(LOCAL_MODELS.get(model, model), device="cpu")

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [list(map(float, v)) for v in self._m.encode(
            list(texts), normalize_embeddings=True, batch_size=16, show_progress_bar=False)]


def _sql_literal(value: object) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, list):
        return "'[" + ",".join(f"{float(x):.7g}" for x in value) + "]'"
    if isinstance(value, dict):
        return "'" + json.dumps(value).replace("'", "''") + "'::jsonb"
    return "'" + str(value).replace("'", "''") + "'"


def emit_sql(chunks: list[KnowledgeChunk], passages: list[Passage], vectors: dict[str, list[float]],
             model: str | None, status: str) -> str:
    first = chunks[0]
    sid = first.source_id
    lines = [
        "BEGIN;",
        f"DELETE FROM knowledge_chunks WHERE source_id = {_sql_literal(sid)};",
        "INSERT INTO knowledge_sources (id, title, source_type, author, edition, language, status, "
        "content_hash, embedding_model) VALUES (" + ", ".join(_sql_literal(v) for v in (
            sid, first.source_title, first.source_type, first.author, first.edition, "en", status,
            content_hash(chunks), model)) + ") ON CONFLICT (id) DO UPDATE SET title = EXCLUDED.title, "
        "source_type = EXCLUDED.source_type, author = EXCLUDED.author, edition = EXCLUDED.edition, "
        "status = EXCLUDED.status, content_hash = EXCLUDED.content_hash, "
        "embedding_model = EXCLUDED.embedding_model, updated_at = now();",
    ]
    for pos, c in enumerate(chunks):
        vec = vectors.get(c.chunk_id)
        lines.append(
            "INSERT INTO knowledge_chunks (id, source_id, position, chapter, chapter_confidence, section, "
            "page_start, page_end, ocr, quality, text, embedding, embedding_model) VALUES (" + ", ".join(
                _sql_literal(v) for v in (c.chunk_id, sid, pos, c.chapter, c.chapter_confidence, c.section,
                                          c.page_start, c.page_end, c.ocr, c.quality, c.text, vec,
                                          model if vec else None)) + ");")
    for p in passages:
        lines.append(
            "INSERT INTO knowledge_passages (id, chunk_id, position, char_start, char_end, section, text, "
            "embedding, embedding_model) VALUES (" + ", ".join(_sql_literal(v) for v in (
                p.passage_id, p.chunk_id, p.position, p.start, p.end, p.section, p.text, p.embedding,
                model if p.embedding else None)) + ");")
    lines.append("COMMIT;")
    return "\n".join(lines) + "\n"


def prepare(chunks: list[KnowledgeChunk], embedder) -> tuple[list[Passage], dict[str, list[float]]]:
    by_id = {c.chunk_id: c for c in chunks}
    passages = [p for c in chunks for p in split_passages(c)]
    vectors: dict[str, list[float]] = {}
    if embedder is not None:
        chunk_vecs = embedder.embed([chunk_embedding_text(c) for c in chunks])
        vectors = {c.chunk_id: v for c, v in zip(chunks, chunk_vecs, strict=True)}
        passage_vecs = embedder.embed([passage_embedding_text(by_id[p.chunk_id], p) for p in passages])
        for p, v in zip(passages, passage_vecs, strict=True):
            p.embedding = v
    return passages, vectors


def _revalidate_references(database_url: str) -> None:
    """Reviewed evaluator quotes whose lines changed in the new text become stale."""
    from sqlalchemy import create_engine, inspect
    from sqlalchemy.orm import Session

    from app.ai.examiner.reference_library import revalidate

    engine = create_engine(database_url, pool_pre_ping=True)
    if not inspect(engine).has_table("reference_library"):
        return
    with Session(engine) as db:
        counts = revalidate(db)
    print(f"reference library: {counts['checked']} quotes checked, {counts['stale']} now stale "
          f"(need a new review), {counts['restored']} back to proposed")


def main(argv: list[str] | None = None) -> int:
    from app.core.config import settings

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--jsonl", nargs="*", default=[], help="chunk files (from build + repair)")
    parser.add_argument("--all", action="store_true", help="every *.chunks.jsonl in the knowledge dir")
    parser.add_argument("--embed", choices=["openrouter", "local", "none"], default=None)
    parser.add_argument("--model", default=settings.embedding_model or DEFAULT_EMBEDDING_MODEL)
    parser.add_argument("--status", choices=["active", "draft"], default="active")
    parser.add_argument("--database-url", default=settings.database_url)
    parser.add_argument("--emit-sql", help="write SQL to this file instead of connecting")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    files = [Path(p) for p in args.jsonl]
    if args.all:
        files += sorted(default_knowledge_dir().glob("*.chunks.jsonl"))
    if not files:
        parser.error("give --jsonl files or --all")
    mode = args.embed or ("openrouter" if settings.openrouter_api_key else "none")
    embedder = None
    if mode == "openrouter":
        embedder = OpenRouterEmbedder(settings.openrouter_api_key, args.model, timeout=120)
    elif mode == "local":
        embedder = _LocalEmbedder(args.model)
    model = args.model if embedder is not None else None

    sql_parts: list[str] = []
    wrote_database = False
    for path in files:
        chunks = [KnowledgeChunk.model_validate(json.loads(line))
                  for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        if not chunks:
            continue
        passages, vectors = prepare(chunks, embedder)
        print(f"{chunks[0].source_id}: {len(chunks)} chunks, {len(passages)} passages, "
              f"embeddings={'yes (' + model + ')' if model else 'no'}")
        if args.dry_run:
            continue
        if args.emit_sql:
            sql_parts.append(emit_sql(chunks, passages, vectors, model, args.status))
            continue
        if not args.database_url:
            parser.error("DATABASE_URL is not set (or use --emit-sql)")
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session

        from .store import replace_source

        engine = create_engine(args.database_url, pool_pre_ping=True)
        with Session(engine) as db, db.begin():
            replace_source(db, chunks=chunks, passages=passages, chunk_vectors=vectors,
                           embedding_model=model, status=args.status)
        wrote_database = True
    if wrote_database:
        _revalidate_references(args.database_url)
    if args.emit_sql and sql_parts:
        Path(args.emit_sql).write_text("".join(sql_parts), encoding="utf-8")
        print(f"wrote {args.emit_sql}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
