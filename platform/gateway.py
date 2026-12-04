"""Single-target inference gateway. Runtime routing is operator configuration, never user input."""
import hashlib
import os
import secrets
import uuid
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Header, HTTPException, Response
from pydantic import BaseModel, Field
from billing import allowance, database, operator

router=APIRouter()

class Input(BaseModel):
    text: str=Field(min_length=1,max_length=16000)

def digest(key):
    return hashlib.sha256(key.encode()).hexdigest()

@router.post("/villas/{job_id}/api-keys",status_code=201)
def issue(job_id:uuid.UUID,authorization:str|None=Header(default=None)):
    operator(authorization)
    key="ams_"+secrets.token_urlsafe(32)
    kid=uuid.uuid4()
    with database() as conn:
        row=conn.execute("SELECT state FROM villa_jobs WHERE id=%s",(job_id,)).fetchone()
        if not row:
            raise HTTPException(404,"Villa not found")
        if row["state"]!="verified":
            raise HTTPException(409,"Villa not verified")
        conn.execute("INSERT INTO villa_api_keys(id,job_id,key_hash) VALUES (%s,%s,%s)",(kid,job_id,digest(key)))
    return {"id":kid,"api_key":key,"job_id":job_id}

@router.delete("/villas/{job_id}/api-keys/{key_id}",status_code=204)
def revoke(job_id:uuid.UUID,key_id:uuid.UUID,authorization:str|None=Header(default=None)):
    operator(authorization)
    with database() as conn:
        if not conn.execute("UPDATE villa_api_keys SET revoked_at=COALESCE(revoked_at,now()) WHERE id=%s AND job_id=%s RETURNING id",(key_id,job_id)).fetchone():
            raise HTTPException(404,"Key not found")
    return Response(status_code=204)

def runtime(job_id):
    if os.getenv("GATEWAY_ENABLED")!="1" or os.getenv("GATEWAY_VILLA_ID")!=str(job_id):
        raise HTTPException(503,"Villa route not configured")
    url=os.getenv("GATEWAY_VILLA_URL","")
    token=os.getenv("GATEWAY_VILLA_TOKEN","")
    u=urlsplit(url)
    local=os.getenv("GATEWAY_ALLOW_LOOPBACK")=="1" and u.scheme=="http" and u.hostname=="127.0.0.1"
    if (u.scheme!="https" and not local) or not u.hostname or u.username or u.password or u.query or u.fragment or u.path not in ("","/") or len(token)<32:
        raise HTTPException(503,"Invalid runtime configuration")
    return url.rstrip("/")+"/generate",token

def reserve(job_id,authorization):
    if not authorization or not authorization.startswith("Bearer ams_") or len(authorization)>200:
        raise HTTPException(401,"Unauthorized")
    with database() as conn:
        row=conn.execute("SELECT j.tenant FROM villa_api_keys k JOIN villa_jobs j ON j.id=k.job_id WHERE k.key_hash=%s AND k.job_id=%s AND k.revoked_at IS NULL AND j.state='verified' FOR SHARE OF k",(digest(authorization[7:]),job_id)).fetchone()
        if not row:
            raise HTTPException(401,"Unauthorized")
        url,token=runtime(job_id)
        tenant=row["tenant"]
        conn.execute("INSERT INTO billing_accounts(tenant) VALUES (%s) ON CONFLICT DO NOTHING",(tenant,))
        account=conn.execute("SELECT * FROM billing_accounts WHERE tenant=%s FOR UPDATE",(tenant,)).fetchone()
        used=conn.execute("SELECT COALESCE(sum(units),0) AS total FROM billing_usage WHERE tenant=%s AND created_at>=date_trunc('month',now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'",(tenant,)).fetchone()["total"]
        from payg import extra_units
        extra=extra_units(account,used,allowance(account),1)
        if extra:
            conn.execute("UPDATE billing_accounts SET credit_units=credit_units-%s WHERE tenant=%s",(extra,tenant))
        request_id=uuid.uuid4()
        conn.execute("INSERT INTO billing_usage(tenant,request_id,units,source,outcome,job_id,credit_units) VALUES (%s,%s,1,'inference','reserved',%s,%s)",(tenant,request_id,job_id,extra))
    return tenant,request_id,url,token

@router.post("/gateway/villas/{job_id}/generate")
def generate(job_id:uuid.UUID,body:Input,authorization:str|None=Header(default=None)):
    tenant,rid,url,token=reserve(job_id,authorization)
    outcome="failed"
    try:
        with httpx.Client(timeout=100,follow_redirects=False,trust_env=False) as client:
            response=client.post(url,json={"text":body.text},headers={"Authorization":"Bearer "+token})
            response.raise_for_status()
            output=response.json()["output"]
            if not isinstance(output,str) or not output.strip():
                raise ValueError("Invalid output")
        outcome="succeeded"
        return {"output":output,"request_id":rid}
    except (httpx.HTTPError,ValueError,TypeError,KeyError):
        raise HTTPException(502,"Villa inference failed") from None
    finally:
        with database() as conn:
            conn.execute("UPDATE billing_usage SET outcome=%s WHERE tenant=%s AND request_id=%s",(outcome,tenant,rid))
