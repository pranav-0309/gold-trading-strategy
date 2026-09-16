"""The single JSON error envelope every failing request is rendered with.

Shape (contract §11)::

    {"error": {"code": str, "message": str, "detail": <optional>}}

:class:`ApiError` is the application-level base: routes raise a subclass and the
handler installed by :func:`register_error_handlers` turns it into the envelope
with the subclass's ``status_code`` and ``code``. The broker taxonomy is mapped
wholesale to ``503 broker_unavailable`` so a terminal failure never surfaces as a
500; :class:`~app.broker.base.OrderRejected` is the one exception, reported as
``503 order_rejected`` because the request was understood and refused rather than
the broker being unreachable. FastAPI's own ``RequestValidationError`` and
``HTTPException`` are folded into the same envelope, and an unhandled exception
becomes a generic 500 whose message never leaks internals.
"""

import logging
from typing import Any, cast

from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.broker.base import BrokerError, OrderRejected
from app.logging_setup import log_extra

logger = logging.getLogger(__name__)

# Status code -> envelope code for exceptions that arrive without one of their own.
_STATUS_CODES: dict[int, str] = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    422: "validation_error",
    503: "broker_unavailable",
}


class ApiError(Exception):
    """Base for application errors that map to a specific HTTP status."""

    status_code: int = 500
    code: str = "internal_error"

    def __init__(self, message: str, *, detail: Any = None) -> None:
        super().__init__(message)
        self.message = message
        self.detail = detail


class AuthError(ApiError):
    """The request is missing a valid bearer token."""

    status_code = 401
    code = "unauthorized"


class NotFoundError(ApiError):
    """The addressed resource does not exist."""

    status_code = 404
    code = "not_found"


class ValidationApiError(ApiError):
    """The request is well-formed HTTP but semantically invalid."""

    status_code = 422
    code = "validation_error"


class BrokerApiError(ApiError):
    """The broker is unavailable or refused the request."""

    status_code = 503
    code = "broker_unavailable"


class ConflictError(ApiError):
    """The request conflicts with the current state of the resource."""

    status_code = 409
    code = "conflict"


def _envelope(code: str, message: str, detail: Any = None) -> dict[str, Any]:
    """Build the ``{"error": {...}}`` body, omitting ``detail`` when it is None."""
    error: dict[str, Any] = {"code": code, "message": message}
    if detail is not None:
        error["detail"] = detail
    return {"error": error}


def _code_for_status(status_code: int) -> str:
    """Return the envelope code for an HTTP status, defaulting to ``"error"``."""
    return _STATUS_CODES.get(status_code, "error")


async def _api_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """Render an :class:`ApiError` with its own status, code and message."""
    api_exc = cast(ApiError, exc)
    return JSONResponse(
        status_code=api_exc.status_code,
        content=_envelope(api_exc.code, api_exc.message, api_exc.detail),
    )


async def _broker_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """Render any broker-taxonomy failure as 503, preserving the broker message."""
    broker_exc = cast(BrokerError, exc)
    code = "order_rejected" if isinstance(broker_exc, OrderRejected) else "broker_unavailable"
    return JSONResponse(
        status_code=503,
        content=_envelope(code, str(broker_exc)),
    )


async def _validation_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """Render a pydantic/FastAPI validation failure as 422 with the error list."""
    validation_exc = cast(RequestValidationError, exc)
    return JSONResponse(
        status_code=422,
        content=_envelope(
            "validation_error",
            "Request validation failed",
            jsonable_encoder(validation_exc.errors()),
        ),
    )


async def _http_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Render a Starlette/FastAPI ``HTTPException``, preserving its status code."""
    http_exc = cast(HTTPException, exc)
    message = "HTTP error" if http_exc.detail is None else str(http_exc.detail)
    return JSONResponse(
        status_code=http_exc.status_code,
        content=_envelope(_code_for_status(http_exc.status_code), message),
    )


async def _unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """Render an unexpected failure as a generic 500 and log the traceback."""
    logger.error(
        "Unhandled API exception",
        exc_info=exc,
        extra=log_extra(method=request.method, path=request.url.path),
    )
    return JSONResponse(
        status_code=500,
        content=_envelope("internal_error", "Internal server error"),
    )


def register_error_handlers(app: FastAPI) -> None:
    """Install handlers that render every failure as the envelope above."""
    app.add_exception_handler(ApiError, _api_error_handler)
    app.add_exception_handler(BrokerError, _broker_error_handler)
    app.add_exception_handler(RequestValidationError, _validation_error_handler)
    app.add_exception_handler(HTTPException, _http_exception_handler)
    app.add_exception_handler(Exception, _unhandled_error_handler)


__all__ = [
    "ApiError",
    "AuthError",
    "BrokerApiError",
    "ConflictError",
    "NotFoundError",
    "ValidationApiError",
    "register_error_handlers",
]
