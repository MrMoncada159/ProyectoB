"""FastAPI web composition wrapping backend.api.create_app with static UI and strict CSP."""

from collections.abc import Awaitable, Callable
import mimetypes
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from backend.api import AppContainer, create_app
from backend.web.runtime import build_runtime_container

DEFAULT_FRONTEND_DIR: Path = Path(__file__).resolve().parents[2] / "frontend"
CSP_HEADER: str = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' blob: data:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "frame-ancestors 'none'; "
    "base-uri 'self'"
)


def create_web_app(
    container: AppContainer | None = None,
    *,
    frontend_dir: Path | None = None,
) -> FastAPI:
    """Create FastAPI web application serving /api/v1 plus offline static frontend assets."""
    mimetypes.add_type("text/javascript", ".mjs", strict=False)
    active_container = build_runtime_container() if container is None else container
    static_dir = (
        DEFAULT_FRONTEND_DIR if frontend_dir is None else frontend_dir
    ).resolve()
    index_path = static_dir / "index.html"

    app = create_app(active_container)

    @app.middleware("http")
    async def _security_headers_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = CSP_HEADER
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        if active_container.env_settings.mock_mode and (
            request.url.path == "/" or request.url.path.startswith("/assets")
        ):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/", include_in_schema=False)
    def serve_index() -> FileResponse:
        return FileResponse(index_path, media_type="text/html")

    app.mount("/assets", StaticFiles(directory=str(static_dir)), name="assets")
    return app


__all__ = [
    "CSP_HEADER",
    "DEFAULT_FRONTEND_DIR",
    "create_web_app",
]
