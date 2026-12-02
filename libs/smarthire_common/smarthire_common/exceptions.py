"""Framework-agnostic domain errors + a FastAPI handler registrar."""

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse


class SmartHireError(Exception):
    status_code: int = status.HTTP_400_BAD_REQUEST
    detail: str = "An error occurred."

    def __init__(self, detail: str | None = None) -> None:
        if detail is not None:
            self.detail = detail
        super().__init__(self.detail)


class NotFoundError(SmartHireError):
    status_code = status.HTTP_404_NOT_FOUND
    detail = "Resource not found."


class ConflictError(SmartHireError):
    status_code = status.HTTP_409_CONFLICT
    detail = "Resource conflict."


class ValidationError(SmartHireError):
    status_code = 422
    detail = "Validation failed."


class AuthError(SmartHireError):
    status_code = status.HTTP_401_UNAUTHORIZED
    detail = "Could not validate credentials."


class ForbiddenError(SmartHireError):
    status_code = status.HTTP_403_FORBIDDEN
    detail = "You do not have permission to perform this action."


class ServiceUnavailableError(SmartHireError):
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    detail = "A dependency is unavailable; please retry shortly."


_MAX_SCANNED_BODY = 2 * 1024 * 1024


class RejectNullBytesMiddleware:
    """Reject NUL characters (``\\x00`` / ``\\u0000`` / ``%00``) in the query string or a JSON
    body with a 422. PostgreSQL cannot store them, so without this a stray NUL in
    any text field surfaces as an unhandled 500. Uploads (multipart) are untouched."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        query = scope.get("query_string", b"")
        bad = b"\x00" in query or b"%00" in query
        headers = dict(scope.get("headers", []))
        length = int(headers.get(b"content-length", b"0") or 0)
        if (
            not bad
            and headers.get(b"content-type", b"").startswith(b"application/json")
            and length <= _MAX_SCANNED_BODY
        ):
            original_receive = receive
            chunks = []
            while True:
                message = await original_receive()
                chunks.append(message)
                if message["type"] != "http.request" or not message.get("more_body", False):
                    break
            body = b"".join(m.get("body", b"") for m in chunks)
            bad = b"\x00" in body or b"\\u0000" in body.lower()
            replay = iter(chunks)

            async def receive_again():
                try:
                    return next(replay)
                except StopIteration:
                    return await original_receive()

            receive = receive_again
        if bad:
            response = JSONResponse(
                status_code=422, content={"detail": "Null characters are not allowed."}
            )
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


def register_exception_handlers(app: FastAPI) -> None:
    app.add_middleware(RejectNullBytesMiddleware)

    @app.exception_handler(SmartHireError)
    async def _handle(_: Request, exc: SmartHireError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
