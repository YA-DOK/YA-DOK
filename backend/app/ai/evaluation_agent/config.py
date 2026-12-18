
"""Configuration for the YA-DOK Clinical Evaluation Agent."""

from pydantic import Field, model_validator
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


    total_timeout_seconds: float = Field(
        default=180.0,
        gt=0,
        le=600,
    )

    lease_duration_seconds: int = Field(
        default=240,
        gt=0,
        le=900,
    )

    retry_after_seconds: int = Field(
        default=5,
        ge=1,
        le=60,
    )

    @model_validator(mode="after")
    def validate_execution_limits(self):
        if self.lease_duration_seconds < self.total_timeout_seconds + 30:
            raise ValueError(
                "Lease duration must exceed total timeout "
                "by at least 30 seconds."
            )

        if self.timeout_seconds > self.total_timeout_seconds:
            raise ValueError(
                "Provider timeout cannot exceed total timeout."
            )

        return self


evaluation_agent_settings = EvaluationAgentSettings()
