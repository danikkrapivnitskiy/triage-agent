"""Single configuration entry point.

Load once at the process boundary (CLI, eval harness) with ``load_settings()``
and pass the result explicitly. No module-level singleton: tests build their
own ``Settings`` without touching the environment.
"""

from pathlib import Path
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from triage.enums import ModelId

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        frozen=True,
        hide_input_in_errors=True,
        populate_by_name=True,
    )

    # AI gateway (credentials come from the environment only).
    ai_gateway_url: str = Field(validation_alias="AI_GATEWAY_URL")
    ai_gateway_key: SecretStr = Field(validation_alias="AI_GATEWAY_KEY", repr=False)
    request_timeout_s: float = Field(120.0, gt=0)

    # Model. Free text on purpose: any gateway id works, ``ModelId`` only names the default.
    triage_model: str = Field(
        ModelId.CLAUDE_HAIKU_4_5.value, validation_alias="TRIAGE_MODEL", min_length=1
    )

    # Sampling temperature sent with every chat request. 0 reduces run-to-run noise, it does not
    # make runs identical. Some models may reject the parameter: that is a hard gateway error
    # (no fallback that silently drops it).
    temperature: float = Field(0.0, ge=0, le=2)

    # Agent loop budgets.
    max_steps: int = Field(6, ge=1)
    max_blocks: int = Field(3, ge=1)

    # Hook limits.
    tool_call_limit: int = Field(3, ge=1)
    load_skill_call_limit: int = Field(2, ge=1)
    tool_result_max_chars: int = Field(4000, ge=100)

    # Data files (data, not settings: consumed by gate / harness).
    skills_dir: Path = PROJECT_ROOT / "skills"
    runs_dir: Path = PROJECT_ROOT / "runs"
    thresholds_path: Path = PROJECT_ROOT / "evals" / "thresholds.yaml"
    pricing_path: Path = PROJECT_ROOT / "evals" / "pricing.yaml"

    @field_validator("ai_gateway_url")
    @classmethod
    def _gateway_url_is_http(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        if not value.startswith(("http://", "https://")):
            raise ValueError("AI_GATEWAY_URL must start with http:// or https://")
        if urlsplit(value).username is not None or "@" in urlsplit(value).netloc:
            raise ValueError("AI_GATEWAY_URL must not contain credentials")
        return value

    @field_validator("ai_gateway_key")
    @classmethod
    def _gateway_key_not_blank(cls, value: SecretStr) -> SecretStr:
        key = value.get_secret_value().strip()
        if not key:
            raise ValueError("AI_GATEWAY_KEY is empty: set it in .env or the environment")
        return SecretStr(key)


def load_settings() -> Settings:
    return Settings()
