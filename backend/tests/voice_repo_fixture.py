"""Use the real voice lifecycle checks with a synthetic SELECT result."""
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

from app.ai.f04.postgres_repository import PostgresChatRepository
from app.simulation.action_request import create_action_identity


def voice_repo(sid, owner, scenario, mid=None):
    factory = MagicMock()
    db = factory.begin.return_value.__enter__.return_value

    def execute(query):
        values = query.compile().params.values()
        assert sid in values and owner in values
        row = SimpleNamespace(
            is_paused=scenario == "paused", is_completed=scenario == "completed",
            published_at=None if scenario == "unapproved" else datetime.now(UTC),
            created_at=datetime.now(UTC), mode="training", minutes=15,
        )
        if mid is not None:
            assert mid in values
            content = "different" if scenario == "wrong_content" else "student question"
            row.fingerprint = create_action_identity(sid, mid, "f04_chat", {"content":content}).fingerprint
            row.response_json = {"_f04_status":"complete", "reply":{
                "session_id":str(sid), "client_message_id":str(owner if scenario == "wrong_reply" else mid),
                "intent":"history_question", "answerability":"answered", "reply":"saved patient reply",
                "request_id":"fixture", "fact_ids":["fixture__0"],
            }}
            if scenario == "no_reply":
                row.fingerprint = None
        return SimpleNamespace(one_or_none=lambda: None if scenario in {"missing_session", "wrong_owner"} else row)

    db.execute.side_effect = execute
    db.get.return_value = None
    return PostgresChatRepository(factory)
