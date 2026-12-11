"""Environment-only settings; secrets are excluded from repr and serialization by default."""
from datetime import date
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

# Pinned to THIS repository's .env, never the current working directory's: a process started from
# another project's folder must not pick up that project's credentials.
ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ENV_FILE, extra="ignore")
    llm_base_url: str = "https://example.invalid/v1"
    llm_model: str = "unset"
    llm_api_key: SecretStr = Field(default=SecretStr(""), repr=False, exclude=True)
    assessment_date: date = date(2026, 12, 9)
    llm_input_usd_per_million: float | None = None
    llm_output_usd_per_million: float | None = None
    llm_timeout_seconds: float = 30.0
    llm_max_concurrent: int = 4
