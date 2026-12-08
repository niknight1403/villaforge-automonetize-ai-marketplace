"""Operator-only dashboard snapshot; no fabricated income or profit."""
from datetime import date, datetime, timezone
from uuid import UUID
from typing import Literal
from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel, Field
from pathlib import Path
from billing import database, operator
from revenue import aggregate
from hunter_capabilities import capability_status

router=APIRouter(prefix="/control")

class Cost(BaseModel):
    id: UUID
    incurred_on: date
    category: Literal["compute","model","storage","network","payment_fee","other"]
    amount_cents: int=Field(ge=0,le=10**12)
    source_reference: str=Field(min_length=1,max_length=200)

@router.post("/costs",status_code=201)
def record_cost(body:Cost,authorization:str|None=Header(default=None)):
    operator(authorization)
    if body.incurred_on>datetime.now(timezone.utc).date():
        raise HTTPException(422,"Cost date must not be in the future")
    with database() as conn:
        row=conn.execute("INSERT INTO operating_cost_entries(id,incurred_on,category,amount_cents,source_reference) VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING *",
                         (body.id,body.incurred_on,body.category,body.amount_cents,body.source_reference)).fetchone()
        if row is None:
            row=conn.execute("SELECT * FROM operating_cost_entries WHERE id=%s",(body.id,)).fetchone()
            if row is None or any(row[k]!=v for k,v in body.model_dump().items()):
                raise HTTPException(409,"Cost entry already exists with different identity or values")
        return row

@router.get("/hunter/capabilities")
def hunter_catalog(authorization:str|None=Header(default=None)):
    operator(authorization)
    return capability_status()

@router.get("/snapshot")
def snapshot(authorization:str|None=Header(default=None)):
    operator(authorization)
    with database() as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        villas=conn.execute("SELECT state,count(*) AS total FROM villa_jobs GROUP BY state ORDER BY state").fetchall()
        usage=conn.execute("SELECT count(*) FILTER(WHERE source='inference') AS attempts, count(*) FILTER(WHERE source='inference' AND outcome='succeeded') AS succeeded, count(*) FILTER(WHERE source='inference' AND outcome='failed') AS failed, count(*) FILTER(WHERE source='inference' AND outcome='reserved') AS pending, COALESCE(sum(units),0) AS units, COALESCE(sum(credit_units),0) AS prepaid_units FROM billing_usage WHERE created_at>=date_trunc('month',now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'").fetchone()
        accounts=conn.execute("SELECT count(*) AS total,count(*) FILTER(WHERE credits_frozen) AS frozen,count(*) FILTER(WHERE status='past_due') AS past_due FROM billing_accounts").fetchone()
        recurring=aggregate(conn.execute("SELECT * FROM billing_accounts WHERE stripe_subscription IS NOT NULL").fetchall())
        costs=conn.execute("SELECT category,count(*) AS entries,sum(amount_cents) AS cents FROM operating_cost_entries WHERE incurred_on>=date_trunc('month',now() AT TIME ZONE 'UTC')::date GROUP BY category ORDER BY category").fetchall()
        total=sum(int(r["cents"]) for r in costs) if costs else None
        payments=conn.execute("SELECT count(*) FILTER(WHERE state='review') AS review_orders,COALESCE(sum(amount_cents) FILTER(WHERE state='credited' AND credited_at>=date_trunc('month',now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'),0) AS test_credited_cents FROM billing_credit_orders").fetchone()
        alerts=[]
        if recurring["excluded_active_subscriptions"]:
            alerts.append({"code":"REVENUE_COVERAGE","count":recurring["excluded_active_subscriptions"]})
        if accounts["frozen"]:
            alerts.append({"code":"CREDITS_FROZEN","count":accounts["frozen"]})
        if accounts["past_due"]:
            alerts.append({"code":"SUBSCRIPTION_PAST_DUE","count":accounts["past_due"]})
        if payments["review_orders"]:
            alerts.append({"code":"PAYMENT_REVIEW","count":payments["review_orders"]})
        failed_jobs=next((r["total"] for r in villas if r["state"]=="failed"),0)
        if failed_jobs:
            alerts.append({"code":"VILLA_FAILED","count":failed_jobs})
        if usage["failed"]:
            alerts.append({"code":"INFERENCE_FAILED","count":usage["failed"]})
        if not costs:
            alerts.append({"code":"COST_DATA_MISSING","count":1})
        return {"as_of":datetime.now(timezone.utc),"period":"UTC calendar month for usage and costs; current subscription run rate",
                "currency":"USD","test_mode":True,"villas":villas,"usage":usage,"accounts":accounts,
                "recurring":recurring,"payments":payments,"costs":costs,"recorded_cost_cents":total,
                "cost_provenance":"operator_attested_partial_ledger","live_revenue_cents":None,
                "actual_margin_bps":None,"actual_profit_cents":None,"alerts":alerts}

@router.get("/dashboard",response_class=HTMLResponse)
def dashboard():
    # Static shell only. The operator token remains in browser memory.
    return HTMLResponse(Path(__file__).with_name("dashboard.html").read_text(),
        headers={"Cache-Control":"no-store","X-Content-Type-Options":"nosniff","Referrer-Policy":"no-referrer",
                 "Content-Security-Policy":"default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"})

@router.get("/dashboard.js")
def dashboard_js():
    return Response(Path(__file__).with_name("dashboard.js").read_text(),media_type="application/javascript",
                    headers={"Cache-Control":"no-store","X-Content-Type-Options":"nosniff"})

@router.get("/dashboard.css")
def dashboard_css():
    return Response(Path(__file__).with_name("dashboard.css").read_text(),media_type="text/css",
                    headers={"Cache-Control":"no-store","X-Content-Type-Options":"nosniff"})
