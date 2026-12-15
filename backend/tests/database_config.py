"""Read only the dedicated test URL before importing the application."""

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND = Path(__file__).resolve().parents[1]


class DatabaseConfig(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=[BACKEND.parent / ".env", BACKEND / ".env"],
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )
    test_database_url: str = Field(repr=False)
