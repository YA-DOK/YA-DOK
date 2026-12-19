from fastapi import APIRouter

from app.ai.rag.retriever import knowledge_status

router = APIRouter(tags=["health"])


@router.get("/health")
def health_check():
    return {"status": "ok"}


@router.get("/health/knowledge")
def knowledge_health():
    """Knowledge base origin (database/files) and whether semantic search is on."""
    status = knowledge_status()
    if status.get("reason") == "loading":
        state = "loading"
    else:
        state = "degraded" if status.get("degraded") else "ok"
    return {"status": state, **status}
