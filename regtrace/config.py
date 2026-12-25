"""All settings come from environment variables (the .env file).

Read a setting anywhere with:
    from regtrace.config import settings
    settings.poll_seconds
"""
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "sqlite:///./data/regtrace.db"
    secret_key: str = "dev-only-secret"
    dev_login: bool = False

    base_url: str = "http://localhost:8000"  # where the website is opened; used for the GitHub callback
    github_app_id: str = ""
    github_client_id: str = ""
    github_client_secret: str = ""
    github_app_private_key_path: str = "./secrets/github-app.pem"

    ollama_url: str = "http://127.0.0.1:11434"
    model_name: str = "qwen2.5-coder:1.5b"
    num_ctx: int = 8192

    poll_seconds: int = 60
    flaky_reruns: int = 5
    history_commits: int = 50  # how far back past cases are loaded
    repos_dir: str = "./data/repos"
    container_cpu: float = 1
    container_mem: str = "1g"
    test_timeout: int = 300


settings = Settings()
