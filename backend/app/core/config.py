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

    # Error monitoring (Sentry). Empty DSN = disabled (local, tests, CI).
    sentry_dsn: str = ""
    sentry_environment: str = ""  # defaults to app_env
    sentry_traces_sample_rate: float = 0.0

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
    # AI Evaluator rubric judge: the only LLM call per evaluation (it also
    # writes the coaching note). Its own model, never the patient's LLM_MODEL by
    # accident; gpt-6-luna was among the cheapest OpenRouter models in Dec 2026.
    # evaluator_judge_enabled=false = rules only (no LLM call at all).
    evaluator_judge_enabled: bool = True
    evaluator_judge_model: str = "openai/gpt-6-luna"
    # The judge writes a few thousand tokens (Arabic reasons); 45 s leaves room on slow links.
    evaluator_judge_timeout_seconds: float = 45.0
    # Reference library proposals (offline, once per diagnosis): the model that
    # picks which candidate lines support each case item.  Empty = the judge
    # model; any OpenRouter model id.  Its picks are only suggestions: a
    # reviewer approves every quote before students see it.
    reference_selector_model: str = ""
    reference_selector_timeout_seconds: float = 90.0
    # Auto-approve a suggestion when at least this many independent sources
    # agree on it.  0 = off (every quote needs a reviewer).  Turn on only after
    # auto picks have been measured against human reviews.
    reference_auto_approve_min_sources: int = 0
    # AI reviewer of proposed quotes (app/ai/examiner/reference_review.py).
    # Measured 2026-12-20 against 22 human decisions (`library_cli measure`):
    # gpt-6.3-astra 22/22, claude-fable-5.2 21/22, gpt-6-luna 19-20/22. It runs once per
    # new diagnosis (not per student), so the stronger model costs cents.
    reference_reviewer_model: str = "openai/gpt-6.3-astra"
    reference_auto_review: bool = True
    reference_auto_review_min_confidence: float = 0.9
    # Publishing a case proposes and AI-reviews quotes for its items that have
    # none (background job, see app/ai/examiner/reference_automation.py).
    reference_auto_propose_on_publish: bool = True

    # Pediatric RAG knowledge base.
    # knowledge_store: "database" (Supabase tables, see app/models/knowledge.py),
    # "files" (data/knowledge JSONL seed files; tests and offline work) or
    # "auto" (database when it has active sources, otherwise files).
    knowledge_store: str = "auto"
    # Load the knowledge base in the background at startup; when the database
    # cannot be read the files serve and a background retry swaps it in later.
    # Off by default: evaluator reports use the reviewed reference library (no search), so
    # only the offline pin proposer (app.ai.examiner.pinned) reads it.
    knowledge_warm_up: bool = False
    rag_knowledge_dir: str = ""
    # Semantic recall: multilingual embeddings through OpenRouter.  bge-m3:
    # Arabic + English, 1024 dims, open weights, ~$0.01 per 1M tokens (Dec 2026).
    embeddings_enabled: bool = True
    embedding_model: str = "baai/bge-m3"
    embedding_timeout_seconds: float = 10.0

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
