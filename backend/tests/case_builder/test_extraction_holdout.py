import copy
import json

from app.case_builder.extraction_benchmark import fixtures as original
from app.case_builder.extraction_benchmark import score
from app.case_builder.extraction_holdout import fixtures, main


def test_holdout_independent():
    new = fixtures()
    old = original()
    assert len(new) == 6
    assert {c["case_id"] for c, _ in new}.isdisjoint(c["case_id"] for c, _ in old)
    assert {f["text"] for c, _ in new for f in c["fragments"]}.isdisjoint(
        f["text"] for c, _ in old for f in c["fragments"]
    )


def test_references_valid():
    assert all(score(c, r, json.dumps(r))["exact_case"] for c, r in fixtures())


def test_negation_flip_not_exact():
    c, r = fixtures()[0]
    wrong = copy.deepcopy(r)
    wrong["fragments"][0]["segments"][1]["status"] = "present"
    assert not score(c, r, json.dumps(wrong))["exact_case"]


def test_invented_unit_rejected():
    c, r = fixtures()[2]
    wrong = copy.deepcopy(r)
    wrong["fragments"][0]["segments"][1]["unit"] = "mmol/L"
    assert not score(c, r, json.dumps(wrong))["grounded"]


def test_dry_run_no_network(monkeypatch, capsys):
    import app.case_builder.extraction_holdout as m

    def fail(*a, **kw):
        raise AssertionError("Network call")

    monkeypatch.setattr(m, "catalog", fail)
    monkeypatch.setattr(m, "execute", fail)
    monkeypatch.setattr("sys.argv", ["holdout"])
    main()
    assert "MAX COMPLETION CALLS: 0" in capsys.readouterr().out
