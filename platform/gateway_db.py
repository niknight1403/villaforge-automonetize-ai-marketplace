"""Dedicated public gateway connection; never falls back to operator credentials."""
import os
from contextlib import contextmanager
import psycopg
from psycopg.rows import dict_row
from fastapi import HTTPException

@contextmanager
def gateway_db():
    url=os.getenv("GATEWAY_DATABASE_URL")
    if not url:
        raise HTTPException(503,"Restricted gateway database not configured")
    with psycopg.connect(url,row_factory=dict_row,connect_timeout=5) as conn:
        conn.execute("SET LOCAL search_path = pg_catalog, public")
        conn.execute("SET LOCAL lock_timeout = '10s'")
        conn.execute("SET LOCAL statement_timeout = '20s'")
        role=conn.execute("""
            SELECT rolsuper,rolcreaterole,rolcreatedb,rolreplication,rolbypassrls,
                pg_has_role(current_user,'ams_gateway_runtime','USAGE') AS runtime
            FROM pg_roles WHERE rolname=current_user
        """).fetchone()
        if not role or not role["runtime"] or any(role[k] for k in ("rolsuper","rolcreaterole","rolcreatedb","rolreplication","rolbypassrls")):
            raise HTTPException(503,"Restricted gateway database role required")
        excessive=conn.execute("""
            SELECT has_schema_privilege(current_user,'public','CREATE')
                OR has_column_privilege(current_user,'public.villa_api_keys','key_hash','SELECT')
                OR has_any_column_privilege(current_user,'public.villa_api_keys','INSERT,UPDATE')
                OR has_table_privilege(current_user,'public.villa_api_keys','DELETE')
                OR has_column_privilege(current_user,'public.villa_jobs','git_bundle','SELECT')
                OR has_any_column_privilege(current_user,'public.villa_jobs','INSERT,UPDATE')
                OR has_column_privilege(current_user,'public.billing_accounts','stripe_customer','SELECT')
                OR has_any_column_privilege(current_user,'public.billing_credit_orders','SELECT,INSERT,UPDATE')
                OR has_any_column_privilege(current_user,'public.tenant_identities','SELECT,INSERT,UPDATE')
                AS excessive
        """).fetchone()
        if excessive["excessive"]:
            raise HTTPException(503,"Excessive gateway database privileges")
        yield conn
