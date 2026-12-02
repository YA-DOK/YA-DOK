"""Bounded, local-only spreadsheet preparation; no provider or database calls."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from openpyxl import load_workbook

from app.case_builder import pipeline

MAX_UPLOAD_BYTES = 2 * 1024 * 1024
MAX_EXPANDED_BYTES = 8 * 1024 * 1024
MAX_ROWS = 51  # Header + at most 50 rows, including blank rows.
MAX_COLUMNS = 80
MAPPING = Path(pipeline.__file__).resolve().parent / "assets/form_mapping_v4_draft.json"


def _check_workbook(raw: bytes) -> None:
    if not raw or len(raw) > MAX_UPLOAD_BYTES:
        raise ValueError("Workbook size outside allowed range")
    with ZipFile(BytesIO(raw)) as archive:
        entries = archive.infolist()
        names = {entry.filename for entry in entries}
        if (
            len(entries) > 100
            or len(names) != len(entries)
            or sum(entry.file_size for entry in entries) > MAX_EXPANDED_BYTES
            or "xl/workbook.xml" not in names
            or any(entry.flag_bits & 1 for entry in entries)
            or any(
                "vbaProject" in name or name.startswith("xl/externalLinks/")
                for name in names
            )
        ):
            raise ValueError("Unsupported or excessive workbook archive")
        # Reject DTD/entity declarations before the XML parser sees them.
        for entry in entries:
            if entry.filename.endswith((".xml", ".rels")):
                xml = archive.read(entry).replace(b"\x00", b"").upper()
                if b"<!DOCTYPE" in xml or b"<!ENTITY" in xml:
                    raise ValueError("Unsupported XML declarations")
    workbook = load_workbook(BytesIO(raw), data_only=False, keep_links=False)
    try:
        if len(workbook.sheetnames) != 1:
            raise ValueError("Expected one worksheet")
        sheet = workbook.active
        if sheet is None or sheet.max_row > MAX_ROWS or sheet.max_column > MAX_COLUMNS:
            raise ValueError("Worksheet exceeds local preview limits")
    finally:
        workbook.close()


def prepare_workbook(raw: bytes) -> dict:
    """Run the actual builder's local preparation with ephemeral files."""
    _check_workbook(raw)
    with TemporaryDirectory(prefix="yadok_builder_") as tmp:
        root = Path(tmp)
        source = root / "raw"
        source.mkdir()
        (source / "upload.xlsx").write_bytes(raw)
        result = pipeline.prepare_local(
            source, MAPPING, None, False, root / "prepared", root / "reports"
        )
        return {
            "status": result["status"],
            "case_count": result["case_count"],
            "fragment_count": result["fragment_count"],
            "planned_extraction_calls": result["planned_extraction_calls"],
            "model_calls": 0,
            "stored": False,
            "publication_allowed": False,
            "clinical_approval": False,
            "student_scoring_allowed": False,
        }
