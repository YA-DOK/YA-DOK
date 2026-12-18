
"""Configuration for the YA-DOK Clinical Evaluation Agent."""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class EvaluationAgentSettings(BaseSettings):
    """Independent configuration for the evaluation agent."""

    model_config = SettingsConfigDict(
        env_prefix="EVALUATION_AGENT_",
        extra="ignore",
    )

    model: str | None = None

    base_url: str = "https://openrouter.ai/api/v1"

    temperature: float = Field(
        default=0.0,
        ge=0.0,
        le=2.0,
    )

    max_tokens: int = Field(
        default=8192,
        gt=0,
    )

    timeout_seconds: float = Field(
        default=120.0,
        gt=0,
    )

    max_retries: int = Field(
        default=0,
        ge=0,
        le=3,
    )

    recursion_limit: int = Field(
        default=12,
        ge=4,
        le=30,
    )


evaluation_agent_settings = EvaluationAgentSettings()
