"""SpectraLog AI - FastAPI backend (Elasticsearch for logs/alerts, MongoDB for cases/custody/audit/users)."""

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from . import __version__
from .config import get_settings
from .routers import alerts, auth, cases, copilot, correlation, dashboard, ingest, intel, logs, system, xai
from .services.auth import check_auth_settings, ensure_default_users
from .services.ml import get_engine
from .services.pipeline import ensure_model
from .services.seeding import seed
from .storage import get_repository

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("elastic_transport").setLevel(logging.WARNING)
log = logging.getLogger("spectralog")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings = get_settings()
    repo = get_repository()
    log.info("Connecting to Elasticsearch (%s) and MongoDB (%s)...", settings.elasticsearch_url,
             settings.mongodb_uri.split("@")[-1])
    repo.connect(settings.elasticsearch_wait_seconds)  # raises -> server does not start without the datastores
    ensure_default_users()
    check_auth_settings()
    get_engine().load()
    if settings.seed_demo_data:
        result = seed(repo, settings.seed_log_count, settings.seed_days)
        log.info("Demo data: %s", result)
    ensure_model(repo)
    yield
    repo.close()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title=settings.app_name, version=__version__, lifespan=lifespan,
                  description="AI-powered digital forensic SIEM: ingestion, chain of custody, ML anomaly "
                              "detection, XAI, LLM copilot and reporting.")
    app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_credentials=True,
                       allow_methods=["*"], allow_headers=["*"])
    for module in (logs, alerts, dashboard, correlation, xai, cases, intel, ingest, auth, copilot, system):
        app.include_router(module.router, prefix=settings.api_prefix)

    @app.get("/", include_in_schema=False)
    def root() -> dict[str, str]:
        return {"name": settings.app_name, "version": __version__, "docs": "/docs",
                "health": f"{settings.api_prefix}/health"}

    @app.get("/health", include_in_schema=False)
    def health() -> dict[str, str]:
        return get_repository().health()

    return app


app = create_app()
