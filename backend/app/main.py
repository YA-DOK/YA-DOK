
import json
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response

from app.api.routes import auth, health, simulation, users
from app.core.config import settings
from app.core.observability import init_sentry
from app.services.simulation_pg_service import CaseVersionNotCertified

# Before the app is built, so the FastAPI integration instruments it.
init_sentry()


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Speech, validation and playback routinely span the default five-second idle expiry.
    async with httpx.AsyncClient(
        limits=httpx.Limits(max_connections=40, max_keepalive_connections=20, keepalive_expiry=60.0),
        timeout=httpx.Timeout(15.0, connect=2.0),
    ) as client, httpx.AsyncClient(
        timeout=15.0,
        limits=httpx.Limits(max_connections=40, max_keepalive_connections=20),
    ) as auth_client:
        app.state.f04_http_client = client
        app.state.yadok_auth_http_client = auth_client
        if settings.knowledge_warm_up:
            from app.ai.rag.retriever import warm_up

            warm_up()
        try:
            yield
        finally:
            app.state.yadok_auth_http_client = None


app = FastAPI(
    lifespan=lifespan,
    title="Yadok AI API",
    version="0.1.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(CaseVersionNotCertified)
async def case_version_not_certified(_request: Request, _exc: CaseVersionNotCertified) -> JSONResponse:
    # One answer for every route that loads or advances a session.
    return JSONResponse(status_code=409, content={
        "code": "CASE_NOT_APPROVED",
        "detail": "This case version has no valid clinical approval, so the session cannot continue.",
    })


@app.exception_handler(RequestValidationError)
async def invalid_request(_request: Request, exc: RequestValidationError) -> Response:
    # FastAPI's own answer, except that it does not echo the submitted value, and is
    # written as ASCII: a lone surrogate in the request must not turn the 422 into a 500.
    errors = [{k: v for k, v in error.items() if k != "input"} for error in exc.errors()]
    return Response(status_code=422, media_type="application/json",
                    content=json.dumps({"detail": jsonable_encoder(errors)}))


# Health endpoints
app.include_router(
    health.router,
    prefix="/api",
)

# Authentication endpoints
app.include_router(
    auth.router,
    prefix="/api/v1",
)

# User profile endpoints
app.include_router(
    users.router,
    prefix="/api/v1",
)

# Medical simulation endpoints
app.include_router(
    simulation.router,
    prefix="/api/v1",
)

# YA-DOK F02 CASE MANAGEMENT ROUTERS
from app.api.routes import (
    admin_case_library,
    admin_references,
    case_approval,
    case_lifecycle,
    cases,
    student_cases,
)

app.include_router(cases.router, prefix="/api/v1")
app.include_router(student_cases.router, prefix="/api/v1")
app.include_router(case_lifecycle.router, prefix="/api/v1")
app.include_router(admin_case_library.router, prefix="/api/v1")
app.include_router(case_approval.router, prefix="/api/v1")
app.include_router(admin_references.router, prefix="/api/v1")

# F02 + F03 published-case integration
from app.api.routes import published_simulation

app.include_router(published_simulation.router, prefix="/api/v1")

# F04: version-pinned, authorized, idempotent patient chat API.
from app.api.routes import patient_chat

app.include_router(patient_chat.router, prefix="/api/v1")

# F05 clinical catalog and private, session-owned imaging assets.
from app.feature05 import session_api as f05_session_api

app.include_router(f05_session_api.router, prefix="/api/v1")

# Point06 development voice transcription
from app.api.routes import voice

app.include_router(voice.router, prefix="/api/v1")
# Case Builder local admin API
from app.api.routes import case_builder

app.include_router(case_builder.router, prefix="/api/v1")

# Case Builder live synthetic demo
from app.api.routes import case_builder_demo

app.include_router(case_builder_demo.router, prefix="/api/v1")


# Local admin-only V4 sandbox; separate from student sessions.
from app.api.routes import admin_case_sandbox, tutor_evaluator

app.include_router(admin_case_sandbox.router, prefix="/api/v1")
app.include_router(tutor_evaluator.router, prefix="/api/v1")
