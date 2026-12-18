"""Management relevance schema validation tests."""

import pytest
from pydantic import ValidationError

from app.schemas.case_blueprint import GroundTruth


def make_data():
    return {
        "final_diagnosis": {
            "id": "test_diagnosis",
            "label": "Test diagnosis",
        },
        "difficulty_factors": {},
        "debrief": {},
        "expected_management": [
            "Assess respiratory stability.",
            "Assess hydration.",
        ],
    }


def test_legacy_management_remains_valid():
    result = GroundTruth.model_validate(make_data())
    assert result.expected_management_relevance == {}
    assert len(result.expected_management) == 2


@pytest.mark.parametrize(
    "relevance",
    ["essential", "helpful", "optional", "not_indicated"],
)
def test_valid_management_relevance(relevance):
    data = make_data()
    data["expected_management_relevance"] = {
        "Assess respiratory stability.": relevance
    }

    result = GroundTruth.model_validate(data)

    assert result.expected_management_relevance == {
        "Assess respiratory stability.": relevance
    }


def test_unknown_management_criterion_rejected():
    data = make_data()
    data["expected_management_relevance"] = {
        "Unknown criterion": "essential"
    }

    with pytest.raises(ValidationError):
        GroundTruth.model_validate(data)


def test_invalid_relevance_rejected():
    data = make_data()
    data["expected_management_relevance"] = {
        "Assess hydration.": "critical"
    }

    with pytest.raises(ValidationError):
        GroundTruth.model_validate(data)


def test_partial_relevance_mapping_allowed():
    data = make_data()
    data["expected_management_relevance"] = {
        "Assess hydration.": "helpful"
    }

    result = GroundTruth.model_validate(data)

    assert len(result.expected_management) == 2
    assert len(result.expected_management_relevance) == 1


def test_legacy_serialization_without_unset_fields():
    result = GroundTruth.model_validate(make_data())

    serialized = result.model_dump(exclude_unset=True)

    assert "expected_management_relevance" not in serialized


def test_default_serialization_preserves_legacy_shape():
    result = GroundTruth.model_validate(make_data())

    serialized = result.model_dump(mode="json")

    assert "expected_management_relevance" not in serialized


def test_empty_mapping_matches_legacy_serialization():
    legacy = GroundTruth.model_validate(make_data())

    data = make_data()
    data["expected_management_relevance"] = {}

    explicit = GroundTruth.model_validate(data)

    assert legacy.model_dump(mode="json") == explicit.model_dump(mode="json")


def test_nonempty_mapping_survives_serialization():
    data = make_data()
    data["expected_management_relevance"] = {
        "Assess hydration.": "helpful"
    }

    result = GroundTruth.model_validate(data)
    serialized = result.model_dump(mode="json")

    assert serialized["expected_management_relevance"] == {
        "Assess hydration.": "helpful"
    }

    assert GroundTruth.model_validate(serialized) == result


def test_management_relevance_changes_blueprint_hash():
    from app.services.case_review import blueprint_hash

    legacy = GroundTruth.model_validate(make_data())

    data = make_data()
    data["expected_management_relevance"] = {
        "Assess hydration.": "helpful"
    }

    rated = GroundTruth.model_validate(data)

    assert blueprint_hash(legacy.model_dump(mode="json")) != (
        blueprint_hash(rated.model_dump(mode="json"))
    )
