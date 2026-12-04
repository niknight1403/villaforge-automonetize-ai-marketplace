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
