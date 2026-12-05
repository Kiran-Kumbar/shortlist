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
    # Auto-apply (`jobagent auto-apply`, run by the "Shortlist apply" scheduled task).
    apply_daily_limit: int = 15  # forms submitted per day, all profiles together
    apply_min_score: int = 70  # only jobs at least this good are applied to by themselves
    apply_sources: str = "greenhouse,lever,ashby"  # boards whose forms the helper knows
    # HR emails. Without the app password every email stays a draft.
    gmail_user: str = ""  # defaults to the profile's email
    gmail_app_password: str = ""
    email_daily_limit: int = 10  # sent per 24 hours, all profiles together
    email_min_score: int = 60  # only jobs at least this good get an email drafted
    email_auto_send: bool = True  # `jobagent outreach` sends drafts by itself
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
