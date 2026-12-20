"""Text of a typeset (not scanned) PDF, page by page, via poppler's ``pdftotext``.

Used for the WHO Pocket Book of Hospital Care for Children.  ``pdftotext -layout``
keeps the reading order of a typeset page far better than the built-in reader
(``pdf_reader``), which is enough for the OCR'd textbook and the IMCI booklet.

Cleaning, per page:

* page furniture is dropped: the running header (first line, all capitals), the
  side tab (``4. COUGH``), the page number and the printer's footer
  (``PB2_ch4.indd 80   5/06/13 10:06 AM``);
* ligature splits are joined (``fi ve`` -> ``five``, ``fl uid`` -> ``fluid``);
* bullets become ``- `` like the textbook's lists;
* columns of a table (3+ spaces apart) are kept apart with `` | `` so a table
  row never reads as one sentence.

Pages are numbered as printed in the book (``page_offset`` = PDF page of printed
page 0), so a citation says the page a reader finds in the book.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

_FOOTER = re.compile(r"^\S+\.indd\b")
_PAGE_NUMBER = re.compile(r"^(?:\d{1,3}|[ivxlc]{1,6})$", re.IGNORECASE)
_SIDE_TAB = re.compile(r"^(?:\d{1,2}\.|ANNEX\s*\d+\.?)\s+[A-Z][A-Z ,/&’'\-]{1,40}$")
_HEADER = re.compile(r"^[A-Z0-9][A-Z0-9 ,/&’'()\-–:.]{2,70}$")
_LIGATURE = re.compile(r"\b([A-Za-z]*f[il]) ([a-z]+)\b")
# \x02 is the book's "action" arrow (a glyph with no Unicode value); 왘 is the
# same arrow where the font maps it.
_BULLET = re.compile(r"^[■•▪●◆\x02왘➝➞]\s*|^[–—]\s+")
_HEADING_GAP = re.compile(r"^((?:\d+|A\d+)(?:\.\d+)+\.?) {2,}")
_HYPHEN_END = re.compile(r"([A-Za-z]+)-$")
_WORD = re.compile(r"[A-Za-z]+")
_COLUMNS = re.compile(r"\S {3,}(?=\S)")


def join_ligatures(line: str) -> str:
    """``benefi t`` -> ``benefit``.  English words rarely end in "fi"/"fl", so a
    word ending in them followed by a lower-case piece is a split ligature.
    ("ff" is left alone: "staff should", "off the" are real.)"""
    return _LIGATURE.sub(lambda m: m.group(1) + m.group(2), line)


def clean_page(raw: str) -> str:
    lines = [line.rstrip() for line in raw.replace("\r", "").split("\n")]
    content = [i for i, line in enumerate(lines) if line.strip()]
    drop: set[int] = set()
    if content:
        first = lines[content[0]].strip()
        if _HEADER.match(first) and first.upper() == first and not _BULLET.match(first):
            drop.add(content[0])
    out: list[str] = []
    for i, line in enumerate(lines):
        text = line.strip()
        if i in drop:
            continue
        if not text:
            out.append("")
            continue
        if _FOOTER.match(text) or _PAGE_NUMBER.match(text) or _SIDE_TAB.match(text):
            continue
        text = _HEADING_GAP.sub(r"\1 ", text)
        text = _COLUMNS.sub(lambda m: m.group(0)[0] + " | ", text)
        text = _BULLET.sub("- ", text)
        text = re.sub(r"\s*[\x02왘]\s*", " - ", text).strip()
        text = join_ligatures(text)
        out.append(text)
    cleaned = "\n".join(out)
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip()


def pdftotext_pages(path: str | Path, first: int, last: int) -> list[str]:
    exe = shutil.which("pdftotext")
    if not exe:
        raise SystemExit("pdftotext (poppler-utils) is required for --layout PDFs.")
    result = subprocess.run(
        [exe, "-layout", "-enc", "UTF-8", "-f", str(first), "-l", str(last), str(path), "-"],
        check=True, capture_output=True,
    )
    return result.stdout.decode("utf-8").split("\f")[: last - first + 1]


def join_hyphenation(pages: list[str]) -> list[str]:
    """``pneu-`` + ``mothorax`` -> ``pneumothorax`` on the first line.  The word
    keeps its hyphen ("first-line") unless the book spells it unhyphenated
    elsewhere."""
    vocab = {w.lower() for text in pages for w in _WORD.findall(text)}
    result = []
    for text in pages:
        lines = text.split("\n")
        for i in range(len(lines) - 1):
            m = _HYPHEN_END.search(lines[i])
            nxt = lines[i + 1]
            if not m or " | " in lines[i] or " | " in nxt:
                continue
            head = re.match(r"([a-z]+)([,.;:)]*)(?:\s+|$)", nxt)
            if not head:
                continue
            joined = m.group(1) + head.group(1)
            word = joined if joined.lower() in vocab else f"{m.group(1)}-{head.group(1)}"
            lines[i] = lines[i][: m.start()] + word + head.group(2)
            lines[i + 1] = nxt[head.end():]
        result.append("\n".join(lines).strip())
    return result


def extract_layout_pages(
    path: str | Path, *, page_offset: int, first_printed: int, last_printed: int,
) -> list[dict[str, Any]]:
    """Cleaned pages ``first_printed..last_printed`` numbered as printed."""
    texts = pdftotext_pages(path, first_printed + page_offset, last_printed + page_offset)
    cleaned = join_hyphenation([clean_page(text) for text in texts])
    return [
        {"page": first_printed + i, "text": text}
        for i, text in enumerate(cleaned)
        if text.strip()
    ]
