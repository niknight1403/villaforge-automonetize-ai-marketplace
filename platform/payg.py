"""Opt-in Stripe test-mode prepaid PAYG. No postpaid or live charges."""
import os
import re
from uuid import UUID
from datetime import datetime, timezone, timedelta
from fastapi import APIRouter, Header, HTTPException
from pydantic import Field
from billing import Tenant, database, operator, stripe_config, stripe_call, stripe_id, return_url

router=APIRouter(prefix="/billing")

def enabled():
    stripe_config()
    if os.getenv("PAYG_TEST_ENABLED")!="1":
        raise HTTPException(503,"PAYG test mode not configured")

def pack():
    enabled()
    price=os.getenv("STRIPE_PAYG_PRICE_ID","")
    if not re.fullmatch(r"price_[A-Za-z0-9]+",price):
        raise HTTPException(503,"PAYG test price required")
    try:
        units=int(os.getenv("PAYG_PACK_UNITS","1000"))
    except ValueError:
        raise HTTPException(503,"Invalid pack configuration") from None
    if not 1<=units<=100000:
        raise HTTPException(503,"Invalid pack configuration")
    p=stripe_call("GET","prices/"+price)
    amount=p.get("unit_amount")
    if p.get("livemode") is not False or p.get("id")!=price or p.get("active") is not True or p.get("type")!="one_time" or p.get("currency")!="usd" or not isinstance(amount,int) or not 1<=amount<=1000000:
        raise HTTPException(503,"Approved active USD test pack required")
    return price,units,amount

class Purchase(Tenant):
    order_id: UUID

@router.post("/payg/checkout")
def checkout(body:Purchase, authorization:str|None=Header(default=None)):
    operator(authorization)
    enabled()
    url=return_url()
    price,units,amount=pack()
    # Persist the intent before contacting Checkout. Reusing an order ID
    # uses its immutable pack data and Stripe idempotency key.
    with database() as conn:
        conn.execute("INSERT INTO billing_accounts(tenant) VALUES (%s) ON CONFLICT DO NOTHING",(body.tenant,))
        conn.execute("INSERT INTO billing_credit_orders(id,tenant,price_id,amount_cents,units) VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                     (body.order_id,body.tenant,price,amount,units))
    with database() as conn:
        account=conn.execute("SELECT * FROM billing_accounts WHERE tenant=%s FOR UPDATE",(body.tenant,)).fetchone()
        order=conn.execute("SELECT * FROM billing_credit_orders WHERE id=%s FOR UPDATE",(body.order_id,)).fetchone()
        if order["tenant"]!=body.tenant:
            raise HTTPException(409,"Order ID already used")
        if order["state"]!="pending":
            raise HTTPException(409,"Order already settled or under review")
        if order["stripe_session"]:
            session=stripe_call("GET","checkout/sessions/"+stripe_id(order["stripe_session"],"cs_test_"))
            if session.get("status")!="open":
                raise HTTPException(409,"Checkout closed; reconcile or use a new order")
            return {"order_id":body.order_id,"url":session["url"],"test_mode":True}
        if datetime.now(timezone.utc)-order["created_at"]>=timedelta(hours=23):
            raise HTTPException(409,"Unrecorded checkout outside safe retry window; operator review required")
        if (order["price_id"],order["units"],order["amount_cents"])!=(price,units,amount):
            raise HTTPException(409,"Pack changed; use a new order")
        customer=account["stripe_customer"]
        if not customer:
            import hashlib
            customer=stripe_id(stripe_call("POST","customers",data={"metadata[tenant]":body.tenant},
                idem=hashlib.sha256(("customer:"+body.tenant).encode()).hexdigest())["id"],"cus_")
        session=stripe_call("POST","checkout/sessions",idem="payg-"+str(body.order_id),data={
            "mode":"payment","customer":customer,"line_items[0][price]":price,"line_items[0][quantity]":"1",
            "success_url":url,"cancel_url":url,"client_reference_id":body.tenant,
            "metadata[ams_payg_order]":str(body.order_id)})
        sid=stripe_id(session["id"],"cs_test_")
        conn.execute("UPDATE billing_accounts SET stripe_customer=%s WHERE tenant=%s",(customer,body.tenant))
        conn.execute("UPDATE billing_credit_orders SET stripe_session=%s,stripe_customer=%s WHERE id=%s",(sid,customer,body.order_id))
        return {"order_id":body.order_id,"url":session["url"],"test_mode":True}

def settle(conn,order_id,session_id):
    """Call only after operator or signed event auth; authoritative Stripe read."""
    enabled()
    sid=stripe_id(session_id,"cs_test_")
    order=conn.execute("SELECT * FROM billing_credit_orders WHERE id=%s",(order_id,)).fetchone()
    if not order:
        raise HTTPException(404,"Unknown credit order")
    conn.execute("SELECT tenant FROM billing_accounts WHERE tenant=%s FOR UPDATE",(order["tenant"],))
    order=conn.execute("SELECT * FROM billing_credit_orders WHERE id=%s FOR UPDATE",(order_id,)).fetchone()
    if order["stripe_session"]!=sid:
        raise HTTPException(409,"Checkout session mismatch")
    if order["state"]=="credited":
        return {"credited":True,"duplicate":True}
    if order["state"]!="pending":
        raise HTTPException(409,"Order requires review")
    session=stripe_call("GET","checkout/sessions/"+sid)
    if session.get("livemode") is not False or session.get("id")!=sid or session.get("mode")!="payment" or session.get("customer")!=order["stripe_customer"] or session.get("client_reference_id")!=order["tenant"] or session.get("metadata",{}).get("ams_payg_order")!=str(order_id):
        raise HTTPException(409,"Payment ownership mismatch")
    if session.get("status")!="complete" or session.get("payment_status")!="paid":
        return {"credited":False,"status":"pending"}
    lines=stripe_call("GET","checkout/sessions/"+sid+"/line_items")
    items=lines.get("data",[])
    if session.get("amount_total")!=order["amount_cents"] or session.get("currency")!="usd" or lines.get("has_more") or len(items)!=1 or items[0].get("quantity")!=1 or items[0].get("price",{}).get("id")!=order["price_id"]:
        raise HTTPException(409,"Payment amount or pack mismatch")
    intent_id=stripe_id(session.get("payment_intent"),"pi_")
    intent=stripe_call("GET","payment_intents/"+intent_id)
    charge_id=stripe_id(intent.get("latest_charge"),"ch_")
    # Account and order are locked above. Coordinate settlement with adverse events.
    lock_charge(conn,charge_id)
    charge=stripe_call("GET","charges/"+charge_id)
    if intent.get("livemode") is not False or intent.get("id")!=intent_id or intent.get("customer")!=order["stripe_customer"] or intent.get("status")!="succeeded" or intent.get("amount_received")!=order["amount_cents"] or intent.get("currency")!="usd" or charge.get("livemode") is not False or charge.get("id")!=charge_id or charge.get("customer")!=order["stripe_customer"] or charge.get("payment_intent")!=intent_id or charge.get("paid") is not True or charge.get("amount")!=order["amount_cents"] or charge.get("currency")!="usd":
        raise HTTPException(409,"Payment identity or amount mismatch")
    adverse=charge.get("disputed") is not False or charge.get("amount_refunded")!=0
    return finalize_credit(conn,order,charge_id,adverse)

def lock_charge(conn,charge_id):
    charge_id=stripe_id(charge_id,"ch_")
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 421719))",(charge_id,))

def finalize_credit(conn,order,charge_id,adverse=False):
    """Requires account, order and charge locks; no external I/O."""
    if order["state"]!="pending":
        raise HTTPException(409,"Order not pending")
    risk=conn.execute("SELECT 1 FROM billing_charge_risks WHERE stripe_charge=%s",(charge_id,)).fetchone()
    if adverse or risk:
        conn.execute("INSERT INTO billing_charge_risks(stripe_charge) VALUES (%s) ON CONFLICT DO NOTHING",(charge_id,))
        conn.execute("UPDATE billing_accounts SET credits_frozen=true WHERE tenant=%s",(order["tenant"],))
        conn.execute("UPDATE billing_credit_orders SET state='review',stripe_charge=%s WHERE id=%s",(charge_id,order["id"]))
        return {"credited":False,"status":"review"}
    conn.execute("UPDATE billing_accounts SET credit_units=credit_units+%s WHERE tenant=%s",(order["units"],order["tenant"]))
    conn.execute("UPDATE billing_credit_orders SET state='credited',credited_at=now(),stripe_charge=%s WHERE id=%s",(charge_id,order["id"]))
    return {"credited":True,"units":order["units"]}

@router.post("/payg/{order_id}/reconcile")
def reconcile(order_id:UUID,authorization:str|None=Header(default=None)):
    operator(authorization)
    enabled()
    with database() as conn:
        row=conn.execute("SELECT stripe_session FROM billing_credit_orders WHERE id=%s",(order_id,)).fetchone()
        if not row or not row["stripe_session"]:
            raise HTTPException(404,"Checkout not recorded")
        return settle(conn,order_id,row["stripe_session"])

def extra_units(account,used,limit,units,*,gateway=False):
    extra=max(0,units-max(0,limit-used))
    if extra:
        enabled=(os.getenv("GATEWAY_TEST_ENTITLEMENTS")=="1" and os.getenv("GATEWAY_TEST_PAYG")=="1") if gateway else (os.getenv("PAYG_TEST_ENABLED")=="1" and os.getenv("BILLING_TEST_ENABLED")=="1" and os.getenv("STRIPE_SECRET_KEY","").startswith(("sk_test_","rk_test_")))
        if not enabled or account.get("credits_frozen") or account["credit_units"]<extra:
            raise HTTPException(402,"Monthly quota exhausted")
    return extra


def flag_charge(conn,charge_id):
    charge_id=stripe_id(charge_id,"ch_")
    order=conn.execute("SELECT id,tenant FROM billing_credit_orders WHERE stripe_charge=%s",(charge_id,)).fetchone()
    if order:
        conn.execute("SELECT tenant FROM billing_accounts WHERE tenant=%s FOR UPDATE",(order["tenant"],))
        lock_charge(conn,charge_id)
    else:
        lock_charge(conn,charge_id)
        # Recheck after acquiring the lock: settlement might have committed.
        order=conn.execute("SELECT id,tenant FROM billing_credit_orders WHERE stripe_charge=%s",(charge_id,)).fetchone()
        if order:
            # Do not invert account/charge lock ordering. Retry the entire
            # webhook transaction, including event deduplication.
            raise HTTPException(503,"Concurrent settlement; retry event")
    conn.execute("INSERT INTO billing_charge_risks(stripe_charge) VALUES (%s) ON CONFLICT DO NOTHING",(charge_id,))
    if order:
        conn.execute("UPDATE billing_accounts SET credits_frozen=true WHERE tenant=%s",(order["tenant"],))
        conn.execute("UPDATE billing_credit_orders SET state='review' WHERE id=%s",(order["id"],))

@router.get("/revenue-summary")
def revenue(authorization:str|None=Header(default=None)):
    operator(authorization)
    with database() as conn:
        orders=conn.execute("SELECT count(*) FILTER(WHERE state='credited') AS credited_orders, "
            "COALESCE(sum(amount_cents) FILTER(WHERE state='credited'),0) AS credited_test_payment_cents, "
            "count(*) FILTER(WHERE state='review') AS review_orders FROM billing_credit_orders").fetchone()
        from revenue import aggregate
        recurring=aggregate(conn.execute("SELECT * FROM billing_accounts WHERE stripe_subscription IS NOT NULL").fetchall())
        usage=conn.execute("SELECT COALESCE(sum(units),0) AS request_units, "
            "COALESCE(sum(credit_units),0) AS consumed_credit_units, "
            "count(*) FILTER(WHERE source='inference' AND outcome='succeeded') AS successful_inferences "
            "FROM billing_usage").fetchone()
        return {**orders,**usage,**recurring,"currency":"USD","test_mode":True,
                "live_revenue_cents":None,"mrr_cents":None,"arr_cents":None}
