"""Opt-in local admin-only Case Builder preparation endpoint."""

from __future__ import annotations

import os

from fastapi import APIRouter, Depends, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from app.api.routes.cases import require_admin
from app.services.case_builder_preflight import MAX_UPLOAD_BYTES, prepare_workbook

XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def require_local_builder() -> None:
    if os.getenv("APP_ENV") != "local" or os.getenv("YA_DOK_CASE_BUILDER_LOCAL") != "1":
        raise HTTPException(404, "Not found")


router = APIRouter(
    prefix="/admin/case-builder",
    tags=["Case Builder (Local Admin)"],
    dependencies=[Depends(require_local_builder), Depends(require_admin)],
)


@router.post(
    "/preflight",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {XLSX_TYPE: {"schema": {"type": "string", "format": "binary"}}},
        }
    },
)
async def preflight(request: Request):
    if request.headers.get("x-case-builder-confirm") != "authorized-local-data":
        raise HTTPException(400, "Explicit local data authorization required")
    if request.headers.get("content-type", "").split(";")[0].strip() != XLSX_TYPE:
        raise HTTPException(415, "Upload an XLSX workbook")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > MAX_UPLOAD_BYTES:
            raise HTTPException(413, "Workbook exceeds upload limit")
        raw.extend(chunk)
    try:
        return await run_in_threadpool(prepare_workbook, bytes(raw))
    except Exception:  # noqa: BLE001 - parser boundary: never echo source values or paths
        raise HTTPException(
            422, "Workbook preparation failed; check template and limits"
        ) from None
