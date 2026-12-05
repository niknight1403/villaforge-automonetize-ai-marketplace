"""Operator-only deployment of the audited reference Villa image.

Reverify signed candidate, exact retained archive and live registry bytes before
any mutation. Check-only is the default. No infrastructure or secrets are created.
"""
import argparse
import os
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from cryptography.hazmat.primitives import serialization
from production_preflight import preflight
from registry_verify import base_url, checked_digest, REPO, verify_image
from release_signing import candidate_bytes
from release_villa import validate, _rollout

ROOT=Path(__file__).resolve().parent.parent

def approved_target(context,namespace,release,secret,architecture,registry,repository,digest):
    origin=base_url(registry)
    if origin!=os.getenv("AMS_APPROVED_REGISTRY"):
        raise ValueError("Unapproved registry origin")
    for value,name in ((release,"APPROVED_VILLA_RELEASE"),(secret,"APPROVED_VILLA_SECRET"),
                       (architecture,"APPROVED_VILLA_ARCHITECTURE")):
        if not value or value!=os.getenv(name):
            raise ValueError("Unapproved deployment target")
    if architecture not in {"amd64","arm64"} or not REPO.fullmatch(repository):
        raise ValueError("Invalid architecture or repository")
    image=urlsplit(origin).netloc+"/"+repository+"@"+checked_digest(digest)
    validate(context,namespace,release,secret,image)
    return origin,image

def clean_checkout(sha):
    actual=subprocess.check_output(["git","rev-parse","HEAD"],cwd=ROOT,text=True,timeout=10).strip()
    dirty=subprocess.check_output(["git","status","--porcelain","--untracked-files=all","--","platform"],cwd=ROOT,text=True,timeout=10).strip()
    if actual!=sha or dirty:
        raise ValueError("Clean checked-out tested platform source required")

def read_trust_file(path,maximum):
    path=Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size>maximum:
        raise ValueError("Invalid trusted key or signature file")
    return path.read_bytes()

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ("candidate","signature","public-key","amd64","arm64","expected-sha","expected-run","expected-attempt",
                 "context","namespace","release","secret","architecture","registry","repository","digest"):
        parser.add_argument("--"+name,required=True)
    parser.add_argument("--execute",action="store_true",help="Explicitly perform the approved rollout")
    a=parser.parse_args()
    origin,image=approved_target(a.context,a.namespace,a.release,a.secret,a.architecture,a.registry,a.repository,a.digest)
    if a.execute and os.getenv("AMS_APPROVED_FREE_MODEL_SMOKE")!="1":
        raise ValueError("Explicit operator approval of a free live model smoke route required")
    token=os.getenv("VILLA_TOKEN","")
    if a.execute and len(token)<32:
        raise ValueError("Runtime bearer token required")
    clean_checkout(a.expected_sha)
    approved_key=os.getenv("AMS_TRUSTED_RELEASE_PUBLIC_KEY")
    if not approved_key or Path(a.public_key).absolute()!=Path(approved_key).absolute():
        raise ValueError("Independent approved public key required")
    key=serialization.load_pem_public_key(read_trust_file(a.public_key,1024*1024))
    plan=preflight(candidate_bytes(a.candidate),read_trust_file(a.signature,64),key,
                   a.amd64,a.arm64,a.expected_sha,a.expected_run,a.expected_attempt)
    headers={"Accept-Encoding":"identity"}
    registry_token=os.getenv("AMS_REGISTRY_READ_TOKEN")
    if registry_token:
        headers["Authorization"]="Bearer "+registry_token
    with httpx.Client(timeout=30,follow_redirects=False,trust_env=False,headers=headers) as client:
        verify_image(client,origin,a.repository,a.digest,plan["images"][a.architecture]["villa"],a.architecture)
    print("PROTECTED_VILLA_PREFLIGHT=PASS",plan["version"]["candidate"])
    if not a.execute:
        print("CHECK_ONLY; no cluster changes")
        return
    clean_checkout(a.expected_sha)
    _rollout(a.context,a.namespace,a.release,a.secret,image,token,enable_llm=True,
             pull_policy="IfNotPresent",architecture=a.architecture)
    print("PROTECTED_VILLA_HTTP_LLM_GATE=PASS; platform production approval not implied")

if __name__=="__main__":
    main()
