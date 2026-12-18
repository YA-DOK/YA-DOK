"""Pick the textbook/guideline passage that supports one evaluated item.

Rules (2026-12-18, after every action cited the same p.14 chunk):

* The query is built from the case blueprint (item label, category, teaching
  point), never from the student's words, so an Arabic question finds the same
  passage as an English one.
* In a source that has a chapter named after the case's diagnosis, only that
  chapter is eligible (textbook "Pneumonia and Empyema" for pneumonia).  In a
  source without one (IMCI is organised by symptom) any chapter is eligible,
  but the passage must match most of the item query.
* A passage in the section that matches the item (history, examination,
  investigations, diagnosis, management) is preferred.
* A passage already cited loses rank each time it is reused.
* When nothing relevant is found the item gets no reference: a missing citation
  is better than a wrong one.
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Any

from app.ai.rag.models import RetrievedEvidence
from app.ai.rag.repair import section_spans
from app.ai.rag.retriever import KnowledgeRetriever, best_passage
from app.ai.rag.text import tokenize

_SECTION_FOR_CATEGORY: dict[str, str] = {
    "history_taking": "History taking",
    "physical_examination": "Physical examination",
    "laboratory_tests": "Investigations",
    "imaging": "Investigations",
    "final_diagnosis": "Diagnosis",
    "treatments_and_management": "Treatment and management",
}
_SECTION_BONUS = 1.3
_GUIDELINE_CHARS = 200
_MIN_COVERAGE = 0.25
_MIN_SCORE = 2.0
_UNSCOPED_MIN_COVERAGE = 0.7
# For these items a textbook passage must come from the matching section: a
# history page is no reference for a treatment plan.
_STRICT_SECTION = frozenset({"treatments_and_management", "final_diagnosis"})


def english_words(text: str) -> str:
    """Latin-script words only: the knowledge base is English."""
    return " ".join(re.findall(r"[A-Za-z][A-Za-z\-']+", text or ""))


def item_query(item: dict[str, Any] | None, fallback: str = "", *, teaching: bool = False) -> str:
    """Search words for a blueprint item: its label and category.

    The teaching point is added only on request (history items have no label);
    its generic words ("interpret", "context") otherwise drown the label.
    """
    if not item:
        return english_words(fallback.replace("_", " "))
    parts = [
        str(item.get("label") or ""),
        str(item.get("category") or "").replace("_", " "),
        str(item.get("teaching_point") or "") if teaching else "",
    ]
    return english_words(" ".join(parts)) or english_words(fallback.replace("_", " "))


class ReferenceFinder:
    def __init__(
        self, rag: KnowledgeRetriever, diagnosis_query: str, *, age_months: float | None = None
    ) -> None:
        self.rag = rag
        self.used: Counter[str] = Counter()
        self.quoted: set[str] = set()
        self.topic_chapters = topic_chapters(rag, english_words(diagnosis_query))
        # The diagnosis words that name a chapter ("pneumonia"), for short
        # treatment/diagnosis queries; generic words ("community acquired")
        # would pull unrelated chapters.
        named = {w for titles in self.topic_chapters.values() for t in titles for w in tokenize(t)}
        self.diagnosis_words = " ".join(
            w for w in dict.fromkeys(tokenize(english_words(diagnosis_query))) if w in named
        ) or english_words(diagnosis_query)
        # IMCI splits young infants (< 2 months) from older children.
        self.skip_young_infant = isinstance(age_months, (int, float)) and age_months >= 2

    def _eligible(self, hit: RetrievedEvidence, category: str) -> bool:
        chapter = (hit.chunk.chapter or "").lower()
        if self.skip_young_infant and "young infant" in chapter:
            return False
        if (
            category in _STRICT_SECTION
            and hit.chunk.source_type == "textbook"
            and hit.chunk.section != _SECTION_FOR_CATEGORY[category]
        ):
            return False
        chapters = self.topic_chapters.get(hit.chunk.source_id)
        if chapters is None:
            # No chapter of this source is about the diagnosis: accept only a
            # passage that matches most of the item query.
            return hit.coverage >= _UNSCOPED_MIN_COVERAGE
        return hit.chunk.chapter in chapters

    def find(self, query: str, category: str, *, limit: int = 1) -> list[RetrievedEvidence]:
        query = english_words(query)
        if not query:
            return []
        hits = self.rag.retrieve(
            query, limit=10, min_coverage=_MIN_COVERAGE, min_score=_MIN_SCORE
        )
        wanted_section = _SECTION_FOR_CATEGORY.get(category)
        terms = set(tokenize(query))
        needed = min(2, len(terms))
        ranked: list[tuple[float, RetrievedEvidence]] = []
        for hit in hits:
            hit = self._focus(hit, wanted_section, query)
            if hit.passage.strip() in self.quoted:
                continue  # the report never quotes the same passage twice
            if not self._eligible(hit, category):
                continue
            # One shared word is chance ("fasting" vs "fast breathing").
            chunk_terms = set(tokenize(f"{hit.chunk.chapter or ''} {hit.chunk.text}"))
            if len(terms & chunk_terms) < needed:
                continue
            rank = hit.score
            if wanted_section and hit.chunk.section == wanted_section:
                rank *= _SECTION_BONUS
            rank /= 1 + self.used[hit.chunk.chunk_id]
            ranked.append((rank, hit))
        ranked.sort(key=lambda pair: pair[0], reverse=True)
        chosen = [hit for _, hit in ranked[:limit]]
        for hit in chosen:
            self.used[hit.chunk.chunk_id] += 1
            self.quoted.add(hit.passage.strip())
        return chosen

    @staticmethod
    def _focus(hit: RetrievedEvidence, wanted_section: str | None, query: str) -> RetrievedEvidence:
        """Quote from the part of the chunk that answers the action.

        A textbook chunk can span two sections (the end of the examination and
        the start of the investigations); a CBC is then quoted from, and
        labelled with, the investigations part.  Guideline chart pages are
        tables whose columns the text extraction interleaves, so only their
        best one or two lines are quoted.
        """
        chunk = hit.chunk
        terms = tokenize(query)
        if chunk.source_type == "guideline":
            return hit.model_copy(update={"passage": best_passage(chunk.text, terms, max_chars=_GUIDELINE_CHARS)})
        spans = section_spans(chunk.text)
        if wanted_section and chunk.section != wanted_section:
            part = next(((a, b) for name, a, b in spans if name == wanted_section), None)
            if part is not None:
                passage = best_passage(chunk.text[part[0]:part[1]], terms)
                return hit.model_copy(update={
                    "passage": passage,
                    "chunk": chunk.model_copy(update={"section": wanted_section}),
                })
        return hit


# IMCI is organised by symptom, so no chapter title names a diagnosis.  This
# map (read from the booklet's contents, build.IMCI_CHAPTERS) says which of its
# chapters assess and treat each diagnosis.  Keys are tokenize() forms.
GUIDELINE_TOPICS: dict[str, tuple[str, ...]] = {
    "pneumonia": ("cough or difficult breathing", "oral antibiotics"),
    "bronchiolitis": ("cough or difficult breathing",),
    "asthma": ("cough or difficult breathing", "salbutamol"),
    "wheez": ("cough or difficult breathing", "salbutamol"),
    "diarrhea": ("diarrhoea and dehydration", "dehydration plans"),
    "gastroenteritis": ("diarrhoea and dehydration", "dehydration plans"),
    "dehydration": ("diarrhoea and dehydration", "dehydration plans"),
    "dysentery": ("diarrhoea and dehydration", "oral antibiotics"),
    "malaria": ("fever and malaria", "antimalarials"),
    "measle": ("fever and malaria / measles", "vitamin a"),
    "meningiti": ("general danger signs", "fever and malaria"),
    "otiti": ("ear problem", "oral antibiotics"),
    "malnutrition": ("acute malnutrition", "sam"),
    "anemia": ("anaemia", "iron"),
}


def topic_chapters(rag: KnowledgeRetriever, diagnosis_query: str) -> dict[str, set[str]]:
    """Per source, the chapters whose title names the diagnosis.

    A title word counts only if it is specific to one chapter of that source
    ("pneumonia" yes, "acute" no).  Sources with no such chapter are left out
    and searched without a chapter filter, under a stricter match.
    """
    wanted = set(tokenize(diagnosis_query))
    chunks = getattr(getattr(rag, "index", None), "chunks", None) or []
    titles: dict[str, set[str]] = {}
    for chunk in chunks:
        if chunk.chapter:
            titles.setdefault(chunk.source_id, set()).add(chunk.chapter)
    phrases = [p for w in wanted for p in GUIDELINE_TOPICS.get(w, ())]
    found: dict[str, set[str]] = {}
    for source_id, chapter_titles in titles.items():
        words = {title: set(tokenize(title)) for title in chapter_titles}
        spread = Counter(word for ws in words.values() for word in ws)
        for title, ws in words.items():
            if any(spread[w] == 1 for w in ws & wanted):
                found.setdefault(source_id, set()).add(title)
        if source_id not in found and phrases:
            for title in chapter_titles:
                lowered = title.lower()
                if any(re.search(rf"\b{re.escape(p)}\b", lowered) for p in phrases):
                    found.setdefault(source_id, set()).add(title)
    return found
