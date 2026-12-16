"""Build the local knowledge index from source documents.

Examples
    python -m app.ai.rag.build --input ~/clinical_cases_paediatrics.json \\
        --source-id clinical-cases-paediatrics --source-type textbook
    python -m app.ai.rag.build --input ~/imci-chart-booklet.pdf \\
        --source-id who-imci-chart-booklet --source-type guideline \\
        --title "WHO IMCI Chart Booklet" --author "World Health Organization" \\
        --edition "March 2014"

Output goes to ``data/knowledge/<source-id>.chunks.jsonl`` (override with --out-dir).
Re-running replaces that source's file; other sources are left untouched.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from .chunker import chunk_pages, chunk_plain_text, dedupe
from .pdf_reader import extract_pdf_pages
from .retriever import write_chunks

IMCI_CHAPTERS: list[dict[str, Any]] = [
    {"title": "Front Matter and Overview", "start_page": 1},
    {"title": "Sick Child Age 2 Months up to 5 Years: Assess and Classify — General Danger Signs", "start_page": 5},
    {"title": "Sick Child Age 2 Months up to 5 Years: Cough or Difficult Breathing", "start_page": 6},
    {"title": "Sick Child Age 2 Months up to 5 Years: Diarrhoea and Dehydration", "start_page": 7},
    {"title": "Sick Child Age 2 Months up to 5 Years: Fever and Malaria / Measles", "start_page": 8},
    {"title": "Sick Child Age 2 Months up to 5 Years: Ear Problem", "start_page": 9},
    {"title": "Sick Child Age 2 Months up to 5 Years: Acute Malnutrition", "start_page": 10},
    {"title": "Sick Child Age 2 Months up to 5 Years: Anaemia", "start_page": 11},
    {"title": "Sick Child Age 2 Months up to 5 Years: HIV Infection and Immunization", "start_page": 12},
    {"title": "Treat the Child: Oral Antibiotics, Salbutamol, Antimalarials, Iron, Vitamin A", "start_page": 16},
    {"title": "Treat the Child: Prevent Low Blood Sugar and Dehydration Plans A, B, C & SAM", "start_page": 22},
    {"title": "Treat the Child: Paediatric Antiretroviral Therapy (ART) and Pain Relief", "start_page": 26},
    {"title": "Follow-Up Care for the Sick Child", "start_page": 32},
    {"title": "Counsel the Mother: Appetite, Feeding Recommendations, When to Return", "start_page": 37},
    {"title": "Sick Young Infant Age up to 2 Months: Assess and Classify", "start_page": 44},
    {"title": "Sick Young Infant Age up to 2 Months: Treat and Counsel", "start_page": 51},
    {"title": "Sick Young Infant Age up to 2 Months: Follow-Up Care", "start_page": 56},
    {"title": "Annex: Skin Problems, Recording Forms, and WHO Child Growth Standards", "start_page": 59},
]


def build(args: argparse.Namespace) -> Path:
    source = Path(args.input).expanduser()
    suffix = source.suffix.lower()
    if suffix == ".json":
        data = json.loads(source.read_text(encoding="utf-8"))
        if args.title:
            data["title"] = args.title
        if args.author:
            data["author"] = args.author
        if args.edition:
            data["edition"] = args.edition
        chunks = chunk_pages(data, source_id=args.source_id, source_type=args.source_type)
    elif suffix == ".pdf":
        pages = extract_pdf_pages(source)
        chapters = IMCI_CHAPTERS if "imci" in args.source_id.lower() else []
        data = {
            "title": args.title or source.stem,
            "author": args.author,
            "edition": args.edition,
            "pages": pages,
            "chapters": chapters,
        }
        chunks = chunk_pages(
            data, source_id=args.source_id, source_type=args.source_type, ocr=False
        )
    else:
        if not args.title:
            raise SystemExit("--title is required for plain-text sources")
        chunks = chunk_plain_text(
            source.read_text(encoding="utf-8"),
            source_id=args.source_id,
            title=args.title,
            source_type=args.source_type,
            author=args.author,
            edition=args.edition,
        )
    chunks = dedupe(chunks)
    if not chunks:
        raise SystemExit("No chunks produced; check the input format.")
    out_dir = Path(args.out_dir)
    target = out_dir / f"{args.source_id}.chunks.jsonl"
    write_chunks(target, chunks)
    pages_seen = sorted({c.page_start for c in chunks if c.page_start})
    print(f"{len(chunks)} chunks from pages {pages_seen[0]}-{pages_seen[-1]} -> {target}")
    return target


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--input", required=True)
    parser.add_argument("--source-id", required=True, help="Stable id, e.g. who-imci-chart-booklet")
    parser.add_argument("--source-type", choices=("textbook", "guideline"), required=True)
    parser.add_argument("--title")
    parser.add_argument("--author")
    parser.add_argument("--edition")
    default_out = Path(__file__).resolve().parents[4] / "data" / "knowledge"
    parser.add_argument("--out-dir", default=str(default_out))
    build(parser.parse_args())


if __name__ == "__main__":
    main()
