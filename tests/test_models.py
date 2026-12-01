import pytest
from pydantic import ValidationError

from triage.enums import Category
from triage.models import Verdict


def make(**overrides: object) -> Verdict:
    values: dict[str, object] = {
        "category": Category.FLAKY,
        "confidence": 0.8,
        "evidence": ["timed out"],
        "suggested_action": "retry",
    }
    values.update(overrides)
    return Verdict.model_validate(values)


def test_valid_verdict() -> None:
    assert make().category is Category.FLAKY


@pytest.mark.parametrize("confidence", [-0.1, 1.1])
def test_confidence_out_of_range_rejected(confidence: float) -> None:
    with pytest.raises(ValidationError):
        make(confidence=confidence)


def test_unknown_category_rejected() -> None:
    with pytest.raises(ValidationError):
        make(category="cosmic_rays")


def test_suggested_action_length_limited() -> None:
    with pytest.raises(ValidationError):
        make(suggested_action="x" * 401)


def test_known_category_requires_evidence() -> None:
    with pytest.raises(ValidationError, match="evidence is required"):
        make(evidence=[])


def test_unknown_without_evidence_needs_low_confidence() -> None:
    assert make(category=Category.UNKNOWN, evidence=[], confidence=0.4).evidence == []
    with pytest.raises(ValidationError, match="evidence is required"):
        make(category=Category.UNKNOWN, evidence=[], confidence=0.41)


def test_unknown_with_evidence_may_be_confident() -> None:
    assert make(category=Category.UNKNOWN, confidence=0.9).confidence == 0.9


@pytest.mark.parametrize("quote", ["", "   "])
def test_blank_evidence_item_rejected(quote: str) -> None:
    with pytest.raises(ValidationError):
        make(evidence=["real quote", quote])


@pytest.mark.parametrize("action", ["", "   "])
def test_blank_suggested_action_rejected(action: str) -> None:
    with pytest.raises(ValidationError):
        make(suggested_action=action)
