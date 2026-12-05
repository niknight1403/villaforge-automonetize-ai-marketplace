"""Stripe test-mode billing. Only the authenticated operator can manage accounts.
No live charges, metered Stripe invoicing, or public tenant authentication yet.
"""
import hashlib
import hmac
import json
import os
import re
import time
from datetime import datetime, timezone, timedelta
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, Field

router = APIRouter(prefix="/billing")
TENANT = r"^[a-z0-9][a-z0-9-]{0,62}$"


def stripe_config():
    key = os.getenv("STRIPE_SECRET_KEY", "")
    if os.getenv("BILLING_TEST_ENABLED") != "1" or not key.startswith(("sk_test_", "rk_test_")):
        raise HTTPException(503, "Stripe test mode not configured")
    return key


def configured_price():
    price = os.getenv("STRIPE_PRO_PRICE_ID", "")
    if not re.fullmatch(r"price_[A-Za-z0-9]+", price):
        raise HTTPException(503, "Test price not configured")
    return price


def stripe_call(method, path, *, data=None, idem=None):
    key = stripe_config()
    headers = {"Stripe-Version":"2024-06-20"}
    if idem:
        headers["Idempotency-Key"] = idem
    try:
        with httpx.Client(timeout=15, follow_redirects=False, trust_env=False) as client:
            response = client.request(method,"https://api.stripe.com/v1/"+path,
                                      auth=(key,""), headers=headers, data=data)
            response.raise_for_status()
            result = response.json()
            if not isinstance(result,dict) or result.get("livemode") is True:
                raise ValueError("Unexpected Stripe response")
            return result
    except (httpx.HTTPError,ValueError):
        raise HTTPException(502,"Stripe test API request failed") from None


def return_url():
    url = os.getenv("BILLING_RETURN_URL","")
    u = urlsplit(url)
    if u.scheme != "https" or not u.hostname or u.username or u.password or u.fragment or u.query:
        raise HTTPException(503,"Approved HTTPS return URL required")
    return url


def stripe_id(value,prefix):
    if not isinstance(value,str) or not re.fullmatch(prefix+r"[A-Za-z0-9_]+",value):
        raise HTTPException(422,"Invalid Stripe object ID")
    return value


def operator(token):
    from core import authorize
    authorize(token)


def database():
    from core import db
    return db()


class Tenant(BaseModel):
    tenant: str = Field(pattern=TENANT)


class Usage(Tenant):
    request_id: UUID
    units: int = Field(ge=1,le=1000)


@router.post("/checkout")
def checkout(body:Tenant, authorization:str|None=Header(default=None)):
    operator(authorization)
    stripe_config()
    price = configured_price()
    url = return_url()
    with database() as conn:
        conn.execute("INSERT INTO billing_accounts(tenant) VALUES (%s) ON CONFLICT DO NOTHING",(body.tenant,))
        account=conn.execute("SELECT * FROM billing_accounts WHERE tenant=%s FOR UPDATE",(body.tenant,)).fetchone()
        if account["stripe_subscription"]:
            sync_subscription(conn,account,account["stripe_subscription"])
            account=conn.execute("SELECT * FROM billing_accounts WHERE tenant=%s",(body.tenant,)).fetchone()
            if account["status"] not in ("canceled","incomplete_expired"):
                raise HTTPException(409,"Use the customer portal for existing subscriptions")
        if account["checkout_id"]:
            existing=stripe_call("GET","checkout/sessions/"+stripe_id(account["checkout_id"],"cs_test_"))
            if existing.get("status")=="open":
                return {"url":existing["url"],"session_id":account["checkout_id"],"test_mode":True}
            if existing.get("status")=="complete" and account["status"] not in ("canceled","incomplete_expired"):
                raise HTTPException(409,"Completed checkout awaiting reconciliation")
            if existing.get("status") not in ("expired","complete"):
                raise HTTPException(502,"Unknown checkout state")
        # A stable key survives a network failure between Stripe and PostgreSQL.
        idem=hashlib.sha256(("checkout:"+body.tenant+":"+str(account["checkout_id"])+":"+price).encode()).hexdigest()
        customer=account["stripe_customer"]
        if not customer:
            customer=stripe_id(stripe_call("POST","customers",data={"metadata[tenant]":body.tenant},
                idem=hashlib.sha256(("customer:"+body.tenant).encode()).hexdigest())["id"],"cus_")
        session=stripe_call("POST","checkout/sessions",idem=idem,data={
            "mode":"subscription","customer":customer,"line_items[0][price]":price,
            "line_items[0][quantity]":"1","success_url":url,"cancel_url":url,
            "client_reference_id":body.tenant,"subscription_data[metadata][tenant]":body.tenant})
        sid=stripe_id(session["id"],"cs_test_")
        conn.execute("UPDATE billing_accounts SET stripe_customer=%s,checkout_id=%s,checkout_url=%s,stripe_subscription=NULL,price_id=NULL,status='free',subscription_synced_at=NULL,cancel_at_period_end=false,current_period_end=NULL,reconcile_after=now(),updated_at=now() WHERE tenant=%s",
                     (customer,sid,session["url"],body.tenant))
        return {"url":session["url"],"session_id":sid,"test_mode":True}


@router.post("/portal")
def portal(body:Tenant,authorization:str|None=Header(default=None)):
    operator(authorization)
    with database() as conn:
        row=conn.execute("SELECT stripe_customer FROM billing_accounts WHERE tenant=%s",(body.tenant,)).fetchone()
    if not row or not row["stripe_customer"]:
        raise HTTPException(404,"Billing customer not found")
    result=stripe_call("POST","billing_portal/sessions",data={"customer":row["stripe_customer"],"return_url":return_url()})
    return {"url":result["url"],"test_mode":True}


def verify_event(raw, signature, secret, now=None):
    if not secret.startswith("whsec_") or len(raw)>1024*1024:
        raise ValueError("Invalid webhook configuration or payload")
    parts={}
    for part in signature.split(","):
        k, sep, v=part.partition("=")
        if sep:
            parts.setdefault(k,[]).append(v)
    timestamps=parts.get("t",[])
    if len(timestamps)!=1:
        raise ValueError("Invalid timestamp")
    timestamp=int(timestamps[0])
    if abs((time.time() if now is None else now)-timestamp)>300:
        raise ValueError("Expired signature")
    expected=hmac.new(secret.encode(),str(timestamp).encode()+b"."+raw,hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(expected,v) for v in parts.get("v1",[])):
        raise ValueError("Invalid signature")
    event=json.loads(raw)
    if not isinstance(event,dict) or event.get("livemode") is not False:
        raise ValueError("Only test events allowed")
    return event


@router.post("/webhook")
async def webhook(request:Request, stripe_signature:str=Header(default="")):
    stripe_config()
    secret=os.getenv("STRIPE_WEBHOOK_SECRET","")
    if not secret.startswith("whsec_"):
        raise HTTPException(503,"Webhook not configured")
    raw=bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw)>1024*1024:
            raise HTTPException(413,"Webhook too large")
    try:
        event=verify_event(bytes(raw),stripe_signature,secret)
    except (ValueError,TypeError):
        raise HTTPException(400,"Invalid webhook") from None
    from starlette.concurrency import run_in_threadpool
    return await run_in_threadpool(reconcile_event,event)


def reconcile_event(event):
    eid=stripe_id(event.get("id"),"evt_")
    kind=event.get("type")
    if not isinstance(kind,str):
        raise HTTPException(400,"Invalid event type")
    with database() as conn:
        inserted=conn.execute("INSERT INTO billing_events(event_id,event_type) VALUES (%s,%s) ON CONFLICT DO NOTHING RETURNING event_id",(eid,kind)).fetchone()
        if not inserted:
            return {"received":True,"duplicate":True}
        if kind in {"charge.refunded","charge.dispute.created"}:
            from payg import flag_charge
            obj=event["data"]["object"]
            flag_charge(conn,obj.get("id") if kind=="charge.refunded" else obj.get("charge"))
            return {"received":True}
        if kind in {"checkout.session.completed","checkout.session.async_payment_succeeded"}:
            obj=event["data"]["object"]
            order_id=obj.get("metadata",{}).get("ams_payg_order")
            if order_id:
                from payg import settle
                try:
                    oid=UUID(order_id)
                except ValueError:
                    raise HTTPException(400,"Invalid credit order") from None
                settle(conn,oid,obj.get("id"))
                return {"received":True}
        if kind in {"customer.subscription.created","customer.subscription.updated","customer.subscription.deleted",
                    "customer.subscription.paused","customer.subscription.resumed","checkout.session.completed",
                    "invoice.paid","invoice.payment_failed"}:
            obj=event["data"]["object"]
            customer=stripe_id(obj.get("customer"),"cus_")
            account=conn.execute("SELECT * FROM billing_accounts WHERE stripe_customer=%s FOR UPDATE",(customer,)).fetchone()
            if not account:
                return {"received":True}
            # Retrieve authoritative current state instead of trusting event order.
            sid=obj.get("id") if kind.startswith("customer.subscription.") else obj.get("subscription")
            if not sid:
                sid=account["stripe_subscription"]
            if sid:
                sid=stripe_id(sid,"sub_")
                if account["stripe_subscription"] and account["stripe_subscription"]!=sid:
                    return {"received":True,"reconcile_required":True}
                if not account["stripe_subscription"]:
                    session = stripe_call("GET","checkout/sessions/"+stripe_id(account["checkout_id"],"cs_test_")) if account["checkout_id"] else {}
                    if session.get("subscription") != sid:
                        return {"received":True,"reconcile_required":True}
                sync_subscription(conn,account,sid)
    return {"received":True}


def allowance(row,*,gateway=False):
    price=os.getenv("STRIPE_PRO_PRICE_ID","")
    enabled = os.getenv("BILLING_TEST_ENABLED") == "1" and os.getenv("STRIPE_SECRET_KEY","").startswith(("sk_test_","rk_test_"))
    if gateway:
        enabled=os.getenv("GATEWAY_TEST_ENTITLEMENTS")=="1"
    now=datetime.now(timezone.utc)
    synced=row.get("subscription_synced_at")
    end=row.get("current_period_end")
    fresh=bool(synced and now-timedelta(minutes=15)<=synced<=now+timedelta(seconds=30) and end and end>now)
    return 10000 if (enabled and fresh and price and row["price_id"]==price and row["status"] in ("active","trialing")) else 100


@router.post("/usage")
def usage(body:Usage,authorization:str|None=Header(default=None)):
    operator(authorization)
    with database() as conn:
        conn.execute("INSERT INTO billing_accounts(tenant) VALUES (%s) ON CONFLICT DO NOTHING",(body.tenant,))
        row=conn.execute("SELECT * FROM billing_accounts WHERE tenant=%s FOR UPDATE",(body.tenant,)).fetchone()
        old=conn.execute("SELECT units FROM billing_usage WHERE tenant=%s AND request_id=%s",(body.tenant,body.request_id)).fetchone()
        if old:
            if old["units"]!=body.units:
                raise HTTPException(409,"Request ID already used")
            return {"accepted":True,"duplicate":True}
        used=conn.execute("SELECT COALESCE(sum(units),0) AS total FROM billing_usage WHERE tenant=%s AND created_at>=date_trunc('month',now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'",(body.tenant,)).fetchone()["total"]
        limit=allowance(row)
        from payg import extra_units
        extra=extra_units(row,used,limit,body.units)
        if extra:
            conn.execute("UPDATE billing_accounts SET credit_units=credit_units-%s WHERE tenant=%s",(extra,body.tenant))
        conn.execute("INSERT INTO billing_usage(tenant,request_id,units,credit_units) VALUES (%s,%s,%s,%s)",(body.tenant,body.request_id,body.units,extra))
        return {"accepted":True,"remaining":max(0,limit-used-body.units),"credit_units_used":extra}


@router.get("/accounts/{tenant}")
def account_status(tenant:str,authorization:str|None=Header(default=None)):
    operator(authorization)
    if not re.fullmatch(TENANT,tenant):
        raise HTTPException(422,"Invalid tenant")
    with database() as conn:
        row=conn.execute("SELECT * FROM billing_accounts WHERE tenant=%s",(tenant,)).fetchone()
        if not row:
            raise HTTPException(404,"Billing account not found")
        used=conn.execute("SELECT COALESCE(sum(units),0) AS total FROM billing_usage WHERE tenant=%s AND created_at>=date_trunc('month',now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'",(tenant,)).fetchone()["total"]
        limit=allowance(row)
        return {"tenant":tenant,"subscription_status":row["status"],"plan":"pro" if limit==10000 else "free",
                "used":used,"limit":limit,"remaining":max(0,limit-used),"test_mode":True,
                "credit_units":row["credit_units"],"credits_frozen":row["credits_frozen"],"subscription_synced_at":row["subscription_synced_at"],
                "cancel_at_period_end":row["cancel_at_period_end"],"current_period_end":row["current_period_end"]}


def sync_subscription(conn,account,sid):
    sid=stripe_id(sid,"sub_")
    sub=stripe_call("GET","subscriptions/"+sid)
    if sub.get("livemode") is not False or sub.get("id")!=sid or sub.get("customer")!=account["stripe_customer"] or sub.get("metadata",{}).get("tenant")!=account["tenant"]:
        raise HTTPException(409,"Subscription ownership mismatch")
    items=sub.get("items",{}).get("data",[])
    pid=items[0].get("price",{}).get("id") if sub.get("items",{}).get("has_more") is False and len(items)==1 and items[0].get("quantity")==1 else None
    status=sub.get("status","unknown")
    end=sub.get("current_period_end")
    try:
        period_end=datetime.fromtimestamp(end,timezone.utc) if isinstance(end,int) else None
    except (ValueError,OverflowError,OSError):
        raise HTTPException(502,"Invalid subscription period") from None
    from revenue import recurring_metadata
    metadata=recurring_metadata(sub)
    conn.execute("UPDATE billing_accounts SET stripe_subscription=%s,status=%s,price_id=%s,subscription_synced_at=now(),cancel_at_period_end=%s,current_period_end=%s,recurring_amount_cents=%s,recurring_currency=%s,recurring_interval=%s,recurring_interval_count=%s,recurring_discounted=%s,updated_at=now() WHERE tenant=%s",
                 (sid,status,pid,sub.get("cancel_at_period_end") is True,period_end,*metadata,account["tenant"]))
    return {"subscription_status":status,"cancel_at_period_end":sub.get("cancel_at_period_end") is True,
            "current_period_end":period_end}


def reconcile_account(conn,account):
    if account["stripe_subscription"]:
        return sync_subscription(conn,account,account["stripe_subscription"])
    if account["checkout_id"]:
        session=stripe_call("GET","checkout/sessions/"+stripe_id(account["checkout_id"],"cs_test_"))
        if session.get("customer")!=account["stripe_customer"] or session.get("client_reference_id")!=account["tenant"]:
            raise HTTPException(409,"Checkout ownership mismatch")
        if session.get("status")=="complete" and session.get("subscription"):
            return sync_subscription(conn,account,session["subscription"])
    return {"subscription_status":"free"}


@router.post("/reconcile")
def reconcile(body:Tenant,authorization:str|None=Header(default=None)):
    operator(authorization)
    stripe_config()
    with database() as conn:
        account=conn.execute("SELECT * FROM billing_accounts WHERE tenant=%s FOR UPDATE",(body.tenant,)).fetchone()
        if not account:
            raise HTTPException(404,"Billing account not found")
        return reconcile_account(conn,account)
