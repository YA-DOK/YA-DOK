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
from collections.abc import Mapping
from typing import Any

from app.ai.rag.models import RetrievedEvidence
from app.ai.rag.passages import is_chart, readability, readable_lines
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
# Candidates per lookup before the chapter filter: other chapters (thalassaemia,
# rheumatic fever) also say "complete blood picture", so look past them.
_CANDIDATES = 25
# For these items a textbook passage must come from the matching section: a
# history page is no reference for a treatment plan, nor for taking a
# temperature ("foreign body aspiration" shares only the word "body").
_STRICT_SECTION = frozenset({
    "treatments_and_management", "final_diagnosis",
    "physical_examination", "laboratory_tests", "imaging",
})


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


_SEMANTIC_PREFIX = {
    "history_taking": "History taking: ask about",
    "physical_examination": "Physical examination:",
    "reassessment": "Physical examination:",
    "laboratory_tests": "Investigations:",
    "imaging": "Investigations:",
}


def semantic_text(item: dict[str, Any] | None, fallback: str, category: str = "history_taking") -> str:
    """What an item means, for its embedding: its name and teaching point.

    The same function builds the texts embedded up front (one batch per
    evaluation) and the ones looked up per action, so they always match.
    """
    from .labels import item_label  # local: labels has no RAG dependency

    name = item_label(str(item.get("id") or fallback), item) if item else fallback
    teaching = str((item or {}).get("teaching_point") or "").strip()
    prefix = _SEMANTIC_PREFIX.get(category, "")
    return " ".join(x for x in (prefix, f"{name}.", teaching) if x)


def diagnosis_semantic_text(diagnosis: str) -> str:
    return f"Diagnosis of {diagnosis}: clinical features and diagnostic criteria."


def management_semantic_text(topic: str) -> str:
    return f"Treatment and management of {topic}."


# A passage is cited only if it is about the item: close in meaning AND naming
# the item (one of its specific words; calibrated on bge-m3).
SUPPORT_SEMANTIC_WITH_TERMS = 0.45
# Words of the semantic text that name a section or an action, not the item:
# "History of contact ... the treatment" must not support "check allergies
# before planning treatment".
_GENERIC_TERMS = frozenset(tokenize(
    "history taking ask about physical examination investigations look for signs check assess "
    "evaluate before planning treatment management identify main clinical presentation context "
    "interpret laboratory results diagnosis features criteria"))
# Guideline chart pages are tables whose columns the PDF text interleaves, so
# a close vector alone is not enough there: the line must also share the
# item's words, and a textbook passage of the same strength is preferred.
SUPPORT_SEMANTIC_GUIDELINE = 0.55
GUIDELINE_RANK = 0.8
# Share of a quote that must sit on readable lines (passages.readability): a
# scanned table or a chart whose columns ran together is never quoted.  Chart
# rows are judged more strictly, since their cross-column garble reads as text.
READABLE_MIN = {"prose": 0.8, "chart": 0.9}


_VOCABULARIES: dict[int, Counter[str]] = {}


def corpus_vocabulary(rag: KnowledgeRetriever) -> Counter[str] | None:
    """Word counts of the whole knowledge base (once per retriever), to spot cut words."""
    index = getattr(rag, "index", None)
    chunks = getattr(index, "chunks", None)
    if not chunks:
        return None
    key = id(rag)
    if key not in _VOCABULARIES:
        from app.ai.rag.repair import build_vocabulary

        _VOCABULARIES.clear()  # one live retriever at a time
        _VOCABULARIES[key] = build_vocabulary(chunks)
    return _VOCABULARIES[key]


class ReferenceFinder:
    def __init__(
        self, rag: KnowledgeRetriever, diagnosis_query: str, *, age_months: float | None = None
    ) -> None:
        self.rag = rag
        self.vectors = getattr(rag, "query_vectors", None)
        self.used: Counter[str] = Counter()
        self.quoted: set[str] = set()
        self.semantic_ready = False
        self.vocab = corpus_vocabulary(rag)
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

    async def prefetch(self, texts: list[str]) -> int:
        """Embed every semantic text of this evaluation in one batch call."""
        if self.vectors is None or not getattr(self.rag, "semantic", False):
            return 0
        count = await self.vectors.prefetch(texts)
        wanted = [t for t in texts if t]
        self.semantic_ready = bool(wanted) and all(self.vectors.get(t) is not None for t in wanted)
        return count

    @property
    def search_mode(self) -> str:
        """``hybrid`` when every lookup of this report had its embedding, else ``keyword``."""
        return "hybrid" if self.semantic_ready else "keyword"

    def find(
        self, query: str, category: str, *, limit: int = 1, semantic_text: str | None = None
    ) -> list[RetrievedEvidence]:
        query = english_words(query)
        query_vector = self.vectors.get(semantic_text) if self.vectors is not None else None
        if not query and query_vector is None:
            return []
        wanted_section = _SECTION_FOR_CATEGORY.get(category)
        if query_vector is not None:
            hits = self.rag.retrieve(
                query, limit=_CANDIDATES, min_coverage=_MIN_COVERAGE, min_score=_MIN_SCORE,
                query_vector=query_vector, prefer_section=wanted_section,
            )
        else:
            hits = self.rag.retrieve(query, limit=_CANDIDATES, min_coverage=_MIN_COVERAGE, min_score=_MIN_SCORE)
        terms = set(tokenize(query))
        needed = min(2, len(terms))
        # The item's own words (label + teaching point), for the semantic support check.
        specific = (terms | set(tokenize(english_words(semantic_text or "")))) - _GENERIC_TERMS
        ranked: list[tuple[float, RetrievedEvidence]] = []
        for hit in hits:
            if hit.semantic is None:
                hit = self._focus(hit, wanted_section, query)
            elif hit.passage_section and hit.passage_section != hit.chunk.section:
                hit = hit.model_copy(update={
                    "chunk": hit.chunk.model_copy(update={"section": hit.passage_section})})
            if (readable_lines(hit.passage, chart=is_chart(hit.chunk), vocab=self.vocab)
                    or hit.passage).strip() in self.quoted:
                continue  # the report never quotes the same passage twice
            if not self._eligible(hit, category):
                continue
            if not self._supports(hit, terms, needed, self.vocab, specific=specific):
                continue
            rank = hit.score
            if wanted_section and hit.chunk.section == wanted_section:
                rank *= _SECTION_BONUS
            if hit.semantic is not None:
                # Rerank by how close the quoted passage is to the item.
                rank *= max(hit.semantic, 0.0) ** 2
                # Exact passages never repeat (self.quoted), so another passage of a
                # cited chunk (respiratory rate, then work of breathing) is only
                # mildly penalised.
                rank /= 1 + 0.1 * self.used[hit.chunk.chunk_id]
                if is_chart(hit.chunk):
                    rank *= GUIDELINE_RANK
            else:
                rank /= 1 + self.used[hit.chunk.chunk_id]
            ranked.append((rank, hit))
        ranked.sort(key=lambda pair: pair[0], reverse=True)
        chosen = [
            hit.model_copy(update={"passage": readable_lines(
                hit.passage, chart=is_chart(hit.chunk), vocab=self.vocab) or hit.passage})
            for _, hit in ranked[:limit]
        ]
        for hit in chosen:
            self.used[hit.chunk.chunk_id] += 1
            self.quoted.add(hit.passage.strip())
        return chosen

    @staticmethod
    def _supports(hit: RetrievedEvidence, terms: set[str], needed: int,
                  vocab: Mapping[str, int] | None = None, *, specific: set[str] | None = None) -> bool:
        """Does the quoted passage actually support the item (and can it be read)?"""
        chart = is_chart(hit.chunk)
        # Shape decides whether a passage is quotable; the vocabulary only trims
        # cut lines from the quote (readable_lines), so one cut word does not veto it.
        if readability(hit.passage, chart=chart) < READABLE_MIN["chart" if chart else "prose"]:
            return False
        if hit.semantic is not None:
            words = set(tokenize(f"{hit.chunk.chapter or ''} {hit.passage}"))
            shared = len(terms & words)
            # Meaning alone is not support: every history page of the chapter
            # "sounds like" an allergy question, and a chart line that shares only
            # action words ("check", "treatment") is about something else.  The
            # quoted passage itself must name the item.
            names_item = bool(specific & set(tokenize(hit.passage))) if specific else shared >= needed
            if chart:
                return hit.semantic >= SUPPORT_SEMANTIC_GUIDELINE and shared >= needed and names_item
            return hit.semantic >= SUPPORT_SEMANTIC_WITH_TERMS and names_item
        # Keyword-only mode: one shared word is chance ("fasting" vs "fast breathing").
        chunk_terms = set(tokenize(f"{hit.chunk.chapter or ''} {hit.chunk.text}"))
        return len(terms & chunk_terms) >= needed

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
        if is_chart(chunk):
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


_SECTION_NUMBER = re.compile(r"^((?:\d+|A\d+)(?:\.\d+)*)\s")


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
            # A title that is only the diagnosis ("4.2 Pneumonia") names it even
            # when another title repeats the word ("4.3 Complications of pneumonia").
            content = {w for w in ws if not w.isdigit()}
            if any(spread[w] == 1 for w in ws & wanted) or (content and content <= wanted):
                found.setdefault(source_id, set()).add(title)
        # Sub-sections of a found section belong to it ("4.2.1 Severe pneumonia"
        # under "4.2 Pneumonia").
        numbers = [m.group(1) for t in found.get(source_id, ()) if (m := _SECTION_NUMBER.match(t))]
        for title in chapter_titles:
            m = _SECTION_NUMBER.match(title)
            if m and any(m.group(1).startswith(n + ".") for n in numbers):
                found.setdefault(source_id, set()).add(title)
        if source_id not in found and phrases:
            for title in chapter_titles:
                lowered = title.lower()
                if any(re.search(rf"\b{re.escape(p)}\b", lowered) for p in phrases):
                    found.setdefault(source_id, set()).add(title)
    return found
