import os
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    clinical_reviewer_user_ids: str = ""
    app_env: str = "development"
    cors_origins: list[str] = ["http://localhost:3000"]
    ya_dok_f03_runtime: str = ""

    # Case Builder: opt-in, including shared database access.
    ya_dok_case_builder_local: str = "0"
    ya_dok_case_builder_shared: str = "0"
    ya_dok_case_builder_live: str = "0"
    ya_dok_case_builder_sandbox: str = "0"
    ya_dok_case_builder_sandbox_live: str = "0"

    # Supabase
    supabase_url: str = ""
    supabase_key: str = ""
    supabase_jwt_secret: str = ""

    # Database
    database_url: str = ""
    migration_database_url: str = ""

    # AI
    llm_provider: str = "openrouter"
    openrouter_api_key: str = ""
    llm_model: str = ""
    # AI Evaluator rubric judge: one call per evaluated session. Empty model =
    # use llm_model; evaluator_judge_enabled=false = rules only.
    evaluator_judge_enabled: bool = True
    evaluator_judge_model: str = ""

    # Pediatric RAG knowledge directory
    rag_knowledge_dir: str = ""

    # Point06 voice (opt-in development only)
    voice_enabled: bool = False
    elevenlabs_api_key: str = ""
    elevenlabs_voice_id: str = ""

    # Redis
    redis_url: str = ""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        extra="ignore",
    )


settings = Settings()
if settings.ya_dok_f03_runtime and "YA_DOK_F03_RUNTIME" not in os.environ:
    os.environ["YA_DOK_F03_RUNTIME"] = settings.ya_dok_f03_runtime
