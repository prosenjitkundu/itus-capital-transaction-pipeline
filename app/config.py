from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(ROOT_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = "postgresql+psycopg2://itus:itus@localhost:5432/itus_capital"
    csv_path: str = str(ROOT_DIR / "client_transactions_may_oct_2026.csv")


@lru_cache
def get_settings() -> Settings:
    return Settings()
