
import logging
import time
from contextlib import asynccontextmanager
from typing import Annotated
from uuid import UUID

import httpx
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.config import settings

bearer_scheme = HTTPBearer(auto_error=False)


def turn_id(request: Request | None) -> UUID | None:
    try:
        return UUID(request.headers.get("X-YADOK-Turn-ID", ""))
    except (ValueError, AttributeError):
        return None


def log_stage(request, stage: str, started: float) -> None:
    logging.getLogger("uvicorn.error").info(
        "voice_stage turn_id=%s stage=%s ms=%.2f",
        turn_id(request) or "-", stage, 1000 * (time.perf_counter() - started),
    )


@asynccontextmanager
async def _auth_client(request):
    # App-scoped transport; every request still validates its own bearer token.
    client = getattr(request.app.state, "yadok_auth_http_client", None) if request is not None else None
    if client is not None:
        yield client
    else:
        # Preserve direct-call and no-lifespan test compatibility.
        async with httpx.AsyncClient(timeout=15.0) as client:
            yield client


async def get_current_user(
    credentials: Annotated[
        HTTPAuthorizationCredentials | None,
        Depends(bearer_scheme),
    ],
    request: Request = None,
) -> dict:
    if credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Check configuration without printing any secret values.
    if not settings.supabase_url or not settings.supabase_key:
        print(
            "SUPABASE CONFIG ERROR:",
            f"URL configured={bool(settings.supabase_url)},",
            f"key configured={bool(settings.supabase_key)}",
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication configuration is incomplete",
        )

    token = credentials.credentials
    auth_url = (
        f"{settings.supabase_url.rstrip('/')}/auth/v1/user"
    )

    auth_started = time.perf_counter()
    try:
        async with _auth_client(request) as client:
            response = await client.get(
                auth_url,
                headers={
                    "apikey": settings.supabase_key,
                    "Authorization": f"Bearer {token}",
                },
            )

    except httpx.RequestError as exc:
        # Log the exception type, never the access token or API key.
        print(
            "SUPABASE CONNECTION ERROR:",
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication service unavailable",
        ) from None

    log_stage(request, "authentication", auth_started)

    if response.status_code != 200:
        if response.status_code >= 500:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Authentication service unavailable",
            )

        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user = response.json()

    if not user.get("id"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid user",
        )

    return {
        "id": user["id"],
        "email": user.get("email"),
    }
