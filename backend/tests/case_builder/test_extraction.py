from copy import deepcopy

import pytest

from app.case_builder.extraction import (
    audit,
    model_request,
    prepare,
    strict_json,
    validate,
)

from .test_deterministic_mapping import mapped


def segment(quote, status="present", **kwargs):
    return {
        "quote": quote,
        "status": status,
        "label": None,
        "value": None,
        "unit": None,
    } | kwargs


def case(q=6, text="Cough for 2 days. No fever."):
    b = mapped(
        {6: text, 7: None, 36: None}
        if q == 6
        else {6: None, 7: None, q: text, **({36: None} if q != 36 else {})}
    )
    c = prepare(b)
    assert len(c["fragments"]) == 1
    return c


def response(*segments):
    return {"fragments": [{"fragment_id": "f001", "segments": list(segments)}]}


def test_exact_partition_and_source():
    c = case()
    out = validate(
        c, response(segment("Cough for 2 days."), segment("No fever.", "absent"))
    )
    assert out[1]["status"] == "absent" and out[0]["locators"] and out[1]["start"] == 18


def test_arabic_and_uncertainty():
    c = case(text="قد تكون هناك كحة. لا توجد حرارة.")
    assert (
        len(
            validate(
                c,
                response(
                    segment("قد تكون هناك كحة.", "uncertain"),
                    segment("لا توجد حرارة.", "absent"),
                ),
            )
        )
        == 2
    )


def test_lab_literal():
    c = case(36, "Hb 10 g/dL; CRP pending.")
    out = validate(
        c,
        response(
            segment("Hb 10 g/dL;", "available", label="Hb", value="10", unit="g/dL"),
            segment("CRP pending.", "not_available", label="CRP"),
        ),
    )
    assert out[0]["value"] == "10" and out[1]["value"] is None


@pytest.mark.parametrize(
    "segments",
    [
        [segment("Cough for 3 days."), segment("No fever.", "absent")],
        [segment("Cough for 2 days.")],
        [segment("Cough for 2 days."), segment("fever.")],
        [segment("No fever.", "absent"), segment("Cough for 2 days.")],
        [segment("Cough for 2 days. No fever.", "available")],
        [segment("Cough for 2 days. No fever.", value="2")],
        [],
    ],
)
def test_reject_bad_spans(segments):
    with pytest.raises(ValueError):
        validate(case(), response(*segments))


def test_invented_lab_unit():
    c = case(36, "Hb 10")
    with pytest.raises(ValueError):
        validate(
            c,
            response(
                segment("Hb 10", "available", label="Hb", value="10", unit="g/dL")
            ),
        )


def test_unavailable_cannot_have_value():
    c = case(36, "Hb 10")
    with pytest.raises(ValueError):
        validate(c, response(segment("Hb 10", "not_available", value="10")))


def test_missing_duplicate_unknown_fragments():
    c = case()
    good = response(segment("Cough for 2 days. No fever.", "review"))
    for bad in [
        {"fragments": []},
        {"fragments": good["fragments"] * 2},
        {"fragments": [good["fragments"][0] | {"fragment_id": "f999"}]},
    ]:
        with pytest.raises(ValueError):
            validate(c, bad)


def test_extra_keys_and_duplicate_json():
    with pytest.raises(ValueError):
        strict_json('{"fragments":[],"fragments":[]}')
    with pytest.raises(ValueError):
        validate(
            case(), response(segment("Cough for 2 days. No fever.", invented=True))
        )


def test_prepare_deduplicates_preserves_sources():
    b = mapped()
    obs = b["extraction_queue"][0]["field"]["observations"]
    second = deepcopy(obs[0])
    second["source_ref"]["sha256"] = "b" * 64
    obs.append(second)
    c = prepare(b)
    f = c["fragments"][0]
    assert len(f["locators"]) == 2
    second["source"]["value"] = "Different original text"
    assert len(prepare(b)["fragments"]) == len(c["fragments"]) + 1


def test_no_mutation_and_audit_minimal():
    b = mapped()
    old = deepcopy(b)
    c = prepare(b)
    assert b == old
    import json

    assert "fictional complaint" not in json.dumps(audit([c]))
    req = model_request(c)
    assert "fictional.xlsx" not in json.dumps(req)
    assert "locators" not in req["input"]["fragments"][0]


def test_review_can_preserve_ambiguous_text():
    assert (
        validate(case(), response(segment("Cough for 2 days. No fever.", "review")))[0][
            "status"
        ]
        == "review"
    )


def test_grounding_is_not_semantic_verification():
    # The exact text is present, but a wrong semantic label can still pass.
    # Never equate this gate with medical or semantic validation.
    c = case(text="No fever.")
    assert (
        validate(c, response(segment("No fever.", "present")))[0]["status"] == "present"
    )
