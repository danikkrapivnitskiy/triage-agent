from typing import Any

import pytest
from pydantic import ValidationError

from triage.config import Settings
from triage.enums import ModelId

SECRET = "sk-test-secret-value-123"

_ENV_NAMES = [
    "AI_GATEWAY_URL",
    "AI_GATEWAY_KEY",
    "TRIAGE_MODEL",
    *(name.upper() for name in Settings.model_fields),
]


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "AI_GATEWAY_URL": "https://gateway.example.test/v1",
        "AI_GATEWAY_KEY": SECRET,
        "TRIAGE_MODEL": ModelId.CLAUDE_HAIKU_4_5,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def test_valid_settings_and_defaults() -> None:
    settings = make_settings()
    assert settings.ai_gateway_url == "https://gateway.example.test/v1"
    assert settings.max_steps == 6
    assert settings.ai_gateway_key.get_secret_value() == SECRET


def test_trailing_slash_in_url_is_stripped() -> None:
    assert make_settings(AI_GATEWAY_URL="https://gw.example.test/").ai_gateway_url == (
        "https://gw.example.test"
    )


@pytest.mark.parametrize("key", ["", "   "])
def test_blank_key_rejected(key: str) -> None:
    with pytest.raises(ValidationError, match="AI_GATEWAY_KEY is empty"):
        make_settings(AI_GATEWAY_KEY=key)


@pytest.mark.parametrize("url", ["gateway.example.test", "ftp://gateway.example.test", ""])
def test_bad_url_rejected(url: str) -> None:
    with pytest.raises(ValidationError, match="must start with http"):
        make_settings(AI_GATEWAY_URL=url)


@pytest.mark.parametrize("value", [0, -1])
def test_max_steps_below_one_rejected(value: int) -> None:
    with pytest.raises(ValidationError):
        make_settings(max_steps=value)


def test_key_not_exposed_in_repr_str_or_json() -> None:
    settings = make_settings()
    assert SECRET not in repr(settings)
    assert SECRET not in str(settings)
    assert SECRET not in settings.model_dump_json()


def test_settings_are_frozen() -> None:
    settings = make_settings()
    with pytest.raises(ValidationError):
        settings.max_steps = 10  # type: ignore[misc]


def test_key_is_stripped() -> None:
    assert make_settings(AI_GATEWAY_KEY=f"  {SECRET}\n").ai_gateway_key.get_secret_value() == SECRET


def test_url_with_credentials_rejected_without_echoing_them() -> None:
    with pytest.raises(ValidationError, match="must not contain credentials") as info:
        make_settings(AI_GATEWAY_URL="https://user:hunter2@gateway.example.test")
    assert "hunter2" not in str(info.value)


def test_bad_url_error_does_not_echo_input() -> None:
    with pytest.raises(ValidationError) as info:
        make_settings(AI_GATEWAY_URL="hunter2-not-a-url")
    assert "hunter2" not in str(info.value)


def test_default_model_is_the_haiku_gateway_id_and_any_id_is_accepted() -> None:
    settings = Settings(_env_file=None, AI_GATEWAY_URL="https://gw.test", AI_GATEWAY_KEY=SECRET)
    assert settings.triage_model == ModelId.CLAUDE_HAIKU_4_5
    assert make_settings(TRIAGE_MODEL="prov/any-model").triage_model == "prov/any-model"


def test_temperature_defaults_to_zero_and_is_bounded() -> None:
    assert make_settings().temperature == 0.0
    assert make_settings(temperature=2).temperature == 2
    for bad in (-0.1, 2.1):
        with pytest.raises(ValidationError):
            make_settings(temperature=bad)
