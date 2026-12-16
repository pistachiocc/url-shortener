import logging
import os
import time
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse, RedirectResponse
from pydantic import AnyHttpUrl, BaseModel, Field
from redis import Redis
from sqlalchemy.orm import Session

from .cache import get_cache
from .database import get_db
from .logging_config import configure_logging
from .rate_limit import enforce_create_rate_limit
from .request_context import current_request_id
from .services.redirect_service import (
    URLExpiredError,
    URLNotFoundError,
    get_original_url,
)
from .services.url_service import ShortCodeGenerationError, create_short_url
from .short_code import is_valid_short_code

configure_logging()

PUBLIC_BASE_URL = os.getenv(
    "PUBLIC_BASE_URL",
    "http://localhost:8000",
).rstrip("/")

app = FastAPI(title="URL Shortener")

request_logger = logging.getLogger("app.http")


@app.middleware("http")
async def log_http_requests(request: Request, call_next):
    request_id = str(uuid4())
    token = current_request_id.set(request_id)

    start_time = time.perf_counter()

    try:
        try:
            response = await call_next(request)
        except Exception:
            duration_ms = (time.perf_counter() - start_time) * 1000

            request_logger.exception(
                "HTTP request failed",
                extra={
                    "event": "http_request_error",
                    "method": request.method,
                    "path": request.url.path,
                    "status_code": 500,
                    "duration_ms": round(duration_ms, 2),
                },
            )
            response = PlainTextResponse(
                "Internal Server Error",
                status_code=500,
            )
            response.headers["X-Request-ID"] = request_id
            return response

        duration_ms = (time.perf_counter() - start_time) * 1000

        response.headers["X-Request-ID"] = request_id

        request_logger.info(
            "HTTP request completed",
            extra={
                "event": "http_request",
                "method": request.method,
                "path": request.url.path,
                "status_code": response.status_code,
                "duration_ms": round(duration_ms, 2),
            },
        )

        return response

    finally:
        current_request_id.reset(token)


class URLRequest(BaseModel):
    long_url: AnyHttpUrl
    expires_in_seconds: int | None = Field(
        default=None,
        gt=0,
        le=31_536_000,
    )


@app.post(
    "/api/v1/urls",
    status_code=201,
    dependencies=[Depends(enforce_create_rate_limit)],
)
def create_url(
    request: URLRequest,
    db: Session = Depends(get_db),
):
    try:
        result = create_short_url(
            db=db,
            original_url=str(request.long_url),
            expires_in_seconds=request.expires_in_seconds,
        )
    except ShortCodeGenerationError as exc:
        raise HTTPException(
            status_code=503,
            detail=str(exc),
        ) from exc

    return {
        "code": result.code,
        "short_url": f"{PUBLIC_BASE_URL}/{result.code}",
        "expires_at": result.expires_at,
    }


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/{code}")
def redirect(
    code: str,
    db: Session = Depends(get_db),
    cache: Redis = Depends(get_cache),
):
    # Validate short code before accessing storage
    if not is_valid_short_code(code):
        raise HTTPException(
            status_code=404,
            detail="URL not found",
        )

    try:
        original_url = get_original_url(
            code=code,
            db=db,
            cache=cache,
        )

    except URLNotFoundError as exc:
        raise HTTPException(
            status_code=404,
            detail=str(exc),
        ) from exc
    except URLExpiredError as exc:
        raise HTTPException(
            status_code=410,
            detail=str(exc),
        ) from exc

    return RedirectResponse(
        url=original_url,
        status_code=302,
    )
