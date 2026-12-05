"""Real cryptographic JWT and restricted PostgreSQL login acceptance."""
import os
import time
import uuid
import secrets
from pathlib import Path
import jwt
import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives import serialization
from fastapi.testclient import TestClient
from core import app, db, initialize
from customer_api import app as customer_app

def test_customer_identity_and_database_permissions(monkeypatch,tmp_path):
    initialize()
    private=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    path=tmp_path/"public.pem"
    path.write_bytes(private.public_key().public_bytes(serialization.Encoding.PEM,serialization.PublicFormat.SubjectPublicKeyInfo))
    issuer="https://issuer.example.test"
    audience="automonetize-customer"
    monkeypatch.setenv("CUSTOMER_JWT_ISSUER",issuer)
    monkeypatch.setenv("CUSTOMER_JWT_AUDIENCE",audience)
    monkeypatch.setenv("CUSTOMER_JWT_PUBLIC_KEY_FILE",str(path))
    monkeypatch.setenv("CONTROL_TOKEN",secrets.token_hex(32))
    login="ci_customer_"+uuid.uuid4().hex
    password=secrets.token_hex(32)
    url=make_conninfo(os.environ["DATABASE_URL"],user=login,password=password)
    with db() as conn:
        conn.execute(Path(__file__).with_name("customer_reader.sql").read_text())
        conn.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(sql.Identifier(login),sql.Literal(password)))
        conn.execute(sql.SQL("GRANT ams_customer_reader TO {}").format(sql.Identifier(login)))
    try:
        monkeypatch.setenv("CUSTOMER_DATABASE_URL",url)
        a,b="customer-"+uuid.uuid4().hex,"customer-"+uuid.uuid4().hex
        sa,sb=uuid.uuid4().hex,uuid.uuid4().hex
        headers={"Authorization":"Bearer "+os.environ["CONTROL_TOKEN"]}
        with TestClient(app) as admin, TestClient(customer_app) as customer:
            for tenant,subject in ((a,sa),(b,sb)):
                assert admin.post("/identities",headers=headers,json={"tenant":tenant,"subject":subject}).status_code==201
                with db() as conn:
                    conn.execute("INSERT INTO villa_jobs(id,tenant,name,objective,state) VALUES (%s,%s,%s,'identity fixture','queued')",(uuid.uuid4(),tenant,tenant))
                    conn.execute("INSERT INTO billing_usage(tenant,request_id,units) VALUES (%s,%s,1)",(tenant,uuid.uuid4()))
            assert admin.post("/identities",headers=headers,json={"tenant":b,"subject":sa}).status_code==409
            now=int(time.time())
            claims={"iss":issuer,"aud":audience,"sub":sa,"iat":now,"exp":now+300,"token_use":"access","tenant":b}
            def auth(**overrides):
                return {"Authorization":"Bearer "+jwt.encode({**claims,**overrides},private,algorithm="RS256")}
            assert customer.get("/customer/me").status_code==401
            assert customer.get("/customer/me",headers=auth(aud="wrong")).status_code==401
            assert customer.get("/customer/me",headers=auth(exp=now-1)).status_code==401
            assert customer.get("/customer/me",headers=auth(exp=now+3600)).status_code==401
            assert customer.get("/customer/me",headers=auth(token_use="id")).status_code==401
            assert customer.get("/customer/me",headers=auth(sub="unknown")).status_code==403
            response=customer.get("/customer/me",headers=auth())
            assert response.status_code==200 and response.json()["account"]["tenant"]==a
            assert response.headers["Cache-Control"]=="no-store"
            assert [v["name"] for v in customer.get("/customer/villas",headers=auth()).json()]==[a]
            assert [v["name"] for v in customer.get("/customer/villas",headers=auth(sub=sb)).json()]==[b]
            assert customer.get("/control/snapshot",headers=headers).status_code==404
            with psycopg.connect(url) as conn:
                # Query without a WHERE clause to test the database policy itself.
                for table in ("villa_jobs","billing_accounts","billing_usage","tenant_identities"):
                    assert conn.execute(sql.SQL("SELECT tenant FROM {}").format(sql.Identifier(table))).fetchall()==[]
                conn.execute("SELECT set_config('ams.customer_issuer',%s,true),set_config('ams.customer_subject',%s,true)",(issuer,sa))
                assert conn.execute("SELECT tenant FROM villa_jobs").fetchall()==[(a,)]
                assert conn.execute("SELECT tenant FROM billing_accounts").fetchall()==[(a,)]
                assert conn.execute("SELECT tenant FROM tenant_identities").fetchall()==[(a,)]
                assert conn.execute("SELECT tenant FROM billing_usage").fetchall()==[(a,)]
                assert conn.execute("SELECT tenant FROM billing_usage WHERE tenant=%s",(b,)).fetchall()==[]
                assert conn.execute("SELECT tenant FROM villa_jobs WHERE tenant=%s",(b,)).fetchall()==[]
                conn.commit()
                assert conn.execute("SELECT tenant FROM villa_jobs").fetchall()==[]
                conn.rollback()
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    conn.execute("SELECT stripe_customer FROM billing_accounts")
                conn.rollback()
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    conn.execute("UPDATE villa_jobs SET state='failed'")
                conn.rollback()
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    conn.execute("SELECT key_hash FROM villa_api_keys")
                conn.rollback()
            monkeypatch.setenv("CUSTOMER_DATABASE_URL",os.environ["DATABASE_URL"])
            assert customer.get("/customer/me",headers=auth()).status_code==503
            monkeypatch.setenv("CUSTOMER_DATABASE_URL",url)
            assert admin.post("/identities/revoke",headers=headers,json={"tenant":a,"subject":sa}).status_code==204
            assert customer.get("/customer/me",headers=auth()).status_code==403
            with psycopg.connect(url) as conn:
                conn.execute("SELECT set_config('ams.customer_issuer',%s,true),set_config('ams.customer_subject',%s,true)",(issuer,sa))
                assert conn.execute("SELECT tenant FROM villa_jobs").fetchall()==[]
                assert conn.execute("SELECT tenant FROM billing_usage").fetchall()==[]
    finally:
        with db() as conn:
            conn.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(login)))
