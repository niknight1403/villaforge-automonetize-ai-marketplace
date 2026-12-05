"""Disposable PostgreSQL test login provisioning, not a runtime module."""
import os
import secrets
import uuid
from pathlib import Path
from psycopg import sql
from psycopg.conninfo import make_conninfo
from core import db

def create_gateway_login():
    login="ci_gateway_"+uuid.uuid4().hex
    password=secrets.token_hex(32)
    with db() as conn:
        conn.execute(Path(__file__).with_name("gateway_role.sql").read_text())
        conn.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(sql.Identifier(login),sql.Literal(password)))
        conn.execute(sql.SQL("GRANT ams_gateway_runtime TO {}").format(sql.Identifier(login)))
    return login,make_conninfo(os.environ["DATABASE_URL"],user=login,password=password)

def drop_gateway_login(login):
    if not login.startswith("ci_gateway_"):
        raise ValueError("Only disposable gateway login allowed")
    with db() as conn:
        conn.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(login)))
