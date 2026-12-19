"""Split a chunk into short verbatim passages: the unit a citation quotes.

A chunk (~1-2 book pages) is what recall finds; a passage (a few lines) is
what the report shows, so it is ranked and checked on its own.  Passages are
windows of whole lines and keep their offsets, so the quoted text is always
an exact excerpt of the stored chunk.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field

from .models import KnowledgeChunk
from .repair import section_spans

# Guideline chart pages are tables whose columns the text extraction
# interleaves; short windows keep each quote to one row of the chart.
MAX_CHARS = {"prose": 360, "chart": 200}
# Sources laid out as charts/tables (the IMCI chart booklet): short passages,
# stricter readability.  Prose guidelines (the WHO Pocket Book) read like a
# textbook.
CHART_SOURCES = frozenset({"who-imci-chart-booklet"})


def is_chart(chunk: KnowledgeChunk) -> bool:
    return chunk.source_id in CHART_SOURCES
_MIN_LETTERS = 25


@dataclass
class Passage:
    passage_id: str
    chunk_id: str
    position: int
    start: int
    end: int
    section: str | None
    text: str
    embedding: list[float] | None = field(default=None, repr=False)


def split_passages(chunk: KnowledgeChunk) -> list[Passage]:
    text = chunk.text
    limit = MAX_CHARS["chart" if is_chart(chunk) else "prose"]
    # Section headings exist only in the textbook; chart pages have none.
    spans = section_spans(text) if chunk.source_type == "textbook" else []

    def section_at(offset: int) -> str | None:
        for name, a, b in spans:
            if a <= offset < b:
                return name
        return chunk.section

    lines = [(m.start(), m.end()) for m in re.finditer(r"[^\n]+", text)]
    windows: list[tuple[int, int]] = []
    current: list[tuple[int, int]] = []  # line spans of the open window
    for a, b in lines:
        heading_here = any(a == s for _, s, _ in spans)
        if not current:
            current = [(a, b)]
            continue
        too_long = b - current[0][0] > limit
        if too_long or heading_here:
            carry: list[tuple[int, int]] = []
            # A label that ends the window ("2. Complete blood picture :") goes
            # with the lines it introduces, not with the text before it.
            if too_long and len(current) > 1 and text[current[-1][0]:current[-1][1]].rstrip().endswith(":"):
                carry = [current.pop()]
            windows.append((current[0][0], current[-1][1]))
            current = [*carry, (a, b)]
        else:
            current.append((a, b))
    start = current[0][0] if current else None
    end = current[-1][1] if current else None
    if start is not None:
        windows.append((start, end))

    # Fold tiny windows (a lone heading, a page artefact) into the next one.
    merged: list[tuple[int, int]] = []
    carry: int | None = None
    for a, b in windows:
        a = carry if carry is not None else a
        if len(re.findall(r"[A-Za-z]", text[a:b])) < _MIN_LETTERS:
            carry = a
            continue
        merged.append((a, b))
        carry = None
    if carry is not None:
        if merged:
            merged[-1] = (merged[-1][0], windows[-1][1])
        else:
            merged.append((carry, windows[-1][1]))

    return [
        Passage(
            passage_id=f"{chunk.chunk_id}#p{i}",
            chunk_id=chunk.chunk_id,
            position=i,
            start=a,
            end=b,
            section=section_at(a) if spans else chunk.section,
            text=text[a:b].strip(),
        )
        for i, (a, b) in enumerate(merged)
        if text[a:b].strip()
    ]


# --- Readability of an OCR'd passage -----------------------------------------
# Scanned tables come out as column fragments ("oe in Various areas", "| No
# change Wasting due to PEM or", "Air En Decreased").  The words are real, so a
# vocabulary check passes them; what gives them away is the line shape.
_SHORT_OK = frozenset({
    "a", "an", "as", "at", "be", "by", "do", "if", "in", "is", "it", "no", "of", "on", "or", "so",
    "to", "up", "we", "iv", "im", "mg", "kg", "ml", "rr", "hr", "bp", "o2", "ors"})
_JUNK_CHARS = re.compile(r"[|=~«»“”_<>\\]")
_TOKEN = re.compile(r"[A-Za-z][A-Za-z'’-]*|\d+(?:\.\d+)?")


# On a chart page, one extracted line that holds several "Label:" cells ran
# across columns ("If yes, ask: Look, listen, feel*: Any danger sign Pink: Give").
_CELL_LABEL = re.compile(r"\w\*?:\s+\S")


def _cut_word(word: str, vocab: Mapping[str, int] | None, *, end: bool) -> bool:
    """A word the scan cut at a line edge: unknown to the corpus, but the start
    ("havin", "cou") or the end ("ted") of a word it knows.  A rare whole word
    ("coryza") is kept."""
    w = word.lower()
    if vocab is None or len(w) < 2 or not w.isalpha() or vocab.get(w, 0) >= 2:
        return False
    if end:
        return any(len(k) > len(w) and k.startswith(w) and n >= 2 for k, n in vocab.items())
    return any(len(k) > len(w) and k.endswith(w) and n >= 2 for k, n in vocab.items())


def line_is_clean(line: str, *, chart: bool = False, vocab: Mapping[str, int] | None = None) -> bool:
    """A line a reader can follow: several words, few stray symbols or word fragments."""
    if chart and len(_CELL_LABEL.findall(line)) >= 2:
        return False
    edge = re.findall(r"[A-Za-z]+", line)
    if edge and (_cut_word(edge[-1], vocab, end=True) and not re.search(r"[.:?)]\s*$", line)
                 or edge[0][0].islower() and _cut_word(edge[0], vocab, end=False)):
        return False
    stripped = line.strip().lstrip("-•*‘' \t").strip()
    if not stripped.strip(".:;,"):
        return False
    tokens = _TOKEN.findall(stripped)
    words = [t for t in tokens if t[0].isalpha()]
    if len(words) < 2:
        # A one-word heading ("Auscultation", "Investigations:") is fine on its own line.
        return len(words) == 1 and len(words[0]) >= 5 and len(stripped) <= 40 and not _JUNK_CHARS.search(stripped)
    junk = len(_JUNK_CHARS.findall(stripped))
    if junk > max(1, len(stripped) // 25):
        return False
    fragments = sum(1 for w in words if len(w) <= 2 and w.lower() not in _SHORT_OK)
    if fragments / len(words) > 0.2:
        return False
    # A table cell ("affected lobe", "Type of breathing") is short and does not
    # end like a sentence or a label; a real line has several words or does.
    return len(words) >= 4 or bool(re.search(r"[.:?),]\s*$", stripped)) and len(words) >= 2


def readability(text: str, *, chart: bool = False, vocab: Mapping[str, int] | None = None) -> float:
    """Share of the passage's characters that sit on clean lines (0-1)."""
    lines = [ln for ln in text.split("\n") if ln.strip()]
    total = sum(len(ln) for ln in lines)
    if not total:
        return 0.0
    return round(sum(len(ln) for ln in lines if line_is_clean(ln, chart=chart, vocab=vocab)) / total, 3)


def readable_lines(text: str, *, chart: bool = False, vocab: Mapping[str, int] | None = None) -> str:
    """The passage without its debris lines (each kept line is verbatim).

    A short line that starts in lower case continues the line above it ("or
    skin infection,"); when that line was dropped, the wrap is an orphan
    fragment and goes too.
    """
    kept: list[str] = []
    previous_kept = True
    for ln in text.split("\n"):
        if not ln.strip():
            continue
        clean = line_is_clean(ln, chart=chart, vocab=vocab)
        if clean and not previous_kept and _is_wrap(ln):
            clean = False
        if clean:
            kept.append(ln)
        previous_kept = clean
    return "\n".join(kept).strip()


def _is_wrap(line: str) -> bool:
    """A short continuation line: lower-case start, fewer than 5 words."""
    stripped = line.strip()
    words = [t for t in _TOKEN.findall(stripped) if t[0].isalpha()]
    return bool(stripped) and stripped[0].islower() and len(words) < 5
