"""Separate read-only customer API. No operator credentials or general DB fallback."""
import os
from contextlib import contextmanager
import psycopg
from psycopg.rows import dict_row
from fastapi import FastAPI, Header, HTTPException, Response
from identity import verify_token

app=FastAPI(title="AutoMonetize Customer API",docs_url=None,redoc_url=None,openapi_url=None)
from observability import TraceHTTP
app.add_middleware(TraceHTTP)

@contextmanager
def customer_db():
    url=os.getenv("CUSTOMER_DATABASE_URL")
    if not url:
        raise HTTPException(503,"Customer database not configured")
    with psycopg.connect(url,row_factory=dict_row,connect_timeout=5) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        role=conn.execute("SELECT rolsuper,rolcreaterole,rolcreatedb,rolreplication,rolbypassrls,pg_has_role(current_user,'ams_customer_reader','USAGE') AS reader FROM pg_roles WHERE rolname=current_user").fetchone()
        if not role or not role["reader"] or any(role[k] for k in ("rolsuper","rolcreaterole","rolcreatedb","rolreplication","rolbypassrls")):
            raise HTTPException(503,"Restricted customer database role required")
        check=conn.execute("SELECT has_table_privilege(current_user,'villa_jobs','INSERT,UPDATE,DELETE') AS writes,has_column_privilege(current_user,'billing_accounts','stripe_customer','SELECT') AS secrets").fetchone()
        if check["writes"] or check["secrets"]:
            raise HTTPException(503,"Excessive customer database privileges")
        active=conn.execute("SELECT row_security_active('public.tenant_identities') AND row_security_active('public.villa_jobs') AND row_security_active('public.billing_accounts') AND row_security_active('public.billing_usage') AS active").fetchone()
        if not active["active"]:
            raise HTTPException(503,"Customer row security not active")
        yield conn

def tenant_for(conn,authorization):
    issuer,subject=verify_token(authorization)
    conn.execute("SELECT set_config('ams.customer_issuer',%s,true), set_config('ams.customer_subject',%s,true)",(issuer,subject))
    row=conn.execute("SELECT tenant FROM tenant_identities WHERE issuer=%s AND subject=%s AND revoked_at IS NULL",(issuer,subject)).fetchone()
    if not row:
        raise HTTPException(403,"Identity not assigned")
    return row["tenant"]

@app.get("/customer/me")
def me(response:Response,authorization:str|None=Header(default=None)):
    response.headers["Cache-Control"]="no-store"
    with customer_db() as conn:
        tenant=tenant_for(conn,authorization)
        account=conn.execute("SELECT tenant,status,price_id,subscription_synced_at,current_period_end,cancel_at_period_end,credit_units,credits_frozen FROM billing_accounts WHERE tenant=%s",(tenant,)).fetchone()
        usage=conn.execute("SELECT COALESCE(sum(units),0) AS units,COALESCE(sum(credit_units),0) AS prepaid_units FROM billing_usage WHERE tenant=%s AND created_at>=date_trunc('month',now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'",(tenant,)).fetchone()
        return {"account":account,"usage":usage,"test_mode":True}

@app.get("/customer/villas")
def villas(response:Response,authorization:str|None=Header(default=None)):
    response.headers["Cache-Control"]="no-store"
    with customer_db() as conn:
        tenant=tenant_for(conn,authorization)
        return conn.execute("SELECT id,name,state,created_at,updated_at FROM villa_jobs WHERE tenant=%s ORDER BY created_at DESC,id LIMIT 100",(tenant,)).fetchall()

@app.get("/health")
def health():
    with customer_db() as conn:
        conn.execute("SELECT 1")
    return {"status":"ok"}
