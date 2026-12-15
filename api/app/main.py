"""FastAPI application factory for Inventory System v3."""

from __future__ import annotations

from contextlib import asynccontextmanager
import asyncio
import logging

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

from app.auth import LoginRateLimiter
from app.config import Settings
from app.database import create_db_engine, create_session_factory
from app.errors import DomainError
from app.routers.ai import router as ai_router
from app.routers.ai_outbound import router as ai_outbound_router
from app.routers.auth import router as auth_router
from app.routers.categories import router as categories_router
from app.routers.customers import router as customers_router
from app.routers.dashboard import router as dashboard_router
from app.routers.data_transfer import router as data_transfer_router
from app.routers.images import router as images_router
from app.routers.inventory_movements import router as inventory_movements_router
from app.routers.products import router as products_router
from app.routers.warehouses import router as warehouses_router
from app.services.ai_assistant import ConfirmedActionStore
from app.services.ai_outbound import VisualOutboundService
from app.services.ai_vectors import VectorIndexManager
from app.services.backup import run_scheduled_maintenance_once

logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved_settings = settings or Settings.from_env()
    for directory in (
        resolved_settings.data_dir,
        resolved_settings.uploads_dir,
        resolved_settings.product_images_dir,
        resolved_settings.backups_dir,
        resolved_settings.ai_outbound_work_dir,
    ):
        directory.mkdir(parents=True, exist_ok=True)

    engine = create_db_engine(resolved_settings.database_url)
    session_factory = create_session_factory(engine)
    rate_limiter = LoginRateLimiter(
        max_attempts=resolved_settings.login_rate_limit_max,
        window_seconds=resolved_settings.login_rate_limit_window_seconds,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        maintenance_task: asyncio.Task[None] | None = None
        if resolved_settings.backup_enabled:

            async def _maintenance_loop() -> None:
                while True:
                    try:
                        await asyncio.to_thread(
                            run_scheduled_maintenance_once,
                            resolved_settings,
                            session_factory,
                        )
                    except Exception:
                        logger.exception("Scheduled backup maintenance iteration failed")
                    await asyncio.sleep(60)

            maintenance_task = asyncio.create_task(_maintenance_loop())
        try:
            yield
        finally:
            if maintenance_task is not None:
                maintenance_task.cancel()
                await asyncio.gather(maintenance_task, return_exceptions=True)
            engine.dispose()

    application = FastAPI(title="Inventory System v3 API", version="3.0.0", lifespan=lifespan)
    application.state.settings = resolved_settings
    application.state.engine = engine
    application.state.session_factory = session_factory
    application.state.login_rate_limiter = rate_limiter
    application.state.ai_confirmed_actions = ConfirmedActionStore()
    application.state.ai_http_transport = None
    vector_manager = VectorIndexManager(resolved_settings)
    application.state.ai_vector_manager = vector_manager
    application.state.ai_outbound_service = VisualOutboundService(
        resolved_settings,
        vector_manager=vector_manager,
    )

    if resolved_settings.cors_origins:
        application.add_middleware(
            CORSMiddleware,
            allow_origins=list(resolved_settings.cors_origins),
            allow_credentials=True,
            allow_methods=["GET", "POST", "PATCH", "DELETE"],
            allow_headers=["Content-Type"],
        )

    @application.exception_handler(DomainError)
    async def _domain_error_handler(_request: Request, exc: DomainError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    @application.get("/api/health", tags=["health"])
    def health() -> dict[str, str]:
        return {"status": "ok"}

    application.include_router(auth_router)
    application.include_router(dashboard_router)
    application.include_router(warehouses_router)
    application.include_router(categories_router)
    application.include_router(customers_router)
    application.include_router(images_router)
    application.include_router(products_router)
    application.include_router(inventory_movements_router)
    application.include_router(data_transfer_router)
    application.include_router(ai_router)
    application.include_router(ai_outbound_router)

    static_dir = resolved_settings.static_dir
    if static_dir is not None and (static_dir / "index.html").is_file():
        static_root = static_dir.resolve()
        index_html = static_root / "index.html"

        @application.get("/{full_path:path}", include_in_schema=False)
        def serve_spa(full_path: str) -> FileResponse:
            if full_path == "api" or full_path.startswith("api/"):
                raise HTTPException(status_code=404, detail="Not Found")
            relative = full_path.lstrip("/")
            if relative:
                candidate = (static_root / relative).resolve()
                if candidate.is_relative_to(static_root) and candidate.is_file():
                    headers = (
                        {"Cache-Control": "public, max-age=31536000, immutable"}
                        if relative.startswith("assets/")
                        else None
                    )
                    return FileResponse(candidate, headers=headers)
            return FileResponse(index_html, headers={"Cache-Control": "no-cache"})

    return application


app = create_app()
