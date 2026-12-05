"""Real PostgreSQL concurrency and cryptographic verification; no Stripe network mocks."""
import hashlib
import hmac
import json
import secrets
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from core import app, initialize
from billing import verify_event


def test_signature_validation():
    secret="whsec_"+secrets.token_hex(32)
    raw=json.dumps({"id":"evt_test","type":"test","livemode":False}).encode()
    timestamp=int(time.time())
    signature=hmac.new(secret.encode(),str(timestamp).encode()+b"."+raw,hashlib.sha256).hexdigest()
    header=f"t={timestamp},v1={signature}"
    assert verify_event(raw,header,secret,now=timestamp)["id"]=="evt_test"
    for payload,now in [(raw+b" ",timestamp),(raw,timestamp+301)]:
        with pytest.raises(ValueError):
            verify_event(payload,header,secret,now=now)


def test_quota_idempotency_and_concurrency(monkeypatch):
    initialize()
    monkeypatch.setenv("CONTROL_TOKEN",secrets.token_hex(32))
    monkeypatch.delenv("BILLING_TEST_ENABLED",raising=False)
    import os
    headers={"Authorization":"Bearer "+os.environ["CONTROL_TOKEN"]}
    tenant="billing-"+uuid.uuid4().hex
    with TestClient(app) as client:
        body={"tenant":tenant,"request_id":str(uuid.uuid4()),"units":10}
        assert client.post("/billing/usage",json=body).status_code==401
        assert client.post("/billing/checkout",json={"tenant":tenant},headers=headers).status_code==503
        assert client.post("/billing/usage",json=body,headers=headers).json()["remaining"]==90
        assert client.post("/billing/usage",json=body,headers=headers).json()["duplicate"]
        assert client.post("/billing/usage",json={**body,"units":11},headers=headers).status_code==409
        def submit(_):
            return client.post("/billing/usage",headers=headers,json={
                "tenant":tenant,"request_id":str(uuid.uuid4()),"units":30}).status_code
        with ThreadPoolExecutor(max_workers=4) as pool:
            codes=list(pool.map(submit,range(4)))
        assert sorted(codes)==[200,200,200,402]
        status=client.get("/billing/accounts/"+tenant,headers=headers).json()
        assert status["used"]==100 and status["remaining"]==0 and status["plan"]=="free"


def test_live_keys_rejected(monkeypatch):
    import os
    monkeypatch.setenv("CONTROL_TOKEN",secrets.token_hex(32))
    monkeypatch.setenv("BILLING_TEST_ENABLED","1")
    monkeypatch.setenv("STRIPE_SECRET_KEY","sk_live_invalid_test_fixture")
    with TestClient(app) as client:
        assert client.post("/billing/checkout",json={"tenant":"ci"},headers={
            "Authorization":"Bearer "+os.environ["CONTROL_TOKEN"]}).status_code==503


def test_entitlement_freshness(monkeypatch):
    from datetime import datetime, timezone, timedelta
    from billing import allowance
    monkeypatch.setenv("BILLING_TEST_ENABLED","1")
    monkeypatch.setenv("STRIPE_SECRET_KEY","sk_test_local_fixture")
    monkeypatch.setenv("STRIPE_PRO_PRICE_ID","price_fixture")
    now=datetime.now(timezone.utc)
    row={"price_id":"price_fixture","status":"active","subscription_synced_at":now,
         "current_period_end":now+timedelta(days=1)}
    assert allowance(row)==10000
    assert allowance({**row,"status":"past_due"})==100
    assert allowance({**row,"status":"canceled"})==100
    assert allowance({**row,"subscription_synced_at":now-timedelta(minutes=16)})==100
    assert allowance({**row,"current_period_end":now-timedelta(seconds=1)})==100
    assert allowance({**row,"price_id":"price_other"})==100
    assert allowance({**row,"subscription_synced_at":None})==100


def test_signed_webhook_deduplication(monkeypatch):
    from core import db
    initialize()
    secret="whsec_"+secrets.token_hex(32)
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET",secret)
    monkeypatch.setenv("STRIPE_SECRET_KEY","sk_test_local_fixture")
    monkeypatch.setenv("BILLING_TEST_ENABLED","1")
    event_id="evt_"+uuid.uuid4().hex
    raw=json.dumps({"id":event_id,"type":"test.fixture","livemode":False}).encode()
    timestamp=int(time.time())
    signature=hmac.new(secret.encode(),str(timestamp).encode()+b"."+raw,hashlib.sha256).hexdigest()
    header={"Stripe-Signature":f"t={timestamp},v1={signature}"}
    with TestClient(app) as client:
        assert client.post("/billing/webhook",content=raw,headers=header).json()=={"received":True}
        assert client.post("/billing/webhook",content=raw,headers=header).json()=={"received":True,"duplicate":True}
        assert client.post("/billing/webhook",content=raw+b" ",headers=header).status_code==400
    with db() as conn:
        assert conn.execute("SELECT count(*) AS n FROM billing_events WHERE event_id=%s",(event_id,)).fetchone()["n"]==1


def test_payg_atomic_spending_and_freeze(monkeypatch):
    from core import db
    from payg import flag_charge
    import os
    initialize()
    monkeypatch.setenv("CONTROL_TOKEN",secrets.token_hex(32))
    monkeypatch.setenv("BILLING_TEST_ENABLED","1")
    monkeypatch.setenv("PAYG_TEST_ENABLED","1")
    monkeypatch.setenv("STRIPE_SECRET_KEY","sk_test_local_fixture")
    headers={"Authorization":"Bearer "+os.environ["CONTROL_TOKEN"]}
    tenant="payg-"+uuid.uuid4().hex
    charge="ch_"+uuid.uuid4().hex
    order=uuid.uuid4()
    # Explicit database fixture for atomic spending, not a Stripe payment.
    with db() as conn:
        conn.execute("INSERT INTO billing_accounts(tenant,credit_units) VALUES (%s,10)",(tenant,))
        conn.execute("INSERT INTO billing_credit_orders(id,tenant,price_id,amount_cents,units,state,stripe_charge) VALUES (%s,%s,'price_fixture',100,10,'credited',%s)",(order,tenant,charge))
    with TestClient(app) as client:
        def spend(units, rid=None):
            return client.post("/billing/usage",headers=headers,json={
                "tenant":tenant,"units":units,"request_id":str(rid or uuid.uuid4())})
        rid=uuid.uuid4()
        assert spend(105,rid).json()["credit_units_used"]==5
        assert spend(105,rid).json()["duplicate"]
        with ThreadPoolExecutor(max_workers=4) as pool:
            codes=list(pool.map(lambda _:spend(3).status_code,range(4)))
        assert sorted(codes)==[200,402,402,402]
        assert client.get("/billing/accounts/"+tenant,headers=headers).json()["credit_units"]==2
        with db() as conn:
            flag_charge(conn,charge)
        assert spend(1).status_code==402
        assert client.get("/billing/accounts/"+tenant,headers=headers).json()["credits_frozen"]
        result=client.get("/billing/revenue-summary",headers=headers).json()
        assert result["test_mode"] is True and result["live_revenue_cents"] is None
        assert result["review_orders"]>=1


def test_payg_disabled_without_explicit_opt_in(monkeypatch):
    import os
    monkeypatch.setenv("CONTROL_TOKEN",secrets.token_hex(32))
    monkeypatch.delenv("PAYG_TEST_ENABLED",raising=False)
    monkeypatch.setenv("BILLING_TEST_ENABLED","1")
    monkeypatch.setenv("STRIPE_SECRET_KEY","sk_test_local_fixture")
    with TestClient(app) as client:
        result=client.post("/billing/payg/checkout",headers={"Authorization":"Bearer "+os.environ["CONTROL_TOKEN"]},
             json={"tenant":"ci","order_id":str(uuid.uuid4())})
        assert result.status_code==503


def test_revenue_run_rate_and_coverage(monkeypatch):
    from datetime import datetime, timezone, timedelta
    from revenue import aggregate, recurring_metadata
    monkeypatch.setenv("STRIPE_PRO_PRICE_ID","price_fixture")
    now=datetime.now(timezone.utc)
    price={"id":"price_fixture","currency":"usd","unit_amount":12000,"type":"recurring",
           "billing_scheme":"per_unit","recurring":{"interval":"year","interval_count":1,"usage_type":"licensed"}}
    sub={"items":{"data":[{"quantity":1,"price":price}],"has_more":False}}
    assert recurring_metadata(sub)==(12000,"usd","year",1,False)
    assert recurring_metadata({**sub,"discounts":["fixture"]})[-1] is True
    assert recurring_metadata({"items":{"data":sub["items"]["data"],"has_more":True}})[0] is None
    row={"status":"active","price_id":"price_fixture","subscription_synced_at":now,
         "current_period_end":now+timedelta(days=1),"recurring_amount_cents":12000,
         "recurring_currency":"usd","recurring_interval":"year","recurring_interval_count":1,
         "recurring_discounted":False}
    result=aggregate([row,{**row,"recurring_interval":"month","recurring_amount_cents":2000},
                      {**row,"status":"trialing"},{**row,"recurring_discounted":True},
                      {**row,"subscription_synced_at":now-timedelta(hours=1)}],now)
    assert result["test_gross_mrr_cents"]==3000
    assert result["test_gross_arr_cents"]==36000
    assert result["included_active_subscriptions"]==2
    assert result["excluded_active_subscriptions"]==2
    assert result["trialing_subscriptions"]==1
    assert result["coverage_complete"] is False
    assert aggregate([],now)["test_gross_mrr_cents"]==0


def test_revenue_summary_database(monkeypatch):
    from core import db
    from datetime import datetime,timezone,timedelta
    import os
    initialize()
    monkeypatch.setenv("CONTROL_TOKEN",secrets.token_hex(32))
    price="price_"+uuid.uuid4().hex
    monkeypatch.setenv("STRIPE_PRO_PRICE_ID",price)
    tenant="revenue-"+uuid.uuid4().hex
    now=datetime.now(timezone.utc)
    with db() as conn:
        # Local test fixture; this is not a Stripe payment or actual revenue.
        conn.execute("INSERT INTO billing_accounts(tenant,stripe_subscription,status,price_id,subscription_synced_at,current_period_end,recurring_amount_cents,recurring_currency,recurring_interval,recurring_interval_count,recurring_discounted) VALUES (%s,%s,'active',%s,%s,%s,2400,'usd','month',2,false)",
                     (tenant,"sub_"+uuid.uuid4().hex,price,now,now+timedelta(days=30)))
    with TestClient(app) as client:
        assert client.get("/billing/revenue-summary").status_code==401
        result=client.get("/billing/revenue-summary",headers={"Authorization":"Bearer "+os.environ["CONTROL_TOKEN"]}).json()
        assert result["test_gross_mrr_cents"]==1200
        assert result["test_gross_arr_cents"]==14400
        assert result["live_revenue_cents"] is None
        assert result["mrr_cents"] is None and result["arr_cents"] is None


def test_control_center_real_database(monkeypatch):
    from datetime import datetime,timezone,timedelta
    import os
    initialize()
    monkeypatch.setenv("CONTROL_TOKEN",secrets.token_hex(32))
    headers={"Authorization":"Bearer "+os.environ["CONTROL_TOKEN"]}
    body={"id":str(uuid.uuid4()),"incurred_on":datetime.now(timezone.utc).date().isoformat(),
          "category":"compute","amount_cents":135,"source_reference":"ci-fixture-"+uuid.uuid4().hex}
    with TestClient(app) as client:
        assert client.get("/control/snapshot").status_code==401
        before=client.get("/control/snapshot",headers=headers).json()
        assert client.post("/control/costs",json=body).status_code==401
        result=client.post("/control/costs",json=body,headers=headers)
        assert result.status_code==201
        assert client.post("/control/costs",json=body,headers=headers).json()==result.json()
        assert client.post("/control/costs",json={**body,"amount_cents":136},headers=headers).status_code==409
        assert client.post("/control/costs",json={**body,"id":str(uuid.uuid4())},headers=headers).status_code==409
        assert client.post("/control/costs",json={**body,"incurred_on":(datetime.now(timezone.utc).date()+timedelta(days=1)).isoformat()},headers=headers).status_code==422
        after=client.get("/control/snapshot",headers=headers).json()
        assert after["recorded_cost_cents"]==(before["recorded_cost_cents"] or 0)+135
        assert after["live_revenue_cents"] is None and after["actual_margin_bps"] is None
        page=client.get("/control/dashboard")
        assert page.status_code==200 and "Revenue Control Center" in page.text
        assert "frame-ancestors 'none'" in page.headers["Content-Security-Policy"]
        assert client.get("/control/dashboard.js").status_code==200
        assert client.get("/control/dashboard.css").status_code==200


@pytest.fixture
def gateway_login(monkeypatch):
    from gateway_test_support import create_gateway_login, drop_gateway_login
    initialize()
    login,url=create_gateway_login()
    monkeypatch.setenv("GATEWAY_DATABASE_URL",url)
    try:
        yield url
    finally:
        drop_gateway_login(login)


def test_public_gateway_tenant_scope_and_atomic_rate_limit(monkeypatch,gateway_login):
    from core import db
    from gateway import reserve
    from gateway_db import gateway_db
    from public_gateway import app as public_app
    from fastapi import HTTPException
    import os
    initialize()
    monkeypatch.setenv("CONTROL_TOKEN",secrets.token_hex(32))
    monkeypatch.setenv("GATEWAY_ENABLED","1")
    monkeypatch.setenv("GATEWAY_ALLOW_LOOPBACK","1")
    monkeypatch.setenv("GATEWAY_VILLA_URL","http://127.0.0.1:8000")
    monkeypatch.setenv("GATEWAY_VILLA_TOKEN",secrets.token_hex(32))
    monkeypatch.setenv("GATEWAY_REQUESTS_PER_MINUTE","2")
    monkeypatch.setenv("BILLING_TEST_ENABLED","0")
    headers={"Authorization":"Bearer "+os.environ["CONTROL_TOKEN"]}
    tenant="rate-"+uuid.uuid4().hex
    first,second=uuid.uuid4(),uuid.uuid4()
    # Isolated DB fixtures for authorization and reservation only, not a model response.
    with db() as conn:
        for jid,owner in ((first,tenant),(second,"other-"+uuid.uuid4().hex)):
            conn.execute("INSERT INTO villa_jobs(id,tenant,name,objective,state) VALUES (%s,%s,%s,'test','verified')",
                         (jid,owner,"rate-"+uuid.uuid4().hex))
    monkeypatch.setenv("GATEWAY_VILLA_ID",str(first))
    with TestClient(app) as admin, TestClient(public_app) as public:
        a=admin.post(f"/villas/{first}/api-keys",headers=headers)
        b=admin.post(f"/villas/{first}/api-keys",headers=headers)
        assert a.status_code==b.status_code==201
        assert a.headers["Cache-Control"]=="no-store"
        keys=[a.json(),b.json()]
        assert public.get("/control/snapshot",headers=headers).status_code==404
        assert public.post("/billing/usage",headers=headers,json={}).status_code==404
        assert public.post(f"/gateway/villas/{second}/generate",headers={"Authorization":"Bearer "+keys[0]["api_key"]},json={"text":"hi"}).status_code==401
        def attempt(i):
            try:
                reserve(first,"Bearer "+keys[i%2]["api_key"],connection=gateway_db,restricted=True)
                return 200
            except HTTPException as e:
                assert e.headers=={"Retry-After":"60"}
                return e.status_code
        with ThreadPoolExecutor(max_workers=4) as pool:
            assert sorted(pool.map(attempt,range(4)))==[200,200,429,429]
        with db() as conn:
            assert conn.execute("SELECT count(*) AS n FROM billing_usage WHERE tenant=%s",(tenant,)).fetchone()["n"]==2
        assert admin.delete(f"/villas/{first}/api-keys/{keys[0]['id']}",headers=headers).status_code==204
        assert public.post(f"/gateway/villas/{first}/generate",headers={"Authorization":"Bearer "+keys[0]["api_key"]},json={"text":"hi"}).status_code==401


def test_early_adverse_payment_event_blocks_credit(monkeypatch):
    from core import db
    from payg import finalize_credit, lock_charge
    import os
    initialize()
    monkeypatch.setenv("CONTROL_TOKEN",secrets.token_hex(32))
    monkeypatch.setenv("BILLING_TEST_ENABLED","1")
    monkeypatch.setenv("PAYG_TEST_ENABLED","1")
    monkeypatch.setenv("STRIPE_SECRET_KEY","sk_test_local_fixture")
    secret="whsec_"+secrets.token_hex(32)
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET",secret)
    tenant="risk-"+uuid.uuid4().hex
    charge="ch_"+uuid.uuid4().hex
    order_id=uuid.uuid4()
    with db() as conn:
        conn.execute("INSERT INTO billing_accounts(tenant,credit_units) VALUES (%s,3)",(tenant,))
        conn.execute("INSERT INTO billing_credit_orders(id,tenant,price_id,amount_cents,units) VALUES (%s,%s,'price_fixture',100,10)",(order_id,tenant))
    # Locally signed event fixture exercises real HTTP, dedup and PostgreSQL.
    # This is not an event sent by Stripe or an actual payment.
    event={"id":"evt_"+uuid.uuid4().hex,"livemode":False,"type":"charge.refunded","data":{"object":{"id":charge}}}
    raw=json.dumps(event).encode()
    timestamp=int(time.time())
    signature=hmac.new(secret.encode(),str(timestamp).encode()+b"."+raw,hashlib.sha256).hexdigest()
    headers={"Stripe-Signature":f"t={timestamp},v1={signature}"}
    with TestClient(app) as client:
        assert client.post("/billing/webhook",content=raw,headers=headers).json()=={"received":True}
        assert client.post("/billing/webhook",content=raw,headers=headers).json()=={"received":True,"duplicate":True}
    with db() as conn:
        assert conn.execute("SELECT 1 FROM billing_charge_risks WHERE stripe_charge=%s",(charge,)).fetchone()
        conn.execute("SELECT tenant FROM billing_accounts WHERE tenant=%s FOR UPDATE",(tenant,))
        order=conn.execute("SELECT * FROM billing_credit_orders WHERE id=%s FOR UPDATE",(order_id,)).fetchone()
        lock_charge(conn,charge)
        assert finalize_credit(conn,order,charge)=={"credited":False,"status":"review"}
    with db() as conn:
        account=conn.execute("SELECT credit_units,credits_frozen FROM billing_accounts WHERE tenant=%s",(tenant,)).fetchone()
        assert account=={"credit_units":3,"credits_frozen":True}
        assert conn.execute("SELECT state,stripe_charge FROM billing_credit_orders WHERE id=%s",(order_id,)).fetchone()=={"state":"review","stripe_charge":charge}
    with TestClient(app) as client:
        auth={"Authorization":"Bearer "+os.environ["CONTROL_TOKEN"]}
        assert client.post("/billing/usage",headers=auth,json={"tenant":tenant,"units":101,"request_id":str(uuid.uuid4())}).status_code==402


def test_credit_finalize_and_concurrent_adverse_event():
    from core import db
    from payg import finalize_credit, flag_charge, lock_charge
    initialize()
    tenant="risk-race-"+uuid.uuid4().hex
    charge="ch_"+uuid.uuid4().hex
    order_id=uuid.uuid4()
    with db() as conn:
        conn.execute("INSERT INTO billing_accounts(tenant) VALUES (%s)",(tenant,))
        conn.execute("INSERT INTO billing_credit_orders(id,tenant,price_id,amount_cents,units) VALUES (%s,%s,'price_fixture',100,10)",(order_id,tenant))
    # Local settlement fixture, with actual PostgreSQL row/advisory locks.
    # No external Stripe payment is claimed.
    with db() as conn:
        conn.execute("SELECT tenant FROM billing_accounts WHERE tenant=%s FOR UPDATE",(tenant,))
        order=conn.execute("SELECT * FROM billing_credit_orders WHERE id=%s FOR UPDATE",(order_id,)).fetchone()
        lock_charge(conn,charge)
        assert finalize_credit(conn,order,charge)=={"credited":True,"units":10}
    def adverse(_):
        with db() as conn:
            flag_charge(conn,charge)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(adverse,range(4)))
    with db() as conn:
        account=conn.execute("SELECT credit_units,credits_frozen FROM billing_accounts WHERE tenant=%s",(tenant,)).fetchone()
        assert account=={"credit_units":10,"credits_frozen":True}
        assert conn.execute("SELECT state FROM billing_credit_orders WHERE id=%s",(order_id,)).fetchone()["state"]=="review"
        assert conn.execute("SELECT count(*) AS n FROM billing_charge_risks WHERE stripe_charge=%s",(charge,)).fetchone()["n"]==1


def test_gateway_db_privilege_boundary(monkeypatch,gateway_login):
    import os
    import psycopg
    from gateway_db import gateway_db
    from fastapi import HTTPException
    with gateway_db() as conn:
        assert conn.execute("SELECT 1 FROM billing_usage LIMIT 1").description is not None
    with psycopg.connect(gateway_login) as conn:
        for query in ("SELECT key_hash FROM villa_api_keys",
                      "SELECT git_bundle FROM villa_jobs",
                      "UPDATE villa_api_keys SET job_id=job_id",
                      "SELECT stripe_customer FROM billing_accounts",
                      "SELECT * FROM billing_credit_orders",
                      "SELECT * FROM tenant_identities"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(query)
            conn.rollback()
    monkeypatch.setenv("GATEWAY_DATABASE_URL",os.environ["DATABASE_URL"])
    with pytest.raises(HTTPException) as exc:
        with gateway_db():
            pass
    assert exc.value.status_code==503
    monkeypatch.delenv("GATEWAY_DATABASE_URL")
    with pytest.raises(HTTPException) as exc:
        with gateway_db():
            pass
    assert exc.value.status_code==503
