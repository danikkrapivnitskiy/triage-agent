import pytest

from jobs.durations import parse_duration


def test_parse_compound_duration() -> None:
    assert parse_duration("1h30m") == 5400


def test_parse_minutes_only() -> None:
    assert parse_duration("45m") == 2700


def test_parse_rejects_empty() -> None:
    with pytest.raises(ValueError):
        parse_duration("")
