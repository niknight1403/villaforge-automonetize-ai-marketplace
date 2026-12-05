"""Durable, deterministic blueprint orchestration. No generated arbitrary code execution."""
import os
import secrets
import uuid
from datetime import datetime
from pathlib import Path
from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row
from fastapi import FastAPI, Header, HTTPException, Response
from pydantic import BaseModel, Field
from psycopg.types.json import Jsonb
from growth import PricingObservation, recommend

PLATFORM_VERSION = Path(__file__).with_name("VERSION").read_text().strip()
app = FastAPI(title="AutoMonetizeSuite control API", version=PLATFORM_VERSION)
from billing import router as billing_router
app.include_router(billing_router)
from gateway import router as gateway_router, public_router
app.include_router(gateway_router)
app.include_router(public_router)
from payg import router as payg_router
app.include_router(payg_router)
from control_center import router as control_router
app.include_router(control_router)
from telemetry import Observe, router as metrics_router
app.include_router(metrics_router)
app.add_middleware(Observe)
from observability import TraceHTTP
app.add_middleware(TraceHTTP)
from identity import router as identity_router
app.include_router(identity_router)
PUBLIC = "id,tenant,name,objective,state,git_sha,attempts,error_code,created_at,updated_at"


@contextmanager
def db():
    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row,
                         connect_timeout=5) as conn:
        yield conn


def initialize():
    with db() as conn:
        # Serialize schema changes across independently started migration jobs.
        conn.execute("SET LOCAL lock_timeout = '10s'")
        conn.execute("SET LOCAL statement_timeout = '90s'")
        conn.execute("SELECT pg_advisory_xact_lock(427681901)")
        conn.execute(Path(__file__).with_name("schema.sql").read_text())


def authorize(token: str | None):
    expected = os.environ.get("CONTROL_TOKEN")
    if not expected or len(expected) < 32:
        raise HTTPException(503, "Control authentication not configured")
    if not token or not secrets.compare_digest(token, "Bearer " + expected):
        raise HTTPException(401, "Unauthorized")


class VillaRequest(BaseModel):
    tenant: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,62}$")
    name: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,62}$")
    objective: str = Field(min_length=1, max_length=4000)


@app.get("/live")
async def live():
    return {"status":"ok"}


@app.get("/health")
def health():
    with db() as conn:
        conn.execute("SELECT 1 FROM villa_jobs LIMIT 1")
    return {"status": "ok"}


@app.post("/villas", status_code=202)
def create(body: VillaRequest, authorization: str | None = Header(default=None)):
    authorize(authorization)
    with db() as conn:
        row = conn.execute(
            "INSERT INTO villa_jobs(id,tenant,name,objective,state) VALUES (%s,%s,%s,%s,'queued') "
            "ON CONFLICT(tenant,name) DO NOTHING RETURNING " + PUBLIC,
            (uuid.uuid4(), body.tenant, body.name, body.objective)
        ).fetchone()
        if row is None:
            row = conn.execute("SELECT " + PUBLIC + " FROM villa_jobs WHERE tenant=%s AND name=%s",
                               (body.tenant, body.name)).fetchone()
            if row["objective"] != body.objective:
                raise HTTPException(409, "Name already used for a different objective")
        else:
            conn.execute("INSERT INTO villa_events(job_id,state) VALUES (%s,'queued')", (row["id"],))
        return row


@app.get("/villas/{job_id}")
def status(job_id: uuid.UUID, authorization: str | None = Header(default=None)):
    authorize(authorization)
    with db() as conn:
        row = conn.execute("SELECT " + PUBLIC + " FROM villa_jobs WHERE id=%s", (job_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Villa not found")
        return row


@app.get("/villas/{job_id}/events")
def events(job_id: uuid.UUID, authorization: str | None = Header(default=None)):
    authorize(authorization)
    with db() as conn:
        if not conn.execute("SELECT 1 FROM villa_jobs WHERE id=%s", (job_id,)).fetchone():
            raise HTTPException(404, "Villa not found")
        return conn.execute("SELECT seq,state,occurred_at,agent_role FROM villa_events WHERE job_id=%s ORDER BY seq",
                            (job_id,)).fetchall()


@app.get("/villas/{job_id}/artifact")
def artifact(job_id: uuid.UUID, authorization: str | None = Header(default=None)):
    authorize(authorization)
    with db() as conn:
        row = conn.execute("SELECT state,git_bundle FROM villa_jobs WHERE id=%s", (job_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Villa not found")
        if row["state"] != "verified" or not row["git_bundle"]:
            raise HTTPException(409, "Artifact not verified")
        return Response(bytes(row["git_bundle"]), media_type="application/octet-stream",
                        headers={"Content-Disposition": 'attachment; filename="villa.bundle"'})


class ScheduleRequest(BaseModel):
    tenant: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,62}$")
    objective: str = Field(min_length=1, max_length=4000)
    interval_seconds: int = Field(ge=60, le=2592000)
    runs: int = Field(ge=1, le=100)
    start_at: datetime

@app.post("/schedules", status_code=201)
def create_schedule(body: ScheduleRequest, authorization: str | None = Header(default=None)):
    authorize(authorization)
    if body.start_at.utcoffset() is None:
        raise HTTPException(422, "start_at must include timezone")
    with db() as conn:
        return conn.execute(
            "INSERT INTO villa_schedules(id,tenant,objective,interval_seconds,remaining,next_run) "
            "VALUES (%s,%s,%s,%s,%s,%s) RETURNING *",
            (uuid.uuid4(),body.tenant,body.objective,body.interval_seconds,body.runs,body.start_at)).fetchone()

@app.get("/schedules/{schedule_id}")
def get_schedule(schedule_id: uuid.UUID, authorization: str | None = Header(default=None)):
    authorize(authorization)
    with db() as conn:
        result = conn.execute("SELECT * FROM villa_schedules WHERE id=%s",(schedule_id,)).fetchone()
        if not result:
            raise HTTPException(404,"Schedule not found")
        return result

@app.delete("/schedules/{schedule_id}", status_code=204)
def stop_schedule(schedule_id: uuid.UUID, authorization: str | None = Header(default=None)):
    authorize(authorization)
    with db() as conn:
        if not conn.execute("UPDATE villa_schedules SET remaining=0 WHERE id=%s RETURNING id",
                            (schedule_id,)).fetchone():
            raise HTTPException(404,"Schedule not found")
    return Response(status_code=204)


@app.post("/villas/{job_id}/pricing-proposals", status_code=201)
def create_pricing_proposal(job_id: uuid.UUID, body: PricingObservation,
                            authorization: str | None = Header(default=None)):
    authorize(authorization)
    if body.period_end > datetime.now(body.period_end.tzinfo):
        raise HTTPException(422,"Observation interval must be historical")
    observation = body.model_dump(mode="json")
    with db() as conn:
        job = conn.execute("SELECT state FROM villa_jobs WHERE id=%s FOR UPDATE",(job_id,)).fetchone()
        if not job:
            raise HTTPException(404,"Villa not found")
        if job["state"]!="verified":
            raise HTTPException(409,"Villa not verified")
        row = conn.execute("SELECT * FROM villa_pricing_proposals WHERE job_id=%s AND observation_id=%s",
                           (job_id,body.observation_id)).fetchone()
        if row:
            if row["observation"] != observation:
                raise HTTPException(409,"Observation ID already used")
            return row
        row = conn.execute("INSERT INTO villa_pricing_proposals(job_id,observation_id,observation,proposal) "
                           "VALUES (%s,%s,%s,%s) RETURNING *",
                           (job_id,body.observation_id,Jsonb(observation),Jsonb(recommend(body)))).fetchone()
        conn.execute("INSERT INTO villa_events(job_id,state,agent_role) VALUES (%s,'verified','growth-pricing')",(job_id,))
        return row

@app.get("/villas/{job_id}/pricing-proposals")
def list_pricing_proposals(job_id: uuid.UUID, authorization: str | None = Header(default=None)):
    authorize(authorization)
    with db() as conn:
        if not conn.execute("SELECT 1 FROM villa_jobs WHERE id=%s",(job_id,)).fetchone():
            raise HTTPException(404,"Villa not found")
        return conn.execute("SELECT * FROM villa_pricing_proposals WHERE job_id=%s "
                            "ORDER BY created_at DESC,observation_id LIMIT 100",(job_id,)).fetchall()
