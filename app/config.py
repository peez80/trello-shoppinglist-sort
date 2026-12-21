from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application configuration loaded from environment variables and .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    trello_api_key: str = ""
    trello_token: str = ""
    trello_default_card_id: str = ""
    trello_board_id: str | None = None
    enable_ai_learning: bool = True
    data_dir: Path = Path("/data")
    agy_bin: str = "/usr/local/bin/agy"
    agy_timeout_seconds: int = 60
    agy_effort: str = "low"
    agy_model: str | None = None
    app_auth_token: str | None = None
    allow_unauthenticated: bool = False

    @field_validator("trello_board_id", "agy_model", "app_auth_token", mode="before")
    @classmethod
    def _empty_str_to_none(cls, value: object) -> object:
        if isinstance(value, str) and value.strip() == "":
            return None
        return value


def get_settings() -> Settings:
    """Return an instance of application settings."""
    return Settings()
