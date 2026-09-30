# Loads all environment variables (from system environment or .env file) via Pydantic Settings v2. It ensures type validation (e.g., verifying ports/caps are valid numbers, strings are parsed) and provides default fallback values.

"""
ido.core.settings — Central configuration loaded from environment variables.
"""
from typing import Optional
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """
    Application settings loaded from environment variables or .env file.
    All secrets must be injected via environment variables.
    """
    # Database & Cache Connections
    DATABASE_URL: str = "postgresql+asyncpg://ido_user:ido_password@localhost:5432/ido_db"
    REDIS_URL: str = "redis://localhost:6379/0"

    # GitHub App Credentials
    GITHUB_APP_ID: int = 0
    GITHUB_APP_PRIVATE_KEY: str = ""
    GITHUB_WEBHOOK_SECRET: str = ""

    # LLM Provider Keys
    ANTHROPIC_API_KEY: str = ""

    # Environment Controls (dev / staging / prod)
    IDO_ENVIRONMENT: str = "dev"

    # Budget & Resource Limits
    IDO_MAX_USD_PER_RUN: float = 0.75
    IDO_MAX_USD_PER_INSTALLATION_DAY: float = 5.00
    IDO_MAX_CHANGED_LINES: int = 1500
    IDO_MAX_FILES: int = 60

    # Optional Fallback Model (e.g., 'ollama/codellama')
    IDO_LLM_FALLBACK_MODEL: Optional[str] = None

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore"
    )


# Global singleton instance for settings access across the application
settings = Settings()
