"""Opt-in safe telemetry: fixed route templates, status and trace IDs only."""
import json
import logging
import os
import time
from functools import lru_cache
from contextlib import contextmanager, nullcontext
from opentelemetry import trace
from opentelemetry.trace import SpanKind, Status, StatusCode
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter

SERVICES={"ams-control","ams-gateway","ams-customer","ams-villa","ams-worker"}

@lru_cache(maxsize=1)
def setup():
    service=os.getenv("AMS_SERVICE_NAME","ams-control")
    if service not in SERVICES:
        service="ams-control"
    resource=Resource.create({"service.name":service})
    tracer=None
    logger=None
    endpoint=os.getenv("AMS_TRACE_ENDPOINT","")
    if endpoint:
        provider=TracerProvider(resource=resource)
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint,timeout=3),
            max_queue_size=512,max_export_batch_size=64,schedule_delay_millis=1000))
        tracer=provider.get_tracer("ams.safe")
    endpoint=os.getenv("AMS_LOG_ENDPOINT","")
    if endpoint:
        logs=LoggerProvider(resource=resource)
        logs.add_log_record_processor(BatchLogRecordProcessor(OTLPLogExporter(endpoint=endpoint,timeout=3),
            max_queue_size=512,max_export_batch_size=64,schedule_delay_millis=1000))
        logger=logging.Logger("ams.safe",level=logging.INFO)
        logger.propagate=False
        logger.addHandler(LoggingHandler(level=logging.INFO,logger_provider=logs))
    return tracer,logger

def span(name,kind=SpanKind.INTERNAL,context=None):
    tracer,_=setup()
    if tracer is None:
        return nullcontext(trace.INVALID_SPAN)
    return tracer.start_as_current_span(name,kind=kind,context=context,
        record_exception=False,set_status_on_exception=False)

def trace_headers():
    carrier={}
    TraceContextTextMapPropagator().inject(carrier)
    return {"traceparent":carrier["traceparent"]} if "traceparent" in carrier else {}

def safe_event(event,**fields):
    _,logger=setup()
    if logger:
        logger.info(json.dumps({"event":event,**fields},separators=(",",":")))

class TraceHTTP:
    def __init__(self,app,accept_parent=False):
        self.app=app
        self.accept_parent=accept_parent

    async def __call__(self,scope,receive,send):
        if scope["type"]!="http" or scope["path"]=="/metrics":
            return await self.app(scope,receive,send)
        start=time.monotonic()
        status=500
        method=scope["method"] if scope["method"] in {"GET","POST","PUT","PATCH","DELETE","HEAD","OPTIONS"} else "OTHER"
        parent=None
        if self.accept_parent:
            values=[v for k,v in scope.get("headers",[]) if k==b"traceparent"]
            if len(values)==1 and len(values[0])<=128:
                parent=TraceContextTextMapPropagator().extract({"traceparent":values[0].decode("ascii",errors="ignore")})
        with span("http.request",SpanKind.SERVER,context=parent) as active:
            trace_id=format(active.get_span_context().trace_id,"032x") if active.get_span_context().is_valid else None
            async def wrapped(message):
                nonlocal status
                if message["type"]=="http.response.start":
                    status=message["status"]
                    if trace_id:
                        message={**message,"headers":[*message.get("headers",[]),(b"x-ams-trace-id",trace_id.encode())]}
                await send(message)
            try:
                await self.app(scope,receive,wrapped)
            finally:
                route=getattr(scope.get("route"),"path","unmatched")
                active.update_name(method+" "+route)
                active.set_attribute("http.request.method",method)
                active.set_attribute("http.route",route)
                active.set_attribute("http.response.status_code",status)
                if status>=500:
                    active.set_status(Status(StatusCode.ERROR))
                safe_event("http.completed",method=method,route=route,status=status,
                           duration_ms=round((time.monotonic()-start)*1000),trace_id=trace_id)
