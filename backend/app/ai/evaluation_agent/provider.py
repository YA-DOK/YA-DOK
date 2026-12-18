
"""LLM provider for the clinical evaluation agent."""

from langchain_openai import ChatOpenAI

from app.core.config import settings

from .config import (
    EvaluationAgentSettings,
    evaluation_agent_settings,
)


def create_evaluation_model(
    config: EvaluationAgentSettings | None = None,
) -> ChatOpenAI:
    """Create a tool-capable model for clinical evaluation."""

    config = config or evaluation_agent_settings

    api_key = settings.openrouter_api_key
    model_name = config.model or settings.llm_model

    if not api_key:
        raise ValueError(
            "OpenRouter API key is missing."
        )

    if not model_name:
        raise ValueError(
            "Evaluation agent model is missing."
        )

    return ChatOpenAI(
        model=model_name,
        api_key=api_key,
        base_url=config.base_url,
        temperature=config.temperature,
        max_tokens=config.max_tokens,
        use_responses_api=False,
        timeout=config.timeout_seconds,
        max_retries=config.max_retries,
    )
