"""Minimal external inference surface; operator and billing administration stay private."""
from fastapi import FastAPI
from gateway import public_router

app=FastAPI(title="AutoMonetize Inference",docs_url=None,redoc_url=None,openapi_url=None)
app.include_router(public_router)
from observability import TraceHTTP
app.add_middleware(TraceHTTP)

@app.get("/health")
def health():
    from billing import database
    with database() as conn:
        conn.execute("SELECT 1 FROM billing_usage LIMIT 1")
    return {"status":"ok"}
