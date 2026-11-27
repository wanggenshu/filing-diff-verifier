"""Application configuration loaded from environment / .env."""

from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    openai_api_key: str = ""
    openai_base_url: str = "https://api.openai.com/v1"
    openai_model: str = "gpt-4o-mini"
    sec_user_agent: str = "FilingDiffVerifier/0.1 (research-contact@example.com)"
    data_dir: Path = PROJECT_ROOT / "data"
    snapshots_dir: Path = PROJECT_ROOT / "data" / "snapshots"
    reports_dir: Path = PROJECT_ROOT / "reports"
    db_path: Path = PROJECT_ROOT / "data" / "review_workbench.sqlite"


settings = Settings()
