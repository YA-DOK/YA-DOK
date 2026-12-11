"""F04 adapter for the existing F03 tables. No extra database tables required.

Reservations occupy simulation_action_requests.response_json with an F04-only marker.
The session row lock serializes reservation/commit against F03 actions without
holding a transaction open during the external LLM request.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4, uuid5

from sqlalchemy import func, select
from sqlalchemy.orm import defer, sessionmaker
from starlette.concurrency import run_in_threadpool

from app.ai.f04.contracts import (
    PatientReply,
    Reservation,
    SessionSnapshot,
    StoredMessage,
)
from app.ai.f04.errors import failure
from app.ai.f04.student_address import address_from_name
from app.models.case import CaseVersion
from app.models.profile import Profile
from app.models.simulation_action_request import SimulationActionRequestModel
from app.models.simulation_session import SimulationSessionModel
from app.services.simulation_pg_service import PostgresSimulationService, _hydrate
from app.simulation.action_request import create_action_identity
from app.simulation.engine import SimulationMessage

LEASE_SECONDS = 60  # Larger than model timeout. Expired claims are recoverable.
MAX_QUESTIONS_PER_SESSION = 80


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _id(session_id: UUID, message_id: UUID, content: str):
    return create_action_identity(session_id, message_id, "f04_chat", {"content": content})


def _payload(row):
    return row.response_json if isinstance(row.response_json, dict) else {}


def _stored(row) -> PatientReply | None:
    data = _payload(row)
    if data.get("_f04_status") == "complete":
        return PatientReply.model_validate(data["reply"])
    return None


def _expiry(data: dict) -> datetime:
    try:
        return datetime.fromisoformat(data["expires_at"])
    except (ValueError, TypeError, KeyError):
        return datetime.min.replace(tzinfo=UTC)


def _locked_session(db, session_id: UUID):
    return db.scalar(
        select(SimulationSessionModel)
        .where(SimulationSessionModel.id == session_id)
        .with_for_update()
    )


def _locked_pinned_session(db, sid, *, for_commit=False):
    s = SimulationSessionModel
    query = (
        select(s, CaseVersion.published_at)
        .outerjoin(CaseVersion, CaseVersion.id == s.case_version_id)
        .where(s.id == sid).with_for_update(of=s)
    )
    if not for_commit:
        query = query.options(defer(s.case_data))
    return db.execute(query).one_or_none()


def _check_pin(pair, owner, version):
    if pair is None or str(pair[0].user_id) != str(owner):
        raise failure(404, "SESSION_NOT_FOUND", "Simulation session not found.")
    row, published_at = pair
    if not published_at or str(row.case_version_id) != str(version):
        raise failure(409, "CASE_NOT_APPROVED", "The pinned approved case changed.")
    return row


def _deadline_reached(mode, minutes, started) -> bool:
    if mode != "test" or type(minutes) not in (int, float) or minutes <= 0 or started is None:
        return False
    if started.tzinfo is None:
        started = started.replace(tzinfo=UTC)
    return _utc_now() >= started + timedelta(minutes=minutes)


def _validate_open(row) -> None:
    if row is None:
        raise failure(404, "SESSION_NOT_FOUND", "Simulation session not found.")
    if row.case_version_id is None:
        raise failure(409, "CASE_NOT_PINNED", "Start the simulation from a published case.")
    if row.is_completed or row.is_paused:
        raise failure(409, "CHAT_NOT_ALLOWED", "Patient chat requires an active, unpaused session.")
    # F04 uses its own reservation path: reject late chats here, too.
    state = row.state_json or {}
    if _deadline_reached(state.get("mode"), state.get("duration_minutes"), row.created_at):
        raise failure(409, "TIME_LIMIT_REACHED", "Assessment time limit reached. Open the session to view its final status.")


def _chat_messages(row, limit: int) -> list[StoredMessage]:
    messages = (row.state_json or {}).get("messages", [])
    return [StoredMessage(
        role="student" if m["action"] == "patient_question" else "patient",
        content=m["content"][:1000],
        client_message_id=m.get("client_message_id"),
    ) for m in messages if isinstance(m, dict)
        and m.get("action") in {"patient_question", "patient_response"}
        and isinstance(m.get("content"), str)][-limit:]


class PostgresChatRepository:
    def __init__(self, factory: sessionmaker):
        self.factory = factory
        self.pg = PostgresSimulationService(factory)

    async def authorize_voice(self, session_id: UUID, owner: UUID, *, issue_token: bool = False):
        await run_in_threadpool(self._voice_lookup, session_id, owner, issue_token)

    async def voice_reply(self, sid: UUID, owner: UUID, mid: UUID, content: str) -> PatientReply | None:
        return await run_in_threadpool(self._voice_lookup, sid, owner, False, (mid, content))

    def _voice_lookup(self, sid: UUID, owner: UUID, issue_token: bool, reply_key=None):
        # Read only ownership, lifecycle and the assessment clock, never the blueprint or profile.
        s = SimulationSessionModel
        query = select(
            s.case_version_id, s.is_completed, s.is_paused, s.created_at,
            s.state_json["mode"].astext.label("mode"),
            s.state_json["duration_minutes"].label("minutes"), CaseVersion.published_at,
        ).outerjoin(CaseVersion, CaseVersion.id == s.case_version_id).where(s.id == sid, s.user_id == owner)
        if reply_key:
            mid, content = reply_key
            r = SimulationActionRequestModel
            query = query.add_columns(r.fingerprint, r.response_json).outerjoin(
                r, (r.session_id == s.id) & (r.request_id == mid)
            )
        with self.factory.begin() as db:
            if issue_token:
                query = query.with_for_update(of=s)
            row = db.execute(query).one_or_none()
            if row is None:
                raise failure(404, "SESSION_NOT_FOUND", "Simulation session not found.")
            if not row.published_at or row.is_completed or row.is_paused:
                raise failure(409, "VOICE_NOT_ALLOWED", "Voice requires an active, approved session.")
            if _deadline_reached(row.mode, row.minutes, row.created_at):
                raise failure(409, "TIME_LIMIT_REACHED", "Assessment time limit reached.")
            if reply_key:
                if row.fingerprint is None:
                    return None
                if row.fingerprint != _id(sid, mid, content).fingerprint:
                    raise failure(409, "IDEMPOTENCY_CONFLICT", "Message ID was already used with different content.")
                return _stored(row)
            if issue_token:
                # One bounded record per session. The row lock serializes competing workers.
                key = uuid5(sid, "point06-realtime-issuance")
                record = db.get(SimulationActionRequestModel, (sid, key))
                if record is None:
                    record = SimulationActionRequestModel(session_id=sid, request_id=key,
                                                          fingerprint="point06-realtime-issuance")
                    db.add(record)
                elif record.fingerprint != "point06-realtime-issuance":
                    raise failure(409, "IDEMPOTENCY_CONFLICT", "Voice token reservation conflict.")
                now = _utc_now().timestamp()
                recent = [t for t in _payload(record).get("issued", []) if now - t < 60]
                if len(recent) >= 6:
                    raise failure(429, "VOICE_TOKEN_LIMIT", "Voice token limit reached. Try again later.")
                record.response_json = {"issued": [*recent, now]}

    async def get_session(self, session_id: UUID) -> SessionSnapshot | None:
        return await run_in_threadpool(self._get_session, session_id)

    def _get_session(self, session_id: UUID) -> SessionSnapshot | None:
        with self.factory() as db:
            s = SimulationSessionModel
            row = db.execute(
                select(s.user_id, s.current_phase, s.is_completed, s.is_paused, s.case_data, s.case_version_id,
                       CaseVersion.published_at, CaseVersion.blueprint["ground_truth"]["final_diagnosis"].label("diagnosis"),
                       Profile.full_name)
                .outerjoin(CaseVersion, CaseVersion.id == s.case_version_id)
                .outerjoin(Profile, Profile.id == s.user_id)
                .where(s.id == session_id)
            ).one_or_none()
            if row is None:
                return None
            # Load the pinned session facts once. Only leak screening uses the hidden label/terms.
            blueprint = deepcopy(row.case_data)
            approved = row.published_at is not None

            if blueprint.get("schema_version") == "4.0":
                approved = False

                from app.models.case_review import CaseReviewApproval
                from app.services.v4_live_guard import verify_v4_chat_blueprint

                pinned = db.execute(
                    select(
                        CaseVersion.blueprint,
                        CaseReviewApproval.blueprint_sha256,
                    )
                    .outerjoin(
                        CaseReviewApproval,
                        CaseReviewApproval.case_version_id == CaseVersion.id,
                    )
                    .where(
                        CaseVersion.id == row.case_version_id,
                        CaseVersion.published_at.is_not(None),
                    )
                ).one_or_none()

                if pinned is not None:
                    try:
                        blueprint = verify_v4_chat_blueprint(
                            pinned.blueprint,
                            pinned.blueprint_sha256,
                            blueprint,
                        )
                        approved = True
                    except (ValueError, TypeError):
                        approved = False

            elif isinstance(row.diagnosis, dict):
                blueprint["ground_truth"] = {"final_diagnosis": row.diagnosis}
            return SessionSnapshot(
                session_id=session_id, owner_user_id=row.user_id, phase=row.current_phase,
                is_completed=row.is_completed, is_paused=row.is_paused, blueprint=blueprint,
                case_version_id=str(row.case_version_id or ""), is_approved_version=approved,
                student_address=address_from_name(row.full_name),
            )

    async def find_completed_reply(self, *, session_id: UUID, client_message_id: UUID, content: str) -> PatientReply | None:
        return await run_in_threadpool(self._find_completed_reply, session_id, client_message_id, content)

    def _find_completed_reply(self, sid: UUID, mid: UUID, content: str) -> PatientReply | None:
        identity = _id(sid, mid, content)
        with self.factory() as db:
            row = db.get(SimulationActionRequestModel, (sid, mid))
            if not row:
                return None
            if row.fingerprint != identity.fingerprint:
                raise failure(409, "IDEMPOTENCY_CONFLICT", "Message ID was already used with different content.")
            return _stored(row)

    async def reserve_message(self, *, session_id: UUID, client_message_id: UUID, content: str, snapshot: SessionSnapshot) -> Reservation:
        return await run_in_threadpool(self._reserve, session_id, client_message_id, content, snapshot)

    def _reserve(self, sid: UUID, mid: UUID, content: str, snapshot: SessionSnapshot) -> Reservation:
        identity = _id(sid, mid, content)
        with self.factory.begin() as db:
            row = _check_pin(_locked_pinned_session(db, sid), snapshot.owner_user_id, snapshot.case_version_id)

            previous = db.get(SimulationActionRequestModel, (sid, mid))
            if previous is not None:
                if previous.fingerprint != identity.fingerprint:
                    raise failure(409, "IDEMPOTENCY_CONFLICT", "Message ID was already used with different content.")
                reply = _stored(previous)
                if reply is not None:
                    return Reservation(state="existing", existing=reply)
            _validate_open(row)
            now = _utc_now()
            other = list(db.scalars(select(SimulationActionRequestModel).where(
                SimulationActionRequestModel.session_id == sid,
                SimulationActionRequestModel.response_json["_f04_status"].astext == "pending",
            )))
            for active in other:
                if active.request_id != mid and _expiry(_payload(active)) > now:
                    raise failure(409, "MESSAGE_IN_PROGRESS", "Another patient question is being processed.")
            completed_count = db.scalar(select(func.count()).select_from(SimulationActionRequestModel).where(
                SimulationActionRequestModel.session_id == sid,
                SimulationActionRequestModel.response_json["_f04_status"].astext == "complete",
            )) or 0
            if completed_count >= MAX_QUESTIONS_PER_SESSION:
                raise failure(429, "CHAT_LIMIT_REACHED", "Question limit reached for this case.")
            if previous is not None and _expiry(_payload(previous)) > now:
                return Reservation(state="in_progress")
            token = str(uuid4())
            pending = {
                "_f04_status": "pending", "lease_token": token,
                "expires_at": (now + timedelta(seconds=LEASE_SECONDS)).isoformat(),
                "content": content, "owner": str(snapshot.owner_user_id), "version": snapshot.case_version_id,
            }
            if previous is None:
                db.add(SimulationActionRequestModel(
                    session_id=sid, request_id=mid,
                    fingerprint=identity.fingerprint, response_json=pending,
                ))
            else:
                previous.response_json = pending
            return Reservation(
                state="reserved", lease_token=token,
                recent_context=tuple(_chat_messages(row, 10)),
            )

    async def recent_messages(self, session_id: UUID, *, limit: int) -> list[StoredMessage]:
        return await run_in_threadpool(self._messages, session_id, limit)

    async def list_messages(self, *, session_id: UUID, limit: int) -> list[StoredMessage]:
        return await run_in_threadpool(self._messages, session_id, limit)

    def _messages(self, sid: UUID, limit: int) -> list[StoredMessage]:
        with self.factory() as db:
            row = db.get(SimulationSessionModel, sid)
            if row is None:
                raise failure(404, "SESSION_NOT_FOUND", "Simulation session not found.")
            return _chat_messages(row, limit)

    async def finish_message(self, *, session_id: UUID, client_message_id: UUID, reply: PatientReply, lease_token: str) -> None:
        await run_in_threadpool(self._finish, session_id, client_message_id, reply, lease_token)

    def _finish(self, sid: UUID, mid: UUID, reply: PatientReply, token: str) -> None:
        with self.factory.begin() as db:
            pair = _locked_pinned_session(db, sid, for_commit=True)
            request_row = db.get(SimulationActionRequestModel, (sid, mid))
            data = _payload(request_row) if request_row else {}
            if data.get("_f04_status") != "pending" or data.get("lease_token") != token:
                raise failure(409, "MESSAGE_LEASE_LOST", "This message is no longer pending. Please retry.")
            if _expiry(data) <= _utc_now():
                raise failure(409, "MESSAGE_LEASE_EXPIRED", "The message request timed out. Please retry.")
            session_row = _check_pin(pair, data.get("owner"), data.get("version"))
            _validate_open(session_row)
            question = data["content"]
            all_events = self.pg._events(db, sid)
            simulation = _hydrate(session_row, all_events)
            old_count = len(simulation.events)
            simulation.messages.append(SimulationMessage(role="user", content=question, action="patient_question", client_message_id=str(mid)))
            simulation.record_event("patient_question", {"question": question, "client_message_id": str(mid)})
            simulation.messages.append(SimulationMessage(role="assistant", content=reply.reply, action="patient_response", client_message_id=str(mid)))
            simulation.record_event("patient_response", {
                "response": reply.reply,
                "client_message_id": str(mid),
                "intent": reply.intent,
                "answerability": reply.answerability,
                "fact_ids": reply.fact_ids,
                "model": reply.model,
            })
            self.pg._save_state(session_row, simulation)
            self.pg._append_events(db, simulation, old_count)
            request_row.response_json = {
                "_f04_status": "complete",
                "reply": reply.model_dump(mode="json"),
            }

    async def release_reservation(self, *, session_id: UUID, client_message_id: UUID, lease_token: str) -> None:
        await run_in_threadpool(self._release, session_id, client_message_id, lease_token)

    def _release(self, sid: UUID, mid: UUID, token: str) -> None:
        with self.factory.begin() as db:
            row = _locked_session(db, sid)
            if row is None:
                return
            request_row = db.get(SimulationActionRequestModel, (sid, mid))
            data = _payload(request_row) if request_row else {}
            if data.get("_f04_status") == "pending" and data.get("lease_token") == token:
                db.delete(request_row)
