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
