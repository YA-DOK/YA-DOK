from pathlib import Path

import pytest

from app.case_builder import pipeline

from .test_pipeline import checkpoint


def test_cli_checkpoint(tmp_path, monkeypatch, capsys):
    c, v, d, r = checkpoint(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "sys.argv",
        [
            "pipeline",
            "--candidates",
            str(c),
            "--verification",
            str(v),
            "--draft",
            str(d),
            "--requests",
            str(r),
        ],
    )
    pipeline.main()
    m = list(Path("reports").glob("pipeline_*/pipeline_manifest.json"))
    assert len(m) == 1
    doc = pipeline.read(m[0])
    assert (
        doc["api_calls"] == 0
        and doc["status"] == "blocked_for_publication"
        and not doc["publication_allowed"]
    )
    assert "blocked_for_publication" in capsys.readouterr().out


def test_cli_failed_closed(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "sys.argv",
        ["pipeline", "--candidates", "missing.json", "--verification", "missing2.json"],
    )
    with pytest.raises(SystemExit) as exc:
        pipeline.main()
    assert exc.value.code == 2
    m = list(Path("reports").glob("pipeline_*/pipeline_manifest.json"))
    assert pipeline.read(m[0])["status"] == "failed_closed"
