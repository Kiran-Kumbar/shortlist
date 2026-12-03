from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    database_url: str = ""
    groq_api_key: str = ""
    groq_model: str = "llama-3.3-70b-versatile"
    llm_score_limit: int = 40
    dashboard_user: str = "admin"
    dashboard_password: str = ""
    apply_helper: bool = True  # dashboard "Apply" buttons open Chrome on the machine running serve
    http_timeout: float = 25.0
    companies_file: Path = ROOT / "companies.yaml"
    profiles_dir: Path = ROOT / "profiles"

    @property
    def db_url(self) -> str:
        if self.database_url:
            return self.database_url
        return f"sqlite:///{(ROOT / 'data' / 'jobagent.db').as_posix()}"


@lru_cache
def get_settings() -> Settings:
    return Settings()
