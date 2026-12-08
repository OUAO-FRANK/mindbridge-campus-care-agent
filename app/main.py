from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.api.routes import router
from app.core.bootstrap import create_schema, seed_data
from app.core.config import get_settings
from app.core.database import SessionLocal
from app.services.tool_queue import ToolQueueWorker


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    settings.validate_runtime()
    create_schema()
    with SessionLocal() as db:
        seed_data(db)

    worker = ToolQueueWorker(settings)
    try:
        worker.start()
        app.state.tool_queue_worker = worker
        yield
    finally:
        worker.stop()


def create_app() -> FastAPI:
    app = FastAPI(title="MindBridge Campus Care", version="0.2.0", lifespan=lifespan)

    @app.middleware("http")
    async def no_cache_frontend_assets(request, call_next):
        response = await call_next(request)
        path = request.url.path
        if path == "/" or path.endswith((".html", ".js", ".css")):
            response.headers["Cache-Control"] = "no-store"
        return response

    app.include_router(router)
    static_dir = Path(__file__).resolve().parent / "static"
    app.mount("/", StaticFiles(directory=static_dir, html=True), name="static")
    return app


app = create_app()
