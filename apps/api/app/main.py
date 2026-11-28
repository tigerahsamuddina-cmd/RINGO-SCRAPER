from __future__ import annotations

from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app.api.routes import assistant, auth, autopilot, campaigns, crm, dashboard, imports, outreach, signals, system, apify_execution
from app.core.config import settings
from app.db.session import Base, engine, SessionLocal
from app.db.migrations import run_migrations
from app.models import (  # noqa: F401 - registers database models
    Campaign, DiscoveryJob, Lead, User, UserSession, Invitation,
    GetProspectSearchCache, WebsiteEnrichmentCache, CampaignApifyActor,
    CampaignApifyExecutionPolicy, CampaignApifyRunRequest,
    CampaignApifySpendLedger, CampaignApifyDatasetItem, ApifyWorkerHeartbeat,
    PublicCompanyDataCache, EmailFinderLookup, CrmLink,
)
from sqlalchemy import select
from datetime import datetime, timezone


def recover_interrupted_discovery_jobs(db) -> None:
    """Finalize jobs that cannot survive an API process restart."""
    stale_jobs = db.scalars(
        select(DiscoveryJob).where(
            DiscoveryJob.status.in_(["queued", "running", "cancelling"])
        )
    ).all()
    for job in stale_jobs:
        if job.status == "cancelling":
            # Cancellation was explicitly requested; preserve the saved leads
            # and finish the cancellation instead of leaving the UI stuck.
            job.status = "cancelled"
            job.error_message = None
        else:
            job.status = "failed"
            job.error_message = (
                "The local API restarted before this job completed. Start a new run."
            )
        job.finished_at = datetime.now(timezone.utc)
    db.commit()


@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(bind=engine)
    run_migrations(engine)
    # A process restart cannot safely resume in-process background jobs.
    with SessionLocal() as db:
        recover_interrupted_discovery_jobs(db)
    from app.services.outreach import start_worker, stop_worker

    start_worker()
    from app.services.apify_execution import start_embedded_worker, stop_embedded_worker

    start_embedded_worker()
    yield
    stop_embedded_worker()
    stop_worker()


app = FastAPI(title=settings.app_name, version=settings.app_version, lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-CSRF-Token"],
)
app.include_router(system.router, prefix="/api")
app.include_router(auth.router, prefix="/api")
app.include_router(dashboard.router, prefix="/api")
app.include_router(campaigns.router, prefix="/api")
app.include_router(apify_execution.router, prefix="/api")
app.include_router(assistant.router, prefix="/api")
app.include_router(signals.router, prefix="/api")
app.include_router(imports.router, prefix="/api")
app.include_router(outreach.router, prefix="/api")
app.include_router(crm.router, prefix="/api")
app.include_router(autopilot.router, prefix="/api")


@app.get("/")
def root():
    return {"name": settings.app_name, "docs": "/docs", "health": "/api/health"}
