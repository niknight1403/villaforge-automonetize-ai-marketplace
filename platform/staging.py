"""Restricted, on-demand staging API for a single free web service.

No background polling, arbitrary code execution, paid provider or billing surface.
The operator explicitly advances a durable job one bounded stage at a time.
"""
import os
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException
from core import authorize, create, status, events, artifact, health, live
from worker import step


@asynccontextmanager
async def lifespan(app):
    if os.getenv("AMS_RENDER_STAGING") != "1":
        raise RuntimeError("Explicit staging opt-in required")
    if len(os.getenv("CONTROL_TOKEN", "")) < 32 or not os.getenv("DATABASE_URL"):
        raise RuntimeError("Staging credentials not configured")
    if os.getenv("SWARM_PLANNER_MODE", "blueprint") != "blueprint":
        raise RuntimeError("Only deterministic blueprint planning is enabled in staging")
    if any(os.getenv(key) for key in ("STRIPE_SECRET_KEY", "APPROVED_LLM_KEY")):
        raise RuntimeError("External provider credentials must not be present in staging")
    if any(os.getenv(key) == "1" for key in
           ("BILLING_TEST_ENABLED", "GATEWAY_ENABLED", "GATEWAY_TEST_ENTITLEMENTS", "GATEWAY_TEST_PAYG")):
        raise RuntimeError("Billing and inference gateway must remain disabled in staging")
    yield


app = FastAPI(title="AutoMonetizeSuite isolated staging", docs_url=None,
              redoc_url=None, openapi_url=None, lifespan=lifespan)
app.add_api_route("/live", live, methods=["GET"])

app.add_api_route("/villas", create, methods=["POST"], status_code=202)
app.add_api_route("/villas/{job_id}", status, methods=["GET"])
app.add_api_route("/villas/{job_id}/events", events, methods=["GET"])
app.add_api_route("/villas/{job_id}/artifact", artifact, methods=["GET"])


@app.get("/health")
def authenticated_health(authorization: str | None = Header(default=None)):
    authorize(authorization)
    return health()


@app.post("/villas/{job_id}/advance")
def advance(job_id: uuid.UUID, authorization: str | None = Header(default=None)):
    authorize(authorization)
    if os.getenv("AMS_RENDER_STAGING") != "1" or os.getenv("SWARM_PLANNER_MODE", "blueprint") != "blueprint":
        raise HTTPException(503, "Staging mode unavailable")
    before = status(job_id, authorization)
    worked = step(job_id) if before["state"] not in ("verified", "failed") else False
    after = status(job_id, authorization)
    return {"job_id": str(job_id), "advanced": worked, "state": after["state"]}
