"""Minimal external inference surface with separate restricted database access."""
import uuid
from fastapi import FastAPI, Header
from gateway import Input, execute_generate
from gateway_db import gateway_db
from observability import TraceHTTP

app=FastAPI(title="AutoMonetize Inference",docs_url=None,redoc_url=None,openapi_url=None)
app.add_middleware(TraceHTTP)

@app.post("/gateway/villas/{job_id}/generate")
def generate(job_id:uuid.UUID,body:Input,authorization:str|None=Header(default=None)):
    return execute_generate(job_id,body,authorization,connection=gateway_db,restricted=True)

@app.get("/health")
def health():
    with gateway_db() as conn:
        conn.execute("SELECT 1 FROM billing_usage LIMIT 1")
    return {"status":"ok"}
