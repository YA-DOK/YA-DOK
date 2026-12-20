"""Admin review of the evaluator reference library (doctors / admins only).

Students never see a quote until it is approved here.  Every approved quote
is verbatim text of an imported book: the reviewer can narrow the lines or
pick other lines / another passage of the knowledge base, never type text.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.ai.examiner import reference_library as lib
from app.ai.examiner.labels import ITEM_LABELS
from app.api.routes.cases import require_admin
from app.core.database import get_db
from app.core.security import get_current_user
from app.models.case import CaseVersion, ClinicalCase
from app.models.profile import Profile
from app.models.reference_library import ReferenceLibraryEntry

router = APIRouter(
    prefix="/admin/references",
    tags=["Reference Library (Admin)"],
    dependencies=[Depends(require_admin)],
)

Db = Annotated[Session, Depends(get_db)]
CurrentUser = Annotated[dict[str, Any], Depends(get_current_user)]

_EXTRA_LABELS = {
    lib.DIAGNOSIS_KEY: ("Final diagnosis", "التشخيص النهائي"),
    lib.MANAGEMENT_KEY: ("Management plan", "خطة العلاج"),
}


def _labels(key: str) -> tuple[str, str]:
    en, ar = _EXTRA_LABELS.get(key) or ITEM_LABELS.get(key) or (key.replace("_", " ").capitalize(), "")
    return en, ar


class QuoteOut(BaseModel):
    id: str
    diagnosis_key: str
    item_key: str
    item_label: str
    item_label_ar: str
    status: str
    generic: bool
    source_title: str
    source_type: str
    chapter: str | None
    section: str | None
    page_start: int | None
    page_end: int | None
    chunk_id: str
    lines: list[str]
    proposed_by: str
    note: str | None
    agreeing_sources: list[str]
    reviewer_name: str | None
    reviewed_at: datetime | None


class DiagnosisOut(BaseModel):
    diagnosis_key: str
    label: str
    case_codes: list[str]
    counts: dict[str, int]


class ItemOut(BaseModel):
    item_key: str
    item_label: str
    item_label_ar: str
    quotes: list[QuoteOut]


class LibraryOut(BaseModel):
    diagnosis_key: str
    items: list[ItemOut]


class ReviewIn(BaseModel):
    action: Literal["approve", "reject", "reopen"]
    lines: list[str] | None = Field(default=None, max_length=40)
    generic: bool | None = None
    note: str | None = Field(default=None, max_length=1000)


class AddQuoteIn(BaseModel):
    diagnosis_key: str = Field(min_length=1, max_length=120)
    item_key: str = Field(min_length=1, max_length=120)
    chunk_id: str = Field(min_length=1, max_length=200)
    lines: list[str] = Field(min_length=1, max_length=40)
    approve: bool = False
    replaces: str | None = None  # a quote of the same item this one replaces (rejected)
    note: str | None = Field(default=None, max_length=1000)


class ProposeIn(BaseModel):
    case_code: str = Field(min_length=1, max_length=120)
    use_llm: bool = True


class ChunkOut(BaseModel):
    chunk_id: str
    source_title: str
    chapter: str | None
    section: str | None
    page_start: int | None
    page_end: int | None
    lines: list[str]
    previous_chunk_id: str | None
    next_chunk_id: str | None


def _out(e: ReferenceLibraryEntry) -> QuoteOut:
    en, ar = _labels(e.item_key)
    return QuoteOut(
        id=e.id, diagnosis_key=e.diagnosis_key, item_key=e.item_key, item_label=en, item_label_ar=ar,
        status=e.status, generic=e.diagnosis_key == lib.GENERIC, source_title=e.source_title,
        source_type=e.source_type, chapter=e.chapter, section=e.section, page_start=e.page_start,
        page_end=e.page_end, chunk_id=e.chunk_id, lines=list(e.lines), proposed_by=e.proposed_by,
        note=e.note, agreeing_sources=list(e.agreeing_sources or [e.source_id]),
        reviewer_name=e.reviewer_name, reviewed_at=e.reviewed_at,
    )


def _published_cases(db: Session) -> list[tuple[str, dict[str, Any]]]:
    rows = db.execute(
        select(ClinicalCase.case_code, CaseVersion.blueprint)
        .join(CaseVersion, (CaseVersion.case_id == ClinicalCase.id)
              & (CaseVersion.version_number == ClinicalCase.published_version_number))
        .where(ClinicalCase.archived_at.is_(None))
    ).all()
    return [(code, bp) for code, bp in rows if isinstance(bp, dict)]


def _reviewer(db: Session, user: dict[str, Any]) -> tuple[str | None, str | None]:
    uid = str(user.get("id") or "") or None
    name = None
    try:
        profile = db.get(Profile, UUID(uid)) if uid else None
        name = profile.full_name if profile is not None else None
    except (ValueError, TypeError):
        profile = None
    return uid, name or user.get("email") or uid


@router.get("/diagnoses", response_model=list[DiagnosisOut])
def list_diagnoses(db: Db) -> list[DiagnosisOut]:
    """Diagnoses of the published cases, and of the library, with quote counts."""
    found: dict[str, DiagnosisOut] = {}
    for code, bp in _published_cases(db):
        dk = lib.diagnosis_key(bp)
        if not dk:
            continue
        fd = (bp.get("ground_truth") or {}).get("final_diagnosis") or {}
        label = str(fd.get("label") if isinstance(fd, dict) else fd or dk)
        entry = found.setdefault(dk, DiagnosisOut(diagnosis_key=dk, label=label, case_codes=[], counts={}))
        entry.case_codes.append(code)
    for dk, status, n in db.execute(
        select(ReferenceLibraryEntry.diagnosis_key, ReferenceLibraryEntry.status, func.count())
        .group_by(ReferenceLibraryEntry.diagnosis_key, ReferenceLibraryEntry.status)
    ).all():
        label = "All diagnoses (generic)" if dk == lib.GENERIC else dk.replace("_", " ")
        entry = found.setdefault(dk, DiagnosisOut(diagnosis_key=dk, label=label, case_codes=[], counts={}))
        entry.counts[status] = int(n)
    return sorted(found.values(), key=lambda d: (d.diagnosis_key == lib.GENERIC, d.label.lower()))


@router.get("", response_model=LibraryOut)
def list_quotes(db: Db, diagnosis_key: str = Query(min_length=1, max_length=120)) -> LibraryOut:
    """Every quote of a diagnosis (all statuses) and the generic ones, by item.

    Items of the diagnosis's cases without any quote are listed too, so the
    reviewer sees what has no reference.
    """
    entries = db.scalars(
        select(ReferenceLibraryEntry)
        .where(ReferenceLibraryEntry.diagnosis_key.in_([diagnosis_key, lib.GENERIC]))
        .order_by(ReferenceLibraryEntry.item_key, ReferenceLibraryEntry.position, ReferenceLibraryEntry.created_at)
    ).all()
    keys: list[str] = []
    for _code, bp in _published_cases(db):
        if lib.diagnosis_key(bp) == diagnosis_key:
            keys += [k for k, _c, _i in lib.case_items(bp)]
    keys += [lib.DIAGNOSIS_KEY, lib.MANAGEMENT_KEY]
    by_item: dict[str, list[QuoteOut]] = {k: [] for k in dict.fromkeys(keys)}
    for e in entries:
        if e.diagnosis_key == lib.GENERIC and e.item_key not in by_item:
            continue  # generic quotes of items this diagnosis does not have
        by_item.setdefault(e.item_key, []).append(_out(e))
    items = []
    for key, quotes in by_item.items():
        en, ar = _labels(key)
        items.append(ItemOut(item_key=key, item_label=en, item_label_ar=ar, quotes=quotes))
    return LibraryOut(diagnosis_key=diagnosis_key, items=items)


@router.post("/{entry_id}/review", response_model=QuoteOut)
def review_quote(entry_id: str, body: ReviewIn, db: Db, user: CurrentUser) -> QuoteOut:
    uid, name = _reviewer(db, user)
    try:
        entry = lib.review(db, entry_id, action=body.action, reviewer_id=uid, reviewer_name=name,
                           lines=body.lines, generic=body.generic, note=body.note)
    except KeyError as exc:
        raise HTTPException(404, "Quote not found.") from exc
    except lib.ReferenceError as exc:
        raise HTTPException(422, str(exc)) from exc
    return _out(entry)


@router.post("", response_model=QuoteOut, status_code=201)
def add_quote(body: AddQuoteIn, db: Db, user: CurrentUser) -> QuoteOut:
    """A reviewer's own pick: other lines or another passage of the books."""
    chunk = lib.chunk_from_db(db, body.chunk_id)
    if chunk is None:
        raise HTTPException(404, "Passage not found in the knowledge base.")
    existing = db.scalar(select(func.count()).select_from(ReferenceLibraryEntry).where(
        ReferenceLibraryEntry.diagnosis_key == body.diagnosis_key,
        ReferenceLibraryEntry.item_key == body.item_key))
    draft = lib.QuoteDraft(body.diagnosis_key, body.item_key, chunk, body.lines, proposed_by="manual:reviewer",
                           note=body.note, position=int(existing or 0))
    try:
        added = lib.add_drafts(db, [draft], skip_reviewed_items=False)
    except lib.ReferenceError as exc:
        raise HTTPException(422, str(exc)) from exc
    if not added:
        raise HTTPException(409, "This exact quote is already in the library for this item.")
    uid, name = _reviewer(db, user)
    entry = db.get(ReferenceLibraryEntry, added[0])
    if body.approve:
        entry = lib.review(db, added[0], action="approve", reviewer_id=uid, reviewer_name=name)
    if body.replaces:
        old = db.get(ReferenceLibraryEntry, body.replaces)
        if old is not None and old.item_key == body.item_key and old.id != added[0]:
            lib.review(db, old.id, action="reject", reviewer_id=uid, reviewer_name=name,
                       note="Replaced by another passage.")
    return _out(entry)


@router.post("/propose")
async def propose_for_case(body: ProposeIn, db: Db) -> dict[str, Any]:
    """Search (and the selector model) suggest quotes for every item of a case."""
    from app.ai.examiner.library_cli import propose_for_case as run
    from app.ai.rag.db_search import KnowledgeSearchUnavailable

    try:
        dk, added, review = await run_in_threadpool(run, db, body.case_code, use_llm=body.use_llm)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except KnowledgeSearchUnavailable as exc:
        raise HTTPException(503, f"Book search is not available: {exc}") from exc
    return {"diagnosis_key": dk, "proposed": len(added), "auto_review": review}


@router.get("/chunks/{chunk_id}", response_model=ChunkOut)
def get_chunk(chunk_id: str, db: Db) -> ChunkOut:
    """A whole passage of the books, line by line, to pick quote lines from."""
    from app.models.knowledge import KnowledgeChunkModel

    chunk = lib.chunk_from_db(db, chunk_id)
    if chunk is None:
        raise HTTPException(404, "Passage not found in the knowledge base.")
    row = db.get(KnowledgeChunkModel, chunk_id)

    def neighbour(offset: int) -> str | None:
        return db.scalar(select(KnowledgeChunkModel.id).where(
            KnowledgeChunkModel.source_id == row.source_id,
            KnowledgeChunkModel.position == row.position + offset))

    return ChunkOut(
        chunk_id=chunk.chunk_id, source_title=chunk.source_title, chapter=chunk.chapter,
        section=chunk.section, page_start=chunk.page_start, page_end=chunk.page_end,
        lines=[ln for ln in chunk.text.split("\n") if ln.strip()],
        previous_chunk_id=neighbour(-1), next_chunk_id=neighbour(1),
    )


@router.get("/search", response_model=list[ChunkOut])
def search_passages(db: Db, q: str = Query(min_length=2, max_length=200),
                    diagnosis_key: str = Query(default="", max_length=120),
                    limit: int = Query(default=8, ge=1, le=20)) -> list[ChunkOut]:
    """Keyword search of the books (full-text index), for picking another passage.

    Pages of the chapter about the diagnosis being reviewed come first
    ("ampicillin gentamicin" for pneumonia: the Pocket Book's pneumonia section,
    not the IMCI antibiotic table that merely names both drugs more often)."""
    words = [w for w in re.split(r"[_\W]+", diagnosis_key.lower()) if len(w) >= 5][:4]
    boost = " + ".join(f"(CASE WHEN lower(coalesce(c.chapter, '')) LIKE :w{i} THEN 1 ELSE 0 END)"
                       for i in range(len(words))) or "0"
    params: dict[str, Any] = {"q": q, "n": limit, **{f"w{i}": f"%{w}%" for i, w in enumerate(words)}}
    rows = db.execute(text(
        "SELECT c.id, s.title, c.chapter, c.section, c.page_start, c.page_end, c.text "
        "FROM knowledge_chunks c JOIN knowledge_sources s ON s.id = c.source_id "
        "WHERE s.status = 'active' AND c.tsv @@ websearch_to_tsquery('english', :q) "
        f"ORDER BY ({boost}) > 0 DESC, ts_rank(c.tsv, websearch_to_tsquery('english', :q)) DESC LIMIT :n"
    ), params).all()
    return [ChunkOut(
        chunk_id=r.id, source_title=r.title, chapter=r.chapter, section=r.section,
        page_start=r.page_start, page_end=r.page_end,
        lines=[ln for ln in r.text.split("\n") if ln.strip()], previous_chunk_id=None, next_chunk_id=None,
    ) for r in rows]
