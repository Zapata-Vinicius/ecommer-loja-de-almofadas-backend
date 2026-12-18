from urllib.parse import urlsplit

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.config import settings


MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
DEVELOPMENT_ORIGINS = (
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    "http://localhost:3001",
    "http://127.0.0.1:3001",
)


def allowed_origins() -> list[str]:
    origins = settings.cors_origins.copy()
    if not settings.is_production:
        origins.extend(DEVELOPMENT_ORIGINS)
    return origins


def _origin(value: str, *, allow_path: bool = False) -> tuple[str, str, int] | None:
    if not value or any(char.isspace() or ord(char) < 32 for char in value):
        return None
    try:
        url = urlsplit(value)
        if url.scheme not in {"http", "https"} or not url.hostname or url.username is not None:
            return None
        if not allow_path and (url.path.rstrip("/") or "?" in value or "#" in value):
            return None
        port = url.port
        return url.scheme, url.hostname, port if port is not None else (443 if url.scheme == "https" else 80)
    except ValueError:
        return None


def trusted_request_origin(request: Request) -> str | None:
    origins = request.headers.getlist("origin")
    origin = _origin(origins[0]) if len(origins) == 1 else None
    if origin is None:
        return None
    for configured in allowed_origins():
        if _origin(configured) == origin:
            return configured.rstrip("/")
    return None


def _origin_error(request: Request) -> str | None:
    trusted = {origin for value in allowed_origins() if (origin := _origin(value))}
    server_origin = _origin(f"{request.url.scheme}://{request.url.netloc}")
    origin_headers = request.headers.getlist("origin")
    referers = request.headers.getlist("referer")
    cross_site = request.headers.get("sec-fetch-site", "").strip().lower() == "cross-site"

    if origin_headers:
        origin = _origin(origin_headers[0]) if len(origin_headers) == 1 else None
        if origin is not None and (origin in trusted or (not cross_site and origin == server_origin)):
            return None
        return "csrf_origin_not_allowed"
    if cross_site:
        return "csrf_origin_not_allowed" if referers else "csrf_origin_required"
    if referers:
        origin = _origin(referers[0], allow_path=True) if len(referers) == 1 else None
        if origin is not None and (origin in trusted or origin == server_origin):
            return None
        return "csrf_origin_not_allowed"
    if settings.cookie_samesite == "none" or settings.environment_name != "development":
        return "csrf_origin_required"
    return None


class CSRFMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["method"] in MUTATING_METHODS:
            request = Request(scope)
            if settings.cookie_name in request.cookies and (code := _origin_error(request)):
                response = JSONResponse(status_code=403, content={"detail": {"code": code}})
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)
