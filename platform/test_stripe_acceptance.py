"""Local validation fixtures, not a Stripe external acceptance result."""
import time
import pytest
from fastapi import HTTPException
from stripe_acceptance import test_object as require_test_object, completed_session, checkout_event, payment_identity, verify

def test_live_key_cannot_start_acceptance(monkeypatch):
    monkeypatch.setenv("BILLING_TEST_ENABLED","1")
    monkeypatch.setenv("STRIPE_SECRET_KEY","sk_live_invalid_fixture")
    with pytest.raises(HTTPException) as exc:
        verify("ams-acceptance-ci",None,"evt_a","evt_b")
    assert exc.value.status_code==503

def test_explicit_opt_in_before_external_io(monkeypatch):
    monkeypatch.setenv("BILLING_TEST_ENABLED","1")
    monkeypatch.setenv("STRIPE_SECRET_KEY","sk_test_local_fixture")
    monkeypatch.delenv("AMS_STRIPE_ACCEPTANCE",raising=False)
    with pytest.raises(ValueError,match="opt-in"):
        verify("ams-acceptance-ci",None,"evt_a","evt_b")
    monkeypatch.setenv("AMS_STRIPE_ACCEPTANCE","1")
    with pytest.raises(ValueError,match="Dedicated"):
        verify("customer",None,"evt_a","evt_b")

def test_authoritative_test_object_and_checkout():
    session={"id":"cs_test_fixture","object":"checkout.session","livemode":False,
             "customer":"cus_fixture","client_reference_id":"ams-acceptance-ci",
             "mode":"payment","status":"complete","payment_status":"paid"}
    require_test_object(session,"cs_test_fixture","checkout.session")
    completed_session(session,"cus_fixture","ams-acceptance-ci","payment")
    with pytest.raises(ValueError):
        require_test_object({**session,"livemode":True},"cs_test_fixture","checkout.session")
    with pytest.raises(ValueError):
        completed_session({**session,"payment_status":"unpaid"},"cus_fixture","ams-acceptance-ci","payment")
    with pytest.raises(ValueError):
        completed_session(session,"cus_other","ams-acceptance-ci","payment")

def test_recent_checkout_event_required():
    event={"type":"checkout.session.completed","created":int(time.time()),"data":{"object":{"id":"cs_test_fixture"}}}
    checkout_event(event,"cs_test_fixture")
    with pytest.raises(ValueError):
        checkout_event(event,"cs_test_other")
    with pytest.raises(ValueError):
        checkout_event({**event,"created":int(time.time())-8*86400},"cs_test_fixture")

def test_payment_identity_and_risk():
    intent={"id":"pi_fixture","customer":"cus_fixture","status":"succeeded","amount_received":100,
            "currency":"usd","latest_charge":"ch_fixture"}
    charge={"id":"ch_fixture","customer":"cus_fixture","payment_intent":"pi_fixture","paid":True,
            "disputed":False,"amount_refunded":0,"amount":100,"currency":"usd"}
    payment_identity(intent,charge,"cus_fixture",100)
    for change in ({"amount_refunded":1},{"disputed":True},{"customer":"cus_other"},{"amount":99},{"payment_intent":"pi_other"}):
        with pytest.raises(ValueError):
            payment_identity(intent,{**charge,**change},"cus_fixture",100)
