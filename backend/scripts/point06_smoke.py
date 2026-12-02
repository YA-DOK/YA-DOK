"""Three synthetic F04 turns. Default uses a mock provider and in-memory repository.

Pass --live only with approval for up to six Luna requests (one coverage repair per
turn). The live switch does not contact a database or synthesize/record speech.
"""
import argparse
import asyncio
import sys
from pathlib import Path
from time import perf_counter
from uuid import uuid4

import httpx
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from f04_cross_case_smoke import MemoryRepository, history

from app.ai.f04.contracts import PatientChatResult, QuestionPart, SendMessageRequest
from app.ai.f04.provider import ModelSettings, OpenRouterTextModel
from app.ai.f04.service import ChatService

CASES = [
    ("ممكن تحكيلي بنتك مالها؟", [
        ("ممكن تحكيلي بنتك مالها؟", ["symptoms__0"], "بنتي عندها سخونية وكحة."),
    ], "بنتي عندها سخونية وكحة."),
    ("الحرارة وصلت كام وبقالها قد إيه؟", [
        ("الحرارة وصلت كام", ["temperature__0"], "وصلت ٣٩ درجة."),
        ("وبقالها قد إيه؟", ["duration__0"], "بقالها ٣ أيام."),
    ], "وصلت ٣٩ درجة وبقالها ٣ أيام."),
    ("الكحة dry ولا ببلغم؟", [
        ("الكحة dry ولا ببلغم؟", [], ""),
    ], "مش عارفة نوع الكحة."),
]


class FixtureModel:
    async def generate(self, *, messages, **kwargs):
        question = messages[-1]["content"]
        _, parts, reply = next(row for row in CASES if row[0] == question)
        evidence = [fid for _, ids, _ in parts for fid in ids]
        return PatientChatResult(intent="history_question", answerability="answered" if evidence else "unknown",
            fact_ids=evidence, reply=reply, parts=[QuestionPart(span=s, fact_ids=ids, reply=r,
                answerability="answered" if ids else "unknown") for s, ids, r in parts]), "fixture"


async def run(live):
    repo = MemoryRepository({
        "schema_version":"3.2", "persona":{"respondent_role":"mother", "speech_language":"ar-EG"},
        "patient":{"display_name":"Synthetic child", "age_months":18, "sex":"female"},
        "history_items":[history("symptoms","Fever and cough."), history("temperature","Peak temperature 39 degrees."),
                         history("duration","Fever for three days.")],
    })
    async with httpx.AsyncClient() as client:
        model = FixtureModel()
        if live:
            from app.core.config import settings
            if not settings.openrouter_api_key:
                raise SystemExit("OpenRouter is not configured.")
            model = OpenRouterTextModel(ModelSettings(settings.openrouter_api_key), client)
        service = ChatService(repo, model)
        passed = 0
        for number, (question, parts, _) in enumerate(CASES, 1):
            expected = {fid for _, ids, _ in parts for fid in ids}
            start = perf_counter()
            try:
                saved = await service.send(session_id=repo.session_id, user_id=repo.user_id,
                    request=SendMessageRequest(client_message_id=uuid4(), content=question))
                ok = (saved.intent == "history_question" and saved.answerability == ("answered" if expected else "unknown")
                      and (expected.issubset(saved.fact_ids) if number == 1 else expected == set(saved.fact_ids)))
            except HTTPException:
                ok = False
            passed += int(ok)
            print(f"turn={number} accepted={ok} elapsed_ms={1000*(perf_counter()-start):.1f}")
    print(f"{'Live' if live else 'Mock'} structural acceptance {passed}/{len(CASES)}")
    return int(passed != len(CASES))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", help="use paid OpenRouter for these three synthetic questions")
    sys.exit(asyncio.run(run(parser.parse_args().live)))
