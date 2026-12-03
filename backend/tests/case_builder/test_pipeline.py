from pathlib import Path

import pytest
from openpyxl import Workbook

from app.case_builder import pipeline, semantic_verification
from app.case_builder.extraction_benchmark import BASELINE

from .test_clinical_assembly import fixture


def checkpoint(tmp):
    d, c, s, r = fixture()
    draft = pipeline.write(
        tmp / "draft.json", {"stage": "deterministic_mapping", "cases": [d]}
    )
    requests = pipeline.write(
        tmp / "requests.json",
        {
            "stage": "extraction_preparation",
            "input_sha256": pipeline.sha(draft.read_bytes()),
            "cases": [c],
        },
    )
    candidates = pipeline.write(
        tmp / "candidates.json",
        {
            "stage": "extraction_execution",
            "mode": "authorized_live",
            "contains_clinical_data": True,
            "clinical_approval": False,
            "model": BASELINE,
            "request_set_sha256": semantic_verification.digest([c]),
            "cases": [s],
        },
    )
    r["candidate_file_sha256"] = pipeline.sha(candidates.read_bytes())
    report = pipeline.write(tmp / "verification.json", r)
    return candidates, report, draft, requests


def test_checkpoint(tmp_path):
    paths = checkpoint(tmp_path)
    before = [p.read_bytes() for p in paths]
    result = pipeline.finish_local(*paths, tmp_path / "local", tmp_path / "reports")
    assert (
        result["status"] == "blocked_for_publication"
        and result["cases"][0]["mapped"] == 2
    )
    assert [p.read_bytes() for p in paths] == before
    gate = pipeline.read(tmp_path / "reports/quality_gate.json")
    assert not gate["publication_allowed"] and not gate["student_scoring_allowed"]
    assert "Cough." not in (tmp_path / "reports/quality_gate.json").read_text()


def test_stale_checkpoint(tmp_path):
    paths = checkpoint(tmp_path)
    r = pipeline.read(paths[1])
    r["candidate_file_sha256"] = "bad"
    paths[1].unlink()
    pipeline.write(paths[1], r)
    with pytest.raises(ValueError):
        pipeline.finish_local(*paths, tmp_path / "local", tmp_path / "reports")
    assert not (tmp_path / "local/clinical_blueprints.json").exists()


def test_no_overwrite(tmp_path):
    paths = checkpoint(tmp_path)
    pipeline.finish_local(*paths, tmp_path / "local", tmp_path / "reports")
    with pytest.raises(FileExistsError):
        pipeline.finish_local(*paths, tmp_path / "local", tmp_path / "reports")


def test_prepare(tmp_path):
    config = (
        Path(__file__).resolve().parents[2]
        / "app/case_builder/assets/form_mapping_v4_draft.json"
    )
    fields = pipeline.read(config)["fields"]
    raw = tmp_path / "raw"
    raw.mkdir()
    w = Workbook()
    ws = w.active
    ws.append([f["header"] for f in fields])
    row = [None] * 45
    row[0] = "Months"
    row[1] = 3
    row[5] = "Fictional cough."
    ws.append(row)
    w.save(raw / "synthetic.xlsx")
    result = pipeline.prepare_local(
        raw, config, None, False, tmp_path / "local", tmp_path / "reports"
    )
    assert (
        result["status"] == "extraction_ready"
        and result["case_count"] == 1
        and result["fragment_count"] == 1
    )
    assert (
        pipeline.read(tmp_path / "local/extraction_requests.json")["cases"][0][
            "fragments"
        ][0]["text"]
        == "Fictional cough."
    )


def test_links_need_confirmation(tmp_path):
    with pytest.raises(ValueError):
        pipeline.prepare_local(
            tmp_path,
            Path("unused"),
            Path("links"),
            False,
            tmp_path / "local",
            tmp_path / "reports",
        )
