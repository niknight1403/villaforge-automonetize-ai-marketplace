"""Bounded-cardinality HTTP telemetry; never label tenant, token, or raw path."""
import os
import secrets
import time
from fastapi import APIRouter, Header, HTTPException, Response
from prometheus_client import CollectorRegistry, Counter, Histogram, generate_latest, CONTENT_TYPE_LATEST

registry=CollectorRegistry()
requests=Counter("ams_http_requests","Completed HTTP requests",["method","route","status_class"],registry=registry)
latency=Histogram("ams_http_request_duration_seconds","HTTP request duration",["method","route"],
                  buckets=(.005,.01,.025,.05,.1,.25,.5,1,2.5,5,10,30,120),registry=registry)
router=APIRouter()

class Observe:
    def __init__(self,app):
        self.app=app
    async def __call__(self,scope,receive,send):
        if scope["type"]!="http" or scope["path"]=="/metrics":
            return await self.app(scope,receive,send)
        start=time.monotonic()
        status=500
        async def wrapped(message):
            nonlocal status
            if message["type"]=="http.response.start":
                status=message["status"]
            await send(message)
        try:
            await self.app(scope,receive,wrapped)
        finally:
            route=getattr(scope.get("route"),"path","unmatched")
            method=scope["method"] if scope["method"] in {"GET","POST","PUT","PATCH","DELETE","HEAD","OPTIONS"} else "OTHER"
            requests.labels(method,route,str(status//100)+"xx").inc()
            latency.labels(method,route).observe(time.monotonic()-start)

@router.get("/metrics",include_in_schema=False)
def metrics(authorization:str|None=Header(default=None)):
    token=os.getenv("METRICS_TOKEN","")
    if len(token)<32:
        raise HTTPException(503,"Metrics not configured")
    if not authorization or not secrets.compare_digest(authorization,"Bearer "+token):
        raise HTTPException(401,"Unauthorized")
    return Response(generate_latest(registry),media_type=CONTENT_TYPE_LATEST,
                    headers={"Cache-Control":"no-store"})
