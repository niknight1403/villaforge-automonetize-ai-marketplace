"""Read-only external Stripe sandbox acceptance over existing test transactions.

This command never creates payments or simulates webhooks. It requires a real
completed subscription checkout and a real completed prepaid checkout already
processed by the application, plus their actual Stripe event IDs.
"""
import argparse
import json
import os
from datetime import datetime, timezone, timedelta
from pathlib import Path
from uuid import UUID

from billing import stripe_config, stripe_call, stripe_id, configured_price, allowance, TENANT
from payg import pack
from core import db
import re

def require(condition,message):
    if not condition:
        raise ValueError(message)

def test_object(obj,identifier,kind):
    require(obj.get("id")==identifier and obj.get("object")==kind and obj.get("livemode") is False,
            "Expected authoritative Stripe sandbox object")
    return obj

def completed_session(session,customer,tenant,mode):
    require(session.get("mode")==mode and session.get("customer")==customer and
            session.get("client_reference_id")==tenant and session.get("status")=="complete" and
            session.get("payment_status")=="paid","Checkout not completed and paid by expected sandbox customer")

def checkout_event(event,session_id):
    require(event.get("type") in {"checkout.session.completed","checkout.session.async_payment_succeeded"} and
            event.get("data",{}).get("object",{}).get("id")==session_id,
            "Stripe event does not match completed checkout")
    created=event.get("created")
    require(type(created) is int and datetime.now(timezone.utc)-timedelta(days=7)<=datetime.fromtimestamp(created,timezone.utc)<=datetime.now(timezone.utc)+timedelta(seconds=30),
            "Recent genuine Stripe event required")

def payment_identity(intent,charge,customer,amount):
    require(intent.get("customer")==customer and intent.get("status")=="succeeded" and
            intent.get("amount_received")==amount and intent.get("currency")=="usd" and
            intent.get("latest_charge")==charge.get("id") and charge.get("customer")==customer and
            charge.get("payment_intent")==intent.get("id") and charge.get("paid") is True and
            charge.get("disputed") is False and charge.get("amount_refunded")==0 and
            charge.get("amount")==amount and charge.get("currency")=="usd",
            "Sandbox payment identity, amount or risk mismatch")

def verify(tenant,order_id,subscription_event,payg_event):
    stripe_config()
    require(os.getenv("AMS_STRIPE_ACCEPTANCE")=="1","Explicit sandbox acceptance opt-in required")
    require(re.fullmatch(TENANT,tenant) is not None and tenant.startswith("ams-acceptance-"),
            "Dedicated acceptance tenant required")
    require(subscription_event!=payg_event,"Distinct checkout events required")
    price=configured_price()
    pack_price,pack_units,pack_amount=pack()
    pro=test_object(stripe_call("GET","prices/"+price),price,"price")
    require(pro.get("active") is True and pro.get("type")=="recurring" and pro.get("currency")=="usd" and
            type(pro.get("unit_amount")) is int and pro["unit_amount"]>0,
            "Active paid USD sandbox subscription price required")
    with db() as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        account=conn.execute("SELECT * FROM billing_accounts WHERE tenant=%s",(tenant,)).fetchone()
        order=conn.execute("SELECT * FROM billing_credit_orders WHERE id=%s AND tenant=%s",(order_id,tenant)).fetchone()
        require(account is not None and order is not None,"Acceptance ledger records missing")
        require(account["status"]=="active" and allowance(account)==10000 and not account["credits_frozen"],
                "Fresh active test entitlement required")
        require(order["state"]=="credited" and order["credited_at"] is not None and
                order["price_id"]==pack_price and order["units"]==pack_units and order["amount_cents"]==pack_amount,
                "Prepaid order not credited with configured pack")
        require(account["stripe_customer"]==order["stripe_customer"],"Acceptance customer mismatch")
        events={}
        for event_id in (subscription_event,payg_event):
            events[event_id]=conn.execute("SELECT event_type FROM billing_events WHERE event_id=%s",(event_id,)).fetchone()
            require(events[event_id] is not None,"Stripe event missing from application webhook ledger")
        require(conn.execute("SELECT 1 FROM billing_charge_risks WHERE stripe_charge=%s",(order["stripe_charge"],)).fetchone() is None,
                "Adverse payment event recorded")
        require(account["credit_units"]==pack_units and conn.execute("SELECT count(*) AS n FROM billing_credit_orders WHERE tenant=%s",(tenant,)).fetchone()["n"]==1,
                "Expected one unspent prepaid credit pack for dedicated acceptance tenant")
    customer=stripe_id(account["stripe_customer"],"cus_")
    subscription=stripe_id(account["stripe_subscription"],"sub_")
    checkout_id=stripe_id(account["checkout_id"],"cs_test_")
    order_session=stripe_id(order["stripe_session"],"cs_test_")
    for event_id,session_id in ((subscription_event,checkout_id),(payg_event,order_session)):
        eid=stripe_id(event_id,"evt_")
        event=test_object(stripe_call("GET","events/"+eid),eid,"event")
        checkout_event(event,session_id)
        require(events[event_id]["event_type"]==event["type"],"Webhook ledger type mismatch")
    sub_session=test_object(stripe_call("GET","checkout/sessions/"+checkout_id),checkout_id,"checkout.session")
    completed_session(sub_session,customer,tenant,"subscription")
    require(sub_session.get("subscription")==subscription,"Subscription checkout mismatch")
    sub=test_object(stripe_call("GET","subscriptions/"+subscription),subscription,"subscription")
    items=sub.get("items",{})
    require(sub.get("customer")==customer and sub.get("metadata",{}).get("tenant")==tenant and
            sub.get("status")=="active" and items.get("has_more") is False and len(items.get("data",[]))==1 and
            items["data"][0].get("quantity")==1 and items["data"][0].get("price",{}).get("id")==price,
            "Authoritative subscription differs from entitlement")
    invoice_id=stripe_id(sub.get("latest_invoice"),"in_")
    invoice=test_object(stripe_call("GET","invoices/"+invoice_id),invoice_id,"invoice")
    require(invoice.get("customer")==customer and invoice.get("subscription")==subscription and
            invoice.get("status")=="paid" and invoice.get("paid") is True and invoice.get("currency")=="usd" and
            type(invoice.get("amount_paid")) is int and invoice["amount_paid"]>0,
            "Paid test subscription invoice required")
    invoice_intent_id=stripe_id(invoice.get("payment_intent"),"pi_")
    invoice_intent=test_object(stripe_call("GET","payment_intents/"+invoice_intent_id),invoice_intent_id,"payment_intent")
    invoice_charge_id=stripe_id(invoice_intent.get("latest_charge"),"ch_")
    invoice_charge=test_object(stripe_call("GET","charges/"+invoice_charge_id),invoice_charge_id,"charge")
    payment_identity(invoice_intent,invoice_charge,customer,invoice["amount_paid"])
    session=test_object(stripe_call("GET","checkout/sessions/"+order_session),order_session,"checkout.session")
    completed_session(session,customer,tenant,"payment")
    require(session.get("metadata",{}).get("ams_payg_order")==str(order_id) and session.get("amount_total")==pack_amount,
            "Prepaid checkout differs from ledger")
    intent_id=stripe_id(session.get("payment_intent"),"pi_")
    intent=test_object(stripe_call("GET","payment_intents/"+intent_id),intent_id,"payment_intent")
    charge_id=stripe_id(order["stripe_charge"],"ch_")
    charge=test_object(stripe_call("GET","charges/"+charge_id),charge_id,"charge")
    payment_identity(intent,charge,customer,pack_amount)
    return {"schema":1,"kind":"stripe-sandbox-observation","verified_at":datetime.now(timezone.utc).isoformat(),
            "test_mode":True,"subscription_payment_verified":True,"prepaid_payment_verified":True,
            "external_events_and_local_webhook_ledger_match":True,"webhook_delivery_transport_verified":False,
            "production_approved":False,"live_payment_verified":False}

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ("tenant","order-id","subscription-event","payg-event","output"):
        parser.add_argument("--"+name,required=True)
    a=parser.parse_args()
    result=verify(a.tenant,UUID(a.order_id),a.subscription_event,a.payg_event)
    with Path(a.output).open("x") as stream:
        json.dump(result,stream,indent=2,sort_keys=True)
        stream.write("\n")
    print("STRIPE_SANDBOX_LEDGER_OBSERVATION=PASS; production not approved")

if __name__=="__main__":
    main()
