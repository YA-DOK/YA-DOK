"""Repair OCR'd knowledge chunks in place: chapters, sections and broken words.

The textbook "Clinical Cases in Paediatrics" was OCR'd from a scan.  The
page-range chapter table used at ingestion missed several chapters (pages 12-18
are Pneumonia, not Bronchial Asthma) and its section labels drift.  The OCR
also splits words across lines ("pneumo / nia") and keeps scan debris lines.

This module fixes the stored JSONL without the original scan:

* chapters come from a table curated by reading every chunk against the book's
  table of contents (``chapter_confidence="curated"``);
* sections are re-derived from the headings found inside the text;
* a word split across a line break or a space is joined only when the joined
  word occurs elsewhere in the corpus and at least one half does not stand on
  its own (vocabulary check, no guessing);
* debris lines with no recognisable word are dropped;
* each chunk gets a ``quality`` score (share of recognisable words) that the
  retriever uses to prefer clean passages.

Run once after (re)building the source:
    python -m app.ai.rag.repair            # rewrites data/knowledge/*.chunks.jsonl
Running it again is safe: text, chapters and sections stay the same and only
the quality scores may move by a point.
"""
from __future__ import annotations

import argparse
import re
from collections import Counter
from pathlib import Path

from .models import KnowledgeChunk
from .retriever import load_chunks, write_chunks

TEXTBOOK_ID = "clinical-cases-paediatrics"

# (first chunk number, chapter).  Read against the table of contents in chunk
# 0001; a chunk that starts with the previous chapter's one-line diagnosis and
# then opens the next chapter belongs to the next chapter.
CURATED_CHAPTERS: dict[str, list[tuple[int, str | None]]] = {
    TEXTBOOK_ID: [
        (1, None),  # cover and table of contents
        (2, "Bronchial Asthma"),
        (16, "Pneumonia and Empyema"),
        (25, "Rheumatic Fever and Rheumatic Heart Disease"),
        (34, "Rheumatic Chorea"),
        (39, "Congenital Acyanotic Heart Disease (VSD, PDA, ASD)"),
        (48, "Fallot's Tetralogy"),
        (52, "Protein Energy Malnutrition"),
        (63, "Rickets"),
        (72, "Diarrhoea and Dehydration"),
        (81, "Acute Glomerulonephritis"),
        (89, "Nephrotic Syndrome"),
        (96, "Thalassemia"),
        (104, "Acute Hemolytic Anemia (G6PD Deficiency)"),
        (108, "Purpura (ITP, Henoch-Schonlein, Acute Leukemia)"),
        (119, "Down's Syndrome"),
        (126, "Cretinism (Congenital Hypothyroidism)"),
        (130, "Poliomyelitis"),
        (136, "Cerebral Palsy"),
    ]
}

_SECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("Introduction", re.compile(r"^\W*introduct", re.IGNORECASE)),
    ("History taking", re.compile(r"^\W*(?:[ivxl1]+\W+)?(?:\w{0,4}\W*)?history\s*tak", re.IGNORECASE)),
    ("Physical examination", re.compile(r"^\W*(?:[ivxl1]+\W+)?(?:clinical\s+|physical\s+)?examination\b", re.IGNORECASE)),
    # OCR often eats the "I" or prefixes noise: "WT nvestigations ."
    ("Investigations", re.compile(r"^\W*(?:[ivxl1]+\W+|[A-Za-z]{1,3}\W+)?i?nvestigations?\b", re.IGNORECASE)),
    ("Diagnosis", re.compile(r"^\W*diagnosis\W*$", re.IGNORECASE)),
    ("Complications", re.compile(r"^\W*(?:\d+\W+)?complications?\b", re.IGNORECASE)),
    ("Treatment and management", re.compile(r"^\W*(?:\d+\W+)?(?:treatment|management)\b", re.IGNORECASE)),
]

_WORD = re.compile(r"[A-Za-z]+")
_LINE_BREAK_SPLIT = re.compile(r"([A-Za-z]{2,})(-?)\n([a-z]{2,})")
_SPACE_SPLIT = re.compile(r"\b([A-Za-z]{2,}) ([a-z]{2,})\b")


def build_vocabulary(chunks: list[KnowledgeChunk]) -> Counter[str]:
    vocab: Counter[str] = Counter()
    for chunk in chunks:
        # Born-digital text is trustworthy: weight it so its spellings dominate.
        weight = 1 if chunk.ocr else 3
        for word in _WORD.findall(chunk.text):
            vocab[word.lower()] += weight
    return vocab


def _should_join(left: str, right: str, vocab: Counter[str], *, hyphen: bool = False) -> bool:
    joined = (left + right).lower()
    if len(joined) < 6 or vocab[joined] < 2:
        return False
    if hyphen:
        return True
    weakest = min(vocab[left.lower()], vocab[right.lower()])
    return weakest * 2 <= vocab[joined]


def join_broken_words(text: str, vocab: Counter[str]) -> str:
    def across_lines(match: re.Match[str]) -> str:
        left, hyphen, right = match.group(1), match.group(2), match.group(3)
        if _should_join(left, right, vocab, hyphen=bool(hyphen)):
            return left + right
        return match.group(0)

    def within_line(match: re.Match[str]) -> str:
        left, right = match.group(1), match.group(2)
        if _should_join(left, right, vocab):
            return left + right
        return match.group(0)

    text = _LINE_BREAK_SPLIT.sub(across_lines, text)
    return _SPACE_SPLIT.sub(within_line, text)


def _known(word: str, vocab: Counter[str]) -> bool:
    return len(word) >= 3 and vocab[word.lower()] >= 3


def is_debris(line: str, vocab: Counter[str]) -> bool:
    """Scan debris such as "a | I!" or "Ul": no number, no word of four letters
    or more, and no short word that the corpus uses often ("Ask for :" stays)."""
    stripped = line.strip()
    if not stripped or re.search(r"[A-Za-z]{4,}|\d", stripped):
        return False
    return not any(vocab[w.lower()] >= 5 for w in _WORD.findall(stripped) if len(w) >= 2)


# Running page header of the scanned textbook, OCR-garbled ("Ofinical Pediat
# es cumonia", "Clinical Pediatrics -12- ~netine"), and bare page numbers
# ("-15- Ps", "rics ~89.").  Only short lines: a real sentence may mention a
# page range ("See Basic Clinical Pediatrics (pages 87-89)").
_RUNNING_TITLE = re.compile(r"(?i)pa?edia|ediat")
_PAGE_NUMBER = re.compile(r"(?:^|[\s,.(;|])[-–~=“\"]\s?\d{1,3}\s?(?:[-–.)]|\(\))(?![\d%])|(?:^|[\s|])\d{2,3}-\s")
_HEADER_MAX_CHARS = 60


def is_running_header(line: str) -> bool:
    stripped = line.strip()
    if not stripped or len(stripped) >= _HEADER_MAX_CHARS or re.search(r"(?i)\bsee\b|pages?\b", stripped):
        return False
    return bool(_RUNNING_TITLE.search(stripped) or _PAGE_NUMBER.search(stripped))


def _clean_heading(line: str) -> str:
    """A short OCR-garbled section heading ("WT nvestigations .") becomes its name."""
    stripped = line.strip()
    if len(stripped) <= 30:
        for name, pattern in _SECTION_PATTERNS:
            if name in ("Investigations", "Physical examination", "History taking") and pattern.search(stripped):
                return f"{name}:"
    return line


def drop_debris_lines(text: str, vocab: Counter[str]) -> str:
    return "\n".join(
        _clean_heading(line) for line in text.split("\n")
        if not is_debris(line, vocab) and not is_running_header(line)
    ).strip()


def text_quality(text: str, vocab: Counter[str]) -> float:
    words = [w for w in _WORD.findall(text) if len(w) >= 3]
    if not words:
        return 0.0
    return round(sum(_known(w, vocab) for w in words) / len(words), 3)


def _chunk_number(chunk: KnowledgeChunk) -> int:
    tail = chunk.chunk_id.rsplit(":", 1)[-1]
    return int(tail) if tail.isdigit() else 0


def curated_chapter(source_id: str, number: int) -> str | None:
    table = CURATED_CHAPTERS.get(source_id) or []
    chapter: str | None = None
    for first, title in table:
        if number >= first:
            chapter = title
    return chapter


def _headings(text: str) -> list[str]:
    found = []
    for line in text.split("\n")[:400]:
        for name, pattern in _SECTION_PATTERNS:
            if pattern.search(line.strip()):
                found.append(name)
                break
    return found


def section_spans(text: str) -> list[tuple[str, int, int]]:
    """(section, start, end) for each heading found inside a chunk's text."""
    marks: list[tuple[str, int]] = []
    offset = 0
    for line in text.split("\n"):
        for name, pattern in _SECTION_PATTERNS:
            if pattern.search(line.strip()):
                marks.append((name, offset))
                break
        offset += len(line) + 1
    return [(name, start, marks[i + 1][1] if i + 1 < len(marks) else len(text))
            for i, (name, start) in enumerate(marks)]


# Lines a person corrected against the book because evaluator citations quote
# them (2026-12-19).  Exact (old, new) pairs, applied once: a pair whose old
# text is gone is a no-op.  The respiratory-rate cut-offs are the WHO/IMCI
# values the book prints (< 2 months >= 60, 2-12 months >= 50, 1-5 years >= 40).
CURATED_TEXT_FIXES: dict[str, list[tuple[str, str]]] = {
    "clinical-cases-paediatrics:0019": [
        ("- Rapid weak pulse (septic shock in se\n", "- Rapid weak pulse (septic shock in septicemia).\n"),
        ("\npticemia).\n", "\n"),
        ("Respiratory rate’: |\n", "Respiratory rate:\n"),
        ("- Tachypnoea 1s considered when RR: ;\n", "- Tachypnoea is considered when RR:\n"),
        ("* Inthe first 2 months ===” >60 cycles/min.", "* In the first 2 months: > 60 cycles/min."),
        ("* 2m-ly ===> >50 cycles/min.", "* 2 months - 1 year: > 50 cycles/min."),
        ("* >Lly= _-=-==> >40 cycles/min.", "* > 1 year: > 40 cycles/min."),
        # A sentence wrapped over two lines, and an OCR bullet.
        ("inverted breathing\nin addition to the tachypnoea", "inverted breathing in addition to the tachypnoea"),
        ("Pulse :\n. Tachycardia.", "Pulse :\n- Tachycardia."),
    ],
    # History list (book p. 14): each line's wrap came out on its own line,
    # after the next item; lines rebuilt from those fragments (the word cut at
    # the column edge, "havin", completed).
    "clinical-cases-paediatrics:0018": [
        ((": History of preceding diseases as measles,\nor skin infection,\n"
          "= History of contact with anyone havin\nmembers especially tuberculosis).\n"
          "= History of similar condition in the past, and the treatment\nto treatment.\n"),
         ("- History of preceding diseases as measles, or skin infection.\n"
          "- History of contact with anyone having tuberculosis (especially family members).\n"
          "- History of similar condition in the past, and the response to treatment.\n")),
        # The symptom line and the preceding-diseases line were split the same
        # way; their wraps sat at the end of the chunk.  OCR bullets ("a", "e",
        # "=", ":") read as "-".
        ("a Age of the patient.\n‘ The symptoms (fever, cou\nthey begin?\n",
         ("- Age of the patient.\n- The symptoms (fever, cough, tachypnoea, abdominal or chest pain), "
          "when did they begin?\n")),
        ("\ngh, tachypnoea, abdominal or chest pain), when did\ngastroenteritis, rickets, malnutrition,", ""),
        ("- History of preceding diseases as measles, or skin infection.",
         ("- History of preceding diseases as measles, gastroenteritis, rickets, malnutrition, "
          "or skin infection.")),
        ("e The presence of noisy breathing (grunting, or wheezes), dyspnoea (unable to\nfeed,",
         "- The presence of noisy breathing (grunting, or wheezes), dyspnoea (unable to feed,"),
        ("\n= History of foreign body aspiration.", "\n- History of foreign body aspiration."),
        ("\n: Vaccination and nutritional history", "\n- Vaccination and nutritional history"),
    ],
    # The diagnosis list (book p. 18): wrapped lines rejoined.
    "clinical-cases-paediatrics:0024": [
        (("1. A case of right (or left) upper (or lower\n) lobar pneumonia,\nnot complicated.\n"
          "2. Acase of bronchopneumonia, not complicated,\n3. If the case is complicated by empyema :\n"
          "Right (or left) sided synpneumonic empyema"),
         ("1. A case of right (or left) upper (or lower) lobar pneumonia, not complicated.\n"
          "2. A case of bronchopneumonia, not complicated.\n"
          "3. If the case is complicated by empyema: right (or left) sided synpneumonic empyema.")),
    ],
    # The lobar / bronchopneumonia auscultation table (book p. 16) came out as
    # column fragments; rows rebuilt from those fragments, same words.
    "clinical-cases-paediatrics:0021": [
        (("oe in Various areas\nss on affected lobe\nAuscultation\nAir En Decreased\nType of breathing\n"
          "| No change Wasting due to PEM or\ndeformities of rickets may be seen\nDecreased\n"
          "Bronchial breathing on\nVesicular (or bronchial in\naffected lobe\nconfluent broncho\n"
          "Vocal resonance increased with\nVariable according to Severity of\nbronchophony\n"
          "consolidation in different areas\n(may be normal or decreased,\nsometimes decreased\n"
          "Adventitious sounds | Fine or medium size Bilateral medium sized\n"
          "consonating Consonating crepitations and may\ncrepitations in the early | be wheezes\n"
          ", congestion stage or late\nstage of resolution\nBe\n"),
         ("Auscultation (lobar pneumonia / bronchopneumonia):\n"
          "- Air entry: decreased on the affected lobe / decreased in various areas.\n"
          "- Type of breathing: bronchial breathing on the affected lobe / vesicular "
          "(or bronchial in confluent bronchopneumonia).\n"
          "- Vocal resonance: increased with bronchophony / variable according to the severity "
          "of consolidation in different areas (may be normal or decreased).\n"
          "- Adventitious sounds: fine or medium size consonating crepitations in the early "
          "congestion stage or late stage of resolution / bilateral medium sized consonating "
          "crepitations and may be wheezes.\n")),
    ],
    # Two columns of the X-ray text ran into the CBC heading; the CBC finding
    # opens the next page (chunk 0023) and is repeated here so the heading has it.
    "clinical-cases-paediatrics:0022": [
        (("Empyema : white homogenous Opacity with c\nobliteration of costo-phrenic angle in the affec\n"
          "2. Complete blood picture :\nOncave upper border and\nted side."),
         ("Empyema : white homogenous opacity with concave upper border and\n"
          "obliteration of costo-phrenic angle in the affected side.\n"
          "2. Complete blood picture :\nLeucocytosis occurs more in bacterial Pneumonia.")),
    ],
}
# Table rules left at the end of a line ("Decreased in septic shock. | |").
_TRAILING_RULES = re.compile(r"(?:\s*\|)+[ \t]*$", re.MULTILINE)


def apply_text_fixes(chunk: KnowledgeChunk) -> str:
    text = chunk.text
    for old, new in CURATED_TEXT_FIXES.get(chunk.chunk_id, []):
        text = text.replace(old, new)
    return _TRAILING_RULES.sub("", text) if chunk.ocr else text


def repair_chunks(chunks: list[KnowledgeChunk], *, max_passes: int = 5) -> list[KnowledgeChunk]:
    """Repair until nothing changes: a join can reveal another ("Examina / tion")."""
    current = chunks
    for _ in range(max_passes):
        repaired = _repair_once(current)
        if [c.text for c in repaired] == [c.text for c in current]:
            return repaired
        current = repaired
    return current


def _repair_once(chunks: list[KnowledgeChunk]) -> list[KnowledgeChunk]:
    vocab = build_vocabulary(chunks)
    repaired: list[KnowledgeChunk] = []
    current: dict[str, tuple[str | None, str | None]] = {}
    for chunk in chunks:
        if not chunk.ocr:
            repaired.append(chunk.model_copy(update={"quality": text_quality(chunk.text, vocab)}))
            continue
        text = drop_debris_lines(join_broken_words(apply_text_fixes(chunk), vocab), vocab) or chunk.text
        update: dict[str, object] = {"text": text, "quality": text_quality(text, vocab)}
        if chunk.source_id in CURATED_CHAPTERS:
            chapter = curated_chapter(chunk.source_id, _chunk_number(chunk))
            prev_chapter, prev_section = current.get(chunk.source_id, (None, None))
            section = prev_section if chapter == prev_chapter else "Introduction"
            headings = _headings(text)
            # A chunk that opens with a heading is labelled by it.
            first_line = text.split("\n", 1)[0].strip()
            if chapter != prev_chapter:
                # A chapter's first chunk may still open with the previous
                # chapter's diagnosis line; label it as the new chapter's start.
                section = "Introduction"
            elif headings and any(p.search(first_line) for _, p in _SECTION_PATTERNS):
                section = headings[0]
            if chapter is None:
                section = None
            current[chunk.source_id] = (chapter, headings[-1] if headings else section)
            update.update({
                "chapter": chapter,
                "chapter_confidence": "curated" if chapter else "unknown",
                "section": section,
            })
        repaired.append(chunk.model_copy(update=update))
    return repaired


def repair_directory(directory: Path) -> list[Path]:
    chunks = load_chunks(directory)
    repaired = repair_chunks(chunks)
    written: list[Path] = []
    by_source: dict[str, list[KnowledgeChunk]] = {}
    for chunk in repaired:
        by_source.setdefault(chunk.source_id, []).append(chunk)
    for source_id, items in by_source.items():
        target = directory / f"{source_id}.chunks.jsonl"
        write_chunks(target, items)
        written.append(target)
    return written


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    default_dir = Path(__file__).resolve().parents[4] / "data" / "knowledge"
    parser.add_argument("--dir", default=str(default_dir))
    args = parser.parse_args()
    for path in repair_directory(Path(args.dir)):
        print(f"repaired {path}")


if __name__ == "__main__":
    main()
