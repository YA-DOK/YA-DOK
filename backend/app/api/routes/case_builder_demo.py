"""Opt-in admin-only synthetic demo; no arbitrary uploaded data sent to models."""

import os

from fastapi import APIRouter, Depends, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from app.api.routes.case_builder import XLSX_TYPE, require_local_builder
from app.api.routes.cases import require_admin
from app.core.config import settings
from app.services.builder_database import flag, shared_enabled
from app.services.case_builder_demo import DemoBusy, run_demo, validate_demo
from app.services.case_builder_preflight import MAX_UPLOAD_BYTES


def require_live_demo() -> None:
    if not flag("YA_DOK_CASE_BUILDER_LIVE"):
        raise HTTPException(404, "Not found")


router = APIRouter(
    prefix="/admin/case-builder",
    tags=["Case Builder (Local Admin)"],
    dependencies=[
        Depends(require_local_builder),
        Depends(require_live_demo),
        Depends(require_admin),
    ],
)


@router.post(
    "/run-demo",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {XLSX_TYPE: {"schema": {"type": "string", "format": "binary"}}},
        }
    },
)
async def run(request: Request):
    if request.headers.get("x-case-builder-confirm") != "synthetic-live-demo":
        raise HTTPException(400, "Explicit live synthetic demo confirmation required")
    if request.headers.get("content-type", "").split(";")[0].strip() != XLSX_TYPE:
        raise HTTPException(415, "Upload the supplied XLSX demo workbook")
    key = os.getenv("OPENROUTER_API_KEY", settings.openrouter_api_key)
    shared = shared_enabled()
    url = "" if shared else os.getenv("F03_TEST_DATABASE_URL", "")
    if not key.strip() or (not shared and not url):
        raise HTTPException(503, "Local demo credentials or database not configured")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > MAX_UPLOAD_BYTES:
            raise HTTPException(413, "Workbook exceeds upload limit")
        raw.extend(chunk)
    try:
        validate_demo(bytes(raw))
    except ValueError:
        raise HTTPException(
            422, "Only the unchanged supplied fictional workbook is enabled"
        ) from None
    try:
        if shared:
            return await run_in_threadpool(run_demo, bytes(raw), key, shared=True)
        return await run_in_threadpool(run_demo, bytes(raw), key, url)
    except DemoBusy:
        raise HTTPException(409, "A demo is already running") from None
    except Exception:  # noqa: BLE001 - fail closed, never echo provider or database details
        raise HTTPException(
            422, "Demo stopped; check local configuration and provider availability"
        ) from None
