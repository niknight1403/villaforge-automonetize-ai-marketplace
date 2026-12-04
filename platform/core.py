"""Durable, deterministic blueprint orchestration. No generated arbitrary code execution."""
import os
import secrets
import uuid
from pathlib import Path
from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row
from fastapi import FastAPI, Header, HTTPException, Response
from pydantic import BaseModel, Field

app = FastAPI(title="AutoMonetizeSuite control API", version="0.1.0")
PUBLIC = "id,tenant,name,objective,state,git_sha,attempts,error_code,created_at,updated_at"


@contextmanager
def db():
    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row,
                         connect_timeout=5) as conn:
        yield conn


def initialize():
    with db() as conn:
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
        return conn.execute("SELECT seq,state,occurred_at FROM villa_events WHERE job_id=%s ORDER BY seq",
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
