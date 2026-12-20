import secrets
from typing import Optional

from contextlib import asynccontextmanager
from fastapi import FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware

from app.api import api_router
from app.core.config import settings
from app.core.logging import get_logger, setup_logging
from app.core.observability import RequestObservabilityMiddleware, metrics_response

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging(settings.LOG_LEVEL)
    logger.info("whipstitch_app_starting", environment=settings.ENVIRONMENT)
    yield
    logger.info("whipstitch_app_shutting_down")


app = FastAPI(
    title="Whipstitch — AI Lead Engine",
    description="Durable lead orchestration, enrichment, scoring, and CRM sync engine.",
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url="/redoc",
)

# Auth is Bearer-token in a header, not cookies, so credentials aren't needed and
# a wildcard origin is safe. When CORS_ORIGINS is set (split frontend/API hosting)
# lock the API down to exactly those origins.
_cors_origins = [o.strip() for o in settings.CORS_ORIGINS.split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins or ["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(RequestObservabilityMiddleware)


@app.get("/metrics", include_in_schema=False)
async def metrics(x_api_key: Optional[str] = Header(None, alias="X-API-Key")):
    if not x_api_key or not secrets.compare_digest(x_api_key, settings.API_KEY):
        raise HTTPException(status_code=404)
    return metrics_response()

import os
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

app.include_router(api_router)

# Mount static frontend assets from dist if available, else frontend/
dist_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "frontend", "dist")
frontend_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "frontend")

if os.path.exists(os.path.join(dist_path, "assets")):
    app.mount("/assets", StaticFiles(directory=os.path.join(dist_path, "assets")), name="assets")



@app.get("/dashboard", include_in_schema=False)
@app.get("/", include_in_schema=False)
async def serve_react_app():
    dist_index = os.path.join(dist_path, "index.html")
    if os.path.exists(dist_index):
        return FileResponse(dist_index)
    
    src_index = os.path.join(frontend_path, "index.html")
    if os.path.exists(src_index):
        return FileResponse(src_index)

    return {
        "name": "Whipstitch API Engine",
        "status": "running",
        "dashboard": "/dashboard",
        "docs": "/docs",
    }


@app.get("/api/info", include_in_schema=False)
async def api_info():
    return {
        "name": "Whipstitch API Engine",
        "status": "running",
        "dashboard": "/dashboard",
        "docs": "/docs",
    }




