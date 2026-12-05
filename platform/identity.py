"""RS256 access-token validation using an explicitly trusted issuer public key."""
import os
from pathlib import Path
from datetime import datetime, timezone
import jwt
from fastapi import APIRouter, Header, HTTPException, Response
from pydantic import BaseModel, Field
from billing import database, operator, TENANT

router=APIRouter(prefix="/identities")

def issuer_config():
    issuer=os.getenv("CUSTOMER_JWT_ISSUER","")
    audience=os.getenv("CUSTOMER_JWT_AUDIENCE","")
    path=os.getenv("CUSTOMER_JWT_PUBLIC_KEY_FILE","")
    if not issuer.startswith("https://") or not audience or not path:
        raise HTTPException(503,"Customer identity not configured")
    return issuer,audience,path

def verify_token(authorization):
    issuer,audience,path=issuer_config()
    if not authorization or not authorization.startswith("Bearer ") or len(authorization)>8192:
        raise HTTPException(401,"Unauthorized",headers={"WWW-Authenticate":"Bearer"})
    try:
        pem=Path(path).read_bytes()
        from cryptography.hazmat.primitives.serialization import load_pem_public_key
        from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
        key=load_pem_public_key(pem)
        if not isinstance(key,RSAPublicKey) or key.key_size<2048:
            raise ValueError("Invalid trusted key")
    except (OSError,ValueError,TypeError):
        raise HTTPException(503,"Customer verification key unavailable") from None
    try:
        claims=jwt.decode(authorization[7:],key,algorithms=["RS256"],issuer=issuer,audience=audience,
                          options={"require":["exp","iat","iss","aud","sub"],"strict_aud":True})
        if (type(claims["iat"]) is not int or type(claims["exp"]) is not int or
            not 0<claims["exp"]-claims["iat"]<=900 or not isinstance(claims["sub"],str) or
            not 1<=len(claims["sub"])<=255 or "\x00" in claims["sub"]):
            raise ValueError("Invalid access token claims")
        if claims.get("token_use")!="access":
            raise ValueError("Access tokens only")
    except (jwt.PyJWTError,ValueError,TypeError):
        raise HTTPException(401,"Unauthorized",headers={"WWW-Authenticate":"Bearer"}) from None
    return issuer,claims["sub"]

class Binding(BaseModel):
    tenant: str=Field(pattern=TENANT)
    subject: str=Field(min_length=1,max_length=255)

@router.post("",status_code=201)
def bind(body:Binding,authorization:str|None=Header(default=None)):
    operator(authorization)
    issuer,_,_=issuer_config()
    if "\x00" in body.subject:
        raise HTTPException(422,"Invalid subject")
    with database() as conn:
        conn.execute("INSERT INTO billing_accounts(tenant) VALUES (%s) ON CONFLICT DO NOTHING",(body.tenant,))
        conn.execute("INSERT INTO tenant_identities(issuer,subject,tenant) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",(issuer,body.subject,body.tenant))
        row=conn.execute("SELECT tenant,revoked_at FROM tenant_identities WHERE issuer=%s AND subject=%s FOR UPDATE",(issuer,body.subject)).fetchone()
        if row["tenant"]!=body.tenant or row["revoked_at"] is not None:
            raise HTTPException(409,"Identity already assigned or revoked")
    return {"tenant":body.tenant,"subject":body.subject}

@router.post("/revoke",status_code=204)
def revoke(body:Binding,authorization:str|None=Header(default=None)):
    operator(authorization)
    issuer,_,_=issuer_config()
    with database() as conn:
        if not conn.execute("UPDATE tenant_identities SET revoked_at=COALESCE(revoked_at,now()) WHERE issuer=%s AND subject=%s AND tenant=%s RETURNING tenant",
                            (issuer,body.subject,body.tenant)).fetchone():
            raise HTTPException(404,"Identity not found")
    return Response(status_code=204)
