"""FastAPI application factory wired exclusively through AppContainer."""

from fastapi import FastAPI

from backend.api.dependencies import AppContainer
from backend.api.error_handlers import register_error_handlers
from backend.api.routes import router


def create_app(container: AppContainer) -> FastAPI:
    """Construct a FastAPI app with sanitized handlers and injected dependencies."""
    app = FastAPI(
        title="Basketball Value Engine API",
        version=container.api_version,
    )
    app.state.container = container
    register_error_handlers(app, container.redactor)
    app.include_router(router)
    return app


__all__ = ["create_app"]
